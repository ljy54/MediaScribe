# MySQL 迁移与本地运行

MediaScribe 的 API、Worker 和常规迁移统一使用 MySQL 8.4。SQLite 用于历史数据导入、兼容性测试和离线评测。MySQL 使用 InnoDB、`utf8mb4`、独立 Alembic 版本链和 ngram 全文检索。经过 `write_session` 的读后写事务先争用同一行锁，再串行提交。Worker 的音视频处理可并行，写请求积压时应重点观察锁等待和事务持锁时间。

## 用 MySQL 启动

直接在本机运行时，在项目的 `.env` 设置 `DATABASE_URL=mysql+pymysql://用户名:密码@127.0.0.1:3306/数据库名`，对用户名和密码中的特殊字符做 URL 编码。在 MySQL 中先创建空库，再安装后端依赖并执行 `pnpm migrate`。启动 MySQL 实例后，运行 `pnpm dev` 启动应用。缺少 `DATABASE_URL` 会阻止应用启动。MySQL 实例需使用 `ngram_token_size=2`。

Compose 模式在 `.env` 中设置 `MEDIASCRIBE_MYSQL_PASSWORD` 和 `MEDIASCRIBE_MYSQL_URL`。URL 形如 `mysql+pymysql://mediascribe:编码后的密码@mysql:3306/mediascribe`，该用户由 MySQL 容器在初始化数据卷时创建。数据库在 Compose 私有网络内运行。

```sh
docker compose -f docker-compose.yml -f docker-compose.mysql.yml up -d --build
```

