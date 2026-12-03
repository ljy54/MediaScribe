# ADR 0001 · 转写与纪要 Provider

- 状态　已采纳
- 日期　2026-11-18
- 范围　P0 基线与国内模型接入

## 背景

基线在任务模块中同时初始化 Groq 和 Anthropic 客户端，配置文件要求两套密钥。录音和整文件上传共用后台线程池，浏览器端实验模式还需要从 API 取得相同的纪要模板。

## 决策

- `LLMProvider.chat` 接收消息及输出上限，返回文本。摘要、标题和既有纪要翻译通过同一 OpenAI 兼容适配器请求 `chat/completions`。DeepSeek、DashScope Qwen 和自托管 Qwen 使用相同接口，通过 `LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY` 切换。DeepSeek V4 官方端点禁用默认的思考模式，避免消耗标题生成的短输出预算。[DeepSeek 思考模式文档](https://api-docs.deepseek.com/guides/thinking_mode)
- Prompt 由业务侧负责。纪要模板仍由 `prompts.py` 提供，`build_summary_prompt` 同时服务后台任务与浏览器实验入口。中文转写按汉字和其他文字词数判断内容长度。
- `ASRProvider.transcribe` 接收本地音频路径，返回文本和相对于该文件的段级秒数。默认实现复用一个 faster-whisper 模型实例，可配置模型、CPU/CUDA、量化和语言。接口可接入后续云 ASR。
- P0 在原有的后台线程中同步执行模型请求，复用 HTTP 客户端。分片接口、SQLite 数据结构与已有浏览器缓存键兼容。词级时间戳进入 P1 范围。

## 运行影响

- 使用预下载 Whisper 权重时，ASR 在本机完成。启用说话人分离时，推理也在本机完成。
- 配置托管 LLM 后，纪要请求发送转写与上下文，标题请求发送纪要和一段转写，翻译请求发送待译纪要。模型 HTTP 错误记录状态码，服务端保留转写。
- `APP_ENV=production` 下，使用 DeepSeek 或 DashScope 地址时启动会检查模型密钥。自托管服务可按自己的鉴权方式提供密钥。
