# 基线来源与改动

MediaScribe 源自 [hellguz/MeetScribe](https://github.com/hellguz/MeetScribe)。本项目以 [a6f5617](https://github.com/hellguz/MeetScribe/commit/a6f5617bffae39c285b0a5c75c7298dab7cbe14e) 的源码快照为基线，原样保留 Egor Gavrilov 的 MIT 许可证及版权声明。新增代码沿用同一 [MIT 许可证](LICENSE)。

## P0

- 沿用录音、分片上传、整文件上传、轮询、SQLite、说话人分离、历史与看板的基线实现和 API。
- 在现有任务执行入口接入 OpenAI 兼容 LLM Provider 和本地 faster-whisper ASR Provider，替换原有的摘要、标题、译文及转写调用。
- 文件选择和拖拽接受相同的音频和 MP4/WebM 格式。整文件上传使用基线路径解码第一个音轨。
- 整理本地启动、Compose 配置与验收步骤。工程计划和 README 沿用 MediaScribe 文档，基线源码直接在 `backend/` 和 `frontend/` 维护。上游的 Claude 工程指令及 `.gpt/` 辅助脚本未导入。

## P1

- 将原来的应用装配、路由、摘要服务、录音处理和数据库访问拆入各自模块。
- 完成 Alembic 版本链和持久任务流程，整文件上传由独立 Worker 执行。
- 新增视频探测、音轨抽取、毫秒时间戳、可回放的 SSE 和浏览器轮询兜底。

里程碑的工作边界见 [工程计划](docs/工程计划.md)。模型权重和运行数据按部署环境提供。
