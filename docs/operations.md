# MediaScribe 运维手册

以下命令从仓库根目录运行，沿用部署手册中的 `dc` 函数。

## 运行状态与故障排查

| 现象 | 排查入口 |
| --- | --- |
| 公网访问失败 | 核对 DNS、80/443 可达性与 `dc logs caddy` |
| `/healthz` 通过，`/readyz` 返回 503 | 通过 `checks` 判断迁移版本、数据目录写权限和空间、Redis 是否可用 |
| 任务长时间排队 | 检查 `dc ps worker` 和 Worker 日志。按任务详情的 `trace_id` 查领取、阶段和异常 |
| 文件上传返回 413 | 比较实际文件与 `MAX_UPLOAD_BYTES`，以及请求总大小与 `GATEWAY_MAX_BODY_BYTES` |
| 代理返回 429 | 根据来源 IP 的负载和同一请求的节奏核对 Nginx 限流 |
| 暂停或重启期间有进行中任务 | Worker 下次启动后依据数据库租约恢复。ASR 从最近已落库的窗口继续 |

`/readyz` 检查当前迁移版本、数据目录写入、磁盘门槛与已配置的 Redis。用服务器监控对连续失败、磁盘容量和 Worker 进程状态告警。JSON 日志由 Docker 轮转，错误监控可接入 Sentry。

## 一致性备份

MySQL 部署需配置外部数据库备份和媒体快照，跟踪同批次的备份结果和最后成功时间。对备份失败、缺失或恢复校验失败设置告警，并在发布前完成隔离恢复演练。 [MySQL 备份与恢复](mysql-migration.md#备份恢复与回退)

### 历史 SQLite 归档

下列 SQLite 归档命令使用旧部署版本及其 Compose 配置。归档可在独立目录恢复后导入 MySQL。

SQLite 夜间快照由应用任务生成。恢复媒体和字幕时使用下面的完整归档。先停止入口并等待当前任务结束或确认可续跑，再停止应用进程。归档包含数据库、原始媒体、断点音频、导出与数据目录中的模型文件。保存 `.env.production` 中的签名和 Provider 配置时使用独立的密钥存储。

```sh
backup_dir="$(pwd)/ops-backups"
mkdir -p "$backup_dir"
chmod 700 "$backup_dir"
archive="mediascribe-$(date -u +%Y%m%dT%H%M%SZ).zip"

dc stop caddy frontend
dc stop worker backend
dc run --rm --no-deps -v "$backup_dir:/backup" --entrypoint python backend \
  -m utils.workspace_backup create "/backup/$archive"
dc up -d
```

归档写入前核对 SQLite 完整性及外键，使用逐文件 SHA-256 清单。Linux 备份目录需支持硬链接，以便一次性发布新归档。把归档和部署凭证存入各自受限的异地位置。Redis 队列通知从 SQLite 的任务状态重建。

### 恢复历史 SQLite 归档

选择某份归档，先恢复到全新的宿主机目录。

```sh
dc run --rm --no-deps -v "$backup_dir:/backup" --entrypoint python backend \
  -m utils.workspace_backup restore "/backup/$archive" /backup/restored-data \
  --runtime-root /app/data
```

恢复脚本验证归档清单和数据库，并把原始文件记录中的路径重定位到容器所见目录。保持恢复环境的签名密钥和域名配置一致。验收时检查登录、任务列表，下载一份源媒体与字幕对比归档。切换生产目录时更新 `.env.production` 中的 `MEDIASCRIBE_DATA_DIR`，重新创建服务。原目录可作为应用切换失败时的回退点。

涉及数据库结构的升级，应在保留升级前完整归档后进行。按版本恢复可将数据库和媒体回退到同一快照。切换前后都确认 `/readyz`。

## 10 并发任务验收

用仅用于压测的帐号和短音频。脚本在每个虚拟用户中上传媒体、提交一个任务、复核重复提交的幂等性并轮询列表和详情，最后核对转写分段。

```sh
export LOAD_URL=https://media.example.com
export LOAD_MEDIA=/path/to/test-speech.wav
export LOAD_EMAIL=load-user@example.com
read -rs LOAD_PASSWORD
export LOAD_PASSWORD
k6 run --summary-export p6-k6.json scripts/load_p6.js
unset LOAD_PASSWORD
```

可设置 `LOAD_TEAM_ID` 选择测试工作区，`LOAD_LANGUAGE` 选择语言，`LOAD_MAX_WAIT_SECONDS` 调整任务等待窗口。通过条件为 10 项任务均有转写分段、HTTP 请求无失败、核对项全部通过，列表和详情查询合并 P95 低于 500 毫秒。对长会议和真实模型的压测另记录样本时长、模型、并发度和主机资源。
