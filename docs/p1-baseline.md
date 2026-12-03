# P1 视频转写基线

测量日期为 2026-11-18。测试输入是一段 10 分钟的 MP4，包含 320×180 画面和 AAC 普通话音轨。音频来自 [P0 合成样本](p0-baseline.md)。测试使用 Windows、Intel Core i7-13650HX、Python 3.12、预下载的 faster-whisper `base` 模型、CPU `int8` 和 8 个推理线程。

| 路径 | 时间 | 产物 |
| --- | ---: | --- |
| P0 音轨解码、转写和落库 | 53.38 秒 | 152 段 |
| P1 探测、抽轨、转写和落库 | 55.84 秒 | 159 段、2,409 个有时间戳的词项 |
| P1 从 HTTP 上传至 SSE 收到完成事件 | **56.30 秒** | 末段结束于 599,970 ms，音轨长 600,000 ms |

P0 数字来自升级前的代码副本，测量的是 `rebuild_timings_in_batches`。P1 的对应时间为 0.338 秒的媒体探测与抽轨，加上 55.502 秒的分窗转写与入库。两次测量都预加载了 Whisper，P1 另跑了一个 18 秒视频作为预热。此次为单样本测量，关闭了说话人分离，任务类型为 `TRANSCRIBE`。

SSE 实际收到 `QUEUED → INGESTING → TRANSCRIBING → DIARIZING → SUMMARIZING → DONE`。末两阶段记录为跳过。脚本逐条检查了段顺序、媒体时长范围和词级时间戳边界。P1 比 P0 的对应处理耗时增加约 4.6%，同时新增了词级时间戳和转写断点。

## 验证范围

- Redis Streams 使用独立的本机 Redis，消费者组读取了任务通知。结束第一个 Worker 进程时已有 2 段转写落库，第二个 Worker 回收租约后从断点完成任务，总计 5 段。另一个任务经取消和重试后完成。停止 Redis 后，18 秒 MP4 通过数据库轮询完成。
- 从 P0 的 SQLite 数据库备份升级，原有 7 条会议的 ID、标题和转写长度均保持一致。空库可直接升级，模型与迁移配置一致。
- Chromium 禁用 SSE 后通过轮询完成 MP4 上传和纪要，会议详情可展开词级时间戳。WebM 拖拽通过 SSE 完成，模拟麦克风录音也生成了中文纪要。
- 启用本地说话人分离时，18 秒 MP4 完成转写并把 Speaker 1 标签写入时间轴。
- Compose 配置检查通过。当前环境缺少 Docker 引擎，镜像构建和容器内端到端流程待验证。

## 复现

按 [P0 基线](p0-baseline.md) 生成带普通话的 WAV，再创建视频。

```sh
ffmpeg -f lavfi -i color=c=blue:s=320x180:r=8 -i mandarin-30m.wav -t 600 \
  -c:v libx264 -preset ultrafast -pix_fmt yuv420p -c:a aac -b:a 64k -movflags +faststart p1-mandarin-10m.mp4
```

启动 `pnpm dev` 后，用后端虚拟环境执行下列验证。Windows 对应的 Python 路径为 `backend/.venv/Scripts/python.exe`。

```sh
backend/.venv/bin/python scripts/job_smoke.py p1-mandarin-10m.mp4 --language zh
```
