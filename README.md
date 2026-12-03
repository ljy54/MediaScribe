# MediaScribe

音视频内容工作台。可录音或上传音视频，由本机 faster-whisper 转写，通过配置的 DeepSeek、Qwen 或其他 OpenAI 兼容服务生成纪要。P1 整文件任务由独立 Worker 处理，支持词级时间戳、进度、取消和断点重试。

项目基于 MeetScribe，沿用其 [MIT 许可证](LICENSE)。详见 [基线来源与改动](CONTRIBUTIONS.md)、[工程计划](docs/工程计划.md)、[视频本地化实施文档](docs/视频本地化工程计划与实施文档.md) 和 [Provider 决策](docs/adr/0001-provider-abstraction.md)。本地录音、音视频上传、30 分钟中文样本和容器验收状态见 [P0 基线记录](docs/p0-baseline.md)。任务接口与视频实测见 [P1 API](docs/api.md) 和 [P1 视频基线](docs/p1-baseline.md)。P2/P3 审查与阶段 A 修复记录见 [P2/P3 审查记录](docs/p2-p3-review.md)，P4 工作区与权限见 [P4 验收记录](docs/p4-baseline.md)，P5 知识库和行动项见 [P5 验收记录](docs/p5-baseline.md)。

## 本地开发

环境需要 MySQL 8.4、Python 3.12、Node.js 22.13+、pnpm 11 以及 PATH 上的 `ffmpeg` 和 `ffprobe`。首次启动时复制配置文件，在 `.env` 填写 `DATABASE_URL`，并从下表选一个模型服务。

```powershell
Copy-Item .env.example .env
pnpm install --frozen-lockfile
pnpm setup
pnpm dev
```

macOS/Linux 用 `cp .env.example .env` 复制。打开 `http://localhost:5173` 并注册账号。注册后可以直接在默认工作区录音或上传文件。通过 **Team** 创建团队、邀请成员和查看审计，通过 **Dashboard** 查看当前工作区的处理量、延迟和成本。已完成的任务和会议可创建有时限的只读链接。受限的 Windows 环境若无法启动热重载子进程，可在 `.env` 中设置 `BACKEND_RELOAD=false`。在录音页使用默认的服务端处理模式，选择麦克风或文件。输入普通话时，摘要语言可保持自动，也可选简体中文。MP4/WebM 需包含音轨。上传后可查看任务进度、取消或重试，会议详情中可展开段级与词级时间戳。

`pnpm dev` 先执行 MySQL 迁移，再启动前端、API 和独立 Worker。API 和 Worker 共用 `DATABASE_URL`。配置 `REDIS_URL` 可接入 Redis Streams，未配置时从 MySQL 轮询任务。`WORKER_CONCURRENCY` 控制 Worker 并发度。 [MySQL 启动、历史数据导入和恢复](docs/mysql-migration.md)

| 服务 | `LLM_BASE_URL` | `LLM_MODEL` |
| --- | --- | --- |
| DeepSeek | `https://api.deepseek.com` | `deepseek-v4-flash` |
| Qwen（中国内地 DashScope） | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
| 自托管 Qwen | 例如 `http://127.0.0.1:11434/v1` | 模型服务实际发布的名称 |

托管服务需要在 `.env` 填写对应的 `LLM_API_KEY`。自托管服务可按需填写。运行时转写在后端本机完成，纪要、标题及既有纪要翻译会将相应文本发给配置的模型服务。

默认使用 Whisper `small`、CPU 和 `int8`。模型名在首次使用时下载权重。可将 `WHISPER_MODEL_SIZE` 设为已有模型目录，并设 `WHISPER_LOCAL_FILES_ONLY=true`。说话人模型默认下载一次。离线时可预置权重并设置 `DIARIZATION_AUTO_DOWNLOAD=false`，或关闭说话人分离。

## 知识库和行动项

在工作台顶部打开 **Knowledge**。已完成的任务和云端会议会定期入索引，也可在页面点 **Sync index**。问答页提供原文证据和引用跳转。**Action items** 可从索引提取草稿或手动起草。编辑者检查内容后确认，系统随后保存行动项及审计记录。

