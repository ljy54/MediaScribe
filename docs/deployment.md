# MediaScribe 生产部署

生产配置使用 Caddy 终止 TLS，Nginx 提供前端并转发 API，独立 Worker 执行媒体任务。API 与 Worker 共用 MySQL 8.4 和持久媒体目录。Redis Streams 提供分发通知，任务和租约以数据库为准。Compose 只把 Caddy 的 80 和 443 端口暴露给宿主机。

## 准备服务器

准备具有 Docker Engine、Compose 2.24.4+、一个公网域名和持久磁盘的 Linux 主机。配置域名 A 记录，使用 IPv6 时也配置可达的 AAAA 记录。主机和云防火墙放通 TCP 80、443，供 HTTPS 和 Caddy 证书签发使用。先为测试环境准备短音频和独立的压测工作区。

```sh
cp deploy/production.env.example .env.production
chmod 600 .env.production
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

填入 `MEDIASCRIBE_DOMAIN`、生成的 `AUTH_SIGNING_KEY`、`MEDIASCRIBE_MYSQL_PASSWORD`、`MEDIASCRIBE_MYSQL_URL` 和可用的 `LLM_*` 配置。域名示例为 `media.example.com`。Caddy、后端 Origin 与 Secure Cookie 使用同一域名。切换 JWT 签名密钥后，既有浏览器会话需要重新登录。 [MySQL 连接配置](mysql-migration.md#用-mysql-启动)

生产模板将知识库问答初始化为 `KB_ANSWER_MODE=extractive`。启用生成式知识库问答前，在实际部署模型和授权会议语料上验证引用、无依据题拒答和响应时间。 [P5 复测记录](p5-baseline.md#2026-11-26-同语料复测)

持久数据目录默认为仓库下的 `./data`，容器内路径固定为 `/app/data`。迁移既有库时先制作完整快照。若原目录里的历史数据库记录的是 Windows 路径，可用恢复命令按 `/app/data` 重定位。

```sh
dc() { docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.mysql.yml "$@"; }
dc config --quiet
dc up -d --build
dc ps
dc logs -f backend worker caddy
```

API 启动时运行 Alembic 迁移。Worker 等待 API 和 Redis 可用。预置 Whisper 权重时，把它放进数据目录内，配置容器内权重路径及 `WHISPER_LOCAL_FILES_ONLY=true`。默认命名模型会在首次转写时下载。Caddy 的证书与账户状态保存在 Docker 数据卷。

API 等待 MySQL 健康后执行迁移。由 SQLite 切换的部署需在开放写入前完成历史数据导入、核对和备份恢复。 [MySQL 切换步骤](mysql-migration.md)

## 验证入口

```sh
curl --fail --silent --show-error https://media.example.com/healthz
curl --fail --silent --show-error https://media.example.com/readyz
```

使用浏览器完成登录、上传测试媒体、查看进度和下载字幕。生产 API 输出响应头 `X-Request-ID`。任务详情中的 `trace_id` 对应初次提交的请求，Worker 继续使用它记录任务和阶段。前端与工作流共享同源 URL。

上传文件上限由 `MAX_UPLOAD_BYTES` 控制。同步配置较大的 `GATEWAY_MAX_BODY_BYTES` 给 multipart 包装保留空间。上传读写及 API 代理超时由 `GATEWAY_TIMEOUT_SECONDS` 控制。Nginx 对 API 按客户端地址限流，阈值由 `GATEWAY_REQUEST_RATE` 控制。队列吞吐用 Worker 并发和 Whisper 线程数调节，可按 CPU、内存与压测结果调整。

通过 `SENTRY_DSN` 启用错误上报，`RELEASE_VERSION` 用来在告警中识别版本。后端报告异常类型和堆栈，浏览器报告错误类别。请求体、Cookie、用户信息和异常文本会在发送前移除。配置 Sentry 项目后，用测试异常核对事件与告警接收。

## 备份、恢复和压测

参考 [运维手册](operations.md) 执行全量备份、重定位恢复和 k6 压测。公网 HTTPS、容器运行和线上告警的实际结果记录在 [P6 验收记录](p6-baseline.md)。