API 在启动时执行相应的迁移。已有 `0001_mysql_baseline` 的 MySQL 库直接执行相同入口升级到 `0002_mysql_derived_job_cascade`，由 InnoDB 级联删除源任务下的翻译和渲染任务。上线库先备份，再在写入暂停时执行迁移并检查 `/readyz`。 [MySQL 外键与在线 DDL](https://dev.mysql.com/doc/refman/8.4/en/innodb-online-ddl-operations.html)

迁移账号需要业务 DML 权限，以及目标库的 `CREATE`、`DROP`、`ALTER`、`INDEX`、`REFERENCES` 和 `TRIGGER`。启用二进制日志时，由数据库管理员确认触发器创建权限。Compose 已配置 `log_bin_trust_function_creators`。初始迁移遇到 SQL 错误时会尝试删除本次创建的表。确认 `alembic_version` 没有记录且库内只剩这张表后，修正权限或配置即可原库重试。如果进程中断或清理失败，核对目标库确为本次新建且没有导入过业务数据，再新建一个空库重试。已有业务数据的库应先备份并由运维按失败版本排查。 [MySQL 触发器和二进制日志](https://dev.mysql.com/doc/refman/8.4/en/stored-programs-logging.html) · [MySQL DDL 隐式提交](https://dev.mysql.com/doc/refman/8.4/en/implicit-commit.html)

MySQL 连接默认设置 `MYSQL_LOCK_WAIT_SECONDS=5`、`MYSQL_READ_TIMEOUT_SECONDS=120` 和 `MYSQL_WRITE_TIMEOUT_SECONDS=30`。取全局写锁遇到 `1205` 或 `1213` 时回滚并重试一次。业务操作开始后的异常交给调用方处理。压测重点记录有效写入吞吐、P95、`1205` 和 `1213`，大型导入演练同时核对连接超时是否适合目标环境。 [InnoDB 锁等待参数](https://dev.mysql.com/doc/refman/8.4/en/innodb-parameters.html#sysvar_innodb_lock_wait_timeout)

## 导入 SQLite 历史数据

1. 为 SQLite 和媒体目录制作备份。将媒体复制到新部署使用的独立数据目录，保留 `assets`、`audio`、`jobs`、`exports` 等子目录。在隔离环境先完成一次导入及恢复演练。 [SQLite 工作区备份](operations.md)
2. 配置一个单独的 MySQL 目标库，完成建表。导入在同一个事务内批量写入业务数据，对照源副本验证所有业务表的记录。目标必须只包含初始迁移写入的种子数据。
3. 在 `backend/` 目录执行下列命令。导入器用 SQLite 的备份接口读取源库并在临时副本上升级旧版本，保留原主键、账号密码哈希、登录签名密钥、角色、任务关系和时间戳。

```sh
python -m app.db.migrations
python -m utils.import_sqlite_to_mysql /path/to/db.sqlite3
```

需要更换媒体运行路径时，附加 `--source-root "/original/data" --runtime-root "/app/data"`。对于从 Windows 复制来的源库，`--source-root` 填原系统绝对路径，运行路径填新服务视角下的绝对路径。使用 Compose 时，将源库和媒体副本放在已挂载的数据目录，再用 `docker compose run --rm --no-deps --entrypoint python backend -m utils.import_sqlite_to_mysql /app/data/db.sqlite3` 在相同 Compose 配置和项目中运行。

导入后抽查现有账号、工作区、任务进度、字幕和媒体下载。知识库索引由原文重建，可在工作区执行 **Sync index**。导入失败时查明表和差异后重跑，已经导入数据的目标库会拒绝再次写入。正式切换前，用完整生产快照在隔离库演练，记录源库版本、业务表行数、媒体大小、快照与拷贝时间、导入与逐行对账耗时、索引重建耗时及恢复耗时。导入出错时按表核对文本列宽、异常记录和目标字符集。

逐行校验处理 MySQL JSON 往返可能出现的浮点舍入，有限浮点只允许相邻一个双精度值的差异。其余字段按源数据比较，行数或内容不符时回滚。 [导入器](../backend/utils/import_sqlite_to_mysql.py)

## 备份、恢复与回退

MySQL 模式下内置 SQLite 备份任务会记录跳过告警。上线前配置外部备份任务，同时覆盖 MySQL 与媒体目录，记录每批最后成功时间并对失败或缺失告警。将数据库凭证放在受限的客户端选项文件中。停写并等待在途任务进入可恢复状态后，记录数据库和媒体快照的同一批次。恢复到新建 MySQL 库，将对应媒体副本挂到原运行路径，然后检查 `/readyz`、账号、任务、字幕和媒体。 [运维手册](operations.md)

```sh
mysqldump --defaults-extra-file=/path/to/client.cnf \
  --single-transaction --no-tablespaces --set-gtid-purged=OFF \
  --hex-blob --skip-add-drop-table --result-file=mediascribe.sql mediascribe

mysql --defaults-extra-file=/path/to/client.cnf \
  --init-command="SET SESSION innodb_ft_enable_stopword = OFF" \
  --binary-mode mediascribe_restore < mediascribe.sql
```

开放新库写入前出现故障时，可运行保留的 SQLite 版应用，接回对应的库文件和媒体。开放写入后先停写并保全两端增量，再对账和决定回迁方式。 [迁移计划与回退步骤](MySQL迁移计划与工期评估.md)

## 本地验证命令

- `python -m pytest` 运行 SQLite 回归。设置 `MEDIASCRIBE_TEST_MYSQL_URL` 后，同时执行 MySQL 专项测试。该连接仅用于测试服务，需有权限创建和删除随机命名的测试库与测试账号。GitHub Actions 的后端任务每次都启动 MySQL 8.4，并设置 `MEDIASCRIBE_REQUIRE_MYSQL_TESTS=1`，缺少连接配置会失败。
- SQLite 和 MySQL 两条 Alembic 链分别位于 `backend/alembic` 和 `backend/alembic_mysql`。集成测试会比较两边迁移结果的业务表、列、空值规则、主键、唯一键和外键动作。共有结构的改动应在两条版本链上同步验证。
- `python scripts/eval_kb.py --mysql` 在 `DATABASE_URL` 指向的空库中运行 100 问合成语料评测。省略 `--mysql` 时使用临时 SQLite。