知识检索使用 MySQL ngram 和本地哈希向量。要启用语义向量，在 `.env` 设置 `KB_EMBEDDING_BASE_URL`、`KB_EMBEDDING_MODEL` 和服务所需的 `KB_EMBEDDING_API_KEY`。服务端将标题和原文段落发送到该 Embedding 服务。问答与提取沿用已有 `LLM_*` 设置，`KB_ANSWER_MODE=extractive` 可固定使用本地摘录和规则提取。支持配置 LLM 的默认 `auto` 模式会在可用时发送问题与相关片段。

运行本地 100 问评测：

```powershell
backend/.venv/Scripts/python.exe scripts/eval_kb.py
```

加 `--output <结果文件>` 可保留逐题结果。加 `--live` 使用所配置的真实模型服务，发送本仓库的合成评测语料。

## 生产部署

生产入口采用 Caddy + Nginx，API 和 Worker 使用 MySQL 和持久媒体卷，Redis 用于任务分发通知。配置、上线和运维命令见 [生产部署](docs/deployment.md) 与 [运维手册](docs/operations.md)。本机与公网验收状态见 [P6 验收记录](docs/p6-baseline.md)。

## 本机 Docker Compose

准备 `.env`，设置 `APP_ENV=production`、`FRONTEND_ORIGIN=http://localhost:4132`、`MEDIASCRIBE_MYSQL_PASSWORD` 和 `MEDIASCRIBE_MYSQL_URL`，并填好模型端点与鉴权参数。使用已有 Whisper 权重时，可放在 `./data/whisper`，将容器内路径 `/app/data/whisper` 填入 `WHISPER_MODEL_SIZE`。

```sh
docker compose -f docker-compose.yml -f docker-compose.mysql.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.mysql.yml up --build -d
docker compose -f docker-compose.yml -f docker-compose.mysql.yml logs -f backend
```

浏览器打开 `http://localhost:4132`。Compose 在本机监听，Nginx 转发 API 与 SSE，API 和 Worker 共用 MySQL 和 `./data` 中的媒体文件。MySQL、Redis Streams 和 Whisper 缓存使用命名卷。配置宿主机模型时使用 `http://host.docker.internal:<端口>/v1`，模型服务需监听容器可达的地址。停止时使用同一组 Compose 文件执行 `stop`。

## 视频本地化与成片

在上传页选择视频本地化。译文就绪后，可在任务页定位字幕质检问题、申请短译文建议或记录可接受的例外，再导出双语字幕和烧录版 MP4。配音支持按字幕条试听及重配，可替换原声或降低原声后混合，交付配音 MP4 和按实际音轨生成的 SRT。

Worker 需要带 libass、libx264、AAC 和目标语种字体的 FFmpeg 环境。项目后端镜像安装 Noto 字体。配音使用 Edge TTS，Worker 需要访问其在线服务。支持的音色以任务页提供的列表为准。 [实施与验收记录](docs/视频本地化工程计划与实施文档.md) · [交付接口](docs/api.md#字幕质检与视频交付)

## 导入历史 SQLite 数据库

备份 SQLite 和媒体目录后，从副本导入到已建表的 MySQL 空库。导入器在临时副本上执行 SQLite 的历史迁移。更早的 MeetScribe 数据库可在备份副本上使用 [历史迁移脚本](backend/utils/legacy_migrations/README.md) 补齐。历史版本迁移归入 **Imported workspace** 的数据，可通过下面的命令显式授权给目标账号。 [SQLite 导入流程](docs/mysql-migration.md#导入-sqlite-历史数据)

```powershell
Push-Location backend
.venv/Scripts/python.exe -m utils.assign_imported_workspace owner@example.com
Pop-Location
```

重新加载应用后从顶部选择 **Imported workspace**。旧会议的直达地址需要工作区成员身份。对外分享可在会议页新建只读链接。

## 验证

```powershell
Push-Location backend
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
.venv/Scripts/python.exe -m pytest
Pop-Location
pnpm -C frontend typecheck
pnpm build
```

macOS/Linux 在 `backend/` 使用 `.venv/bin/python` 执行后端测试。运行 `scripts/job_smoke.py <视频路径> --language zh --email <账号邮箱>` 可检查 SSE、幂等提交与词级时间戳。要重跑整文件测量，使用后端 Python 启动 `scripts/smoke_test.py <音视频路径> --email <账号邮箱>`，本地开发时用默认 URL，Compose 下追加 `--url http://localhost:4132`。两份脚本在终端读取密码，可传 `--team-id` 选择工作区。脚本记录上传、转写、纪要与端到端耗时，并检查中文转写与纪要。
