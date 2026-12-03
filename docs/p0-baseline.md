# P0 中文音频基线

测量日期为 2026-11-18。本次用合成普通话音频验证从上传、转写到中文纪要和标题的真实推理链路。

## 测试条件

| 项目 | 配置 |
| --- | --- |
| 环境 | Windows，Intel Core i7-13650HX，Python 3.12.13，`pnpm dev` |
| 输入 | 30 分钟、16 kHz 单声道 PCM WAV，57.6 MB。使用 Piper 的 `zh_CN-huayan-medium` 朗读虚构会议并循环至 30 分钟 |
| ASR | faster-whisper 1.1.1，预下载多语 `base` 模型，CPU `int8`、8 线程，指定普通话，分 3 个窗口 |
| LLM | 本机 llama.cpp b8611，Qwen2.5-1.5B-Instruct Q4_K_M，CPU 8 线程、16,384 上下文 |
| 纪要 | Briefing 模板，纪要语言自动判断，关闭说话人分离。给合成样本附加背景，要求合并重复议题 |
| 计时 | 从创建会议到观测到已生成纪要和标题，轮询间隔 1 秒。权重已加载。服务此前执行了短音视频和同一转写的重生成验证，llama.cpp 启用了提示词缓存 |

## 实测结果

| 指标 | 结果 |
| --- | --- |
| 导出记录中的音频时长 | 1,800 秒 |
| 创建会议及上传 | 2.12 秒 |
| 上传后至首次观测到纪要阶段 | 246.94 秒 |
| 纪要阶段至观测到完成，含标题 | 约 50.02 秒 |
| 端到端 | **299.08 秒（4 分 59 秒）** |
| FastAPI 进程峰值工作集 | 1,078.2 MiB |
| 本机 llama.cpp 进程峰值工作集 | 2,123.4 MiB |
| 产物 | 8,227 字符中文转写、645 字符中文简报、中文标题「内部测试与发布节奏调整，资源分配任务细化」 |

峰值为 Windows 报告的各进程峰值工作集。浏览器及 FFmpeg 子进程分别占用内存。样本生成的简报含英文栏标题和一处模板占位，转写中的人名和部分词汇也有误识别。

## 其他验收

| 项目 | 结果 |
| --- | --- |
| 浏览器录音 | Chromium 使用普通话 WAV 模拟麦克风，录音、分片上传、转写、结束及中文纪要通过 |
| 浏览器文件上传 | 选择带音轨的 MP4、拖入无 MIME 标记的大写扩展名 WebM，通过转写和中文纪要。无音轨 MP4 返回处理错误并结束任务 |
| 说话人分离 | 使用下载的 sherpa-onnx 模型处理 18 秒 MP4，识别并标注 1 位说话人 |
| 自动检查 | 后端 9 个测试通过，前端类型检查与构建通过 |
| 国内托管服务 | DeepSeek 和 DashScope 的兼容请求通过测试。真实推理使用自托管 Qwen |
| Docker | Compose 配置检查通过。当前 Windows 和 Ubuntu WSL 均没有可用的 Docker 引擎，容器构建与运行验收待完成 |

## 已修复的失败点

- faster-whisper 1.1.1 会传入新版 PyAV 已移除的 `metadata_errors`。固定 PyAV 16.0.1 并增加 PCM 解码测试后，实际转写通过。
- 长段 Whisper 转写混用简繁汉字，语言识别曾给出韩语。增加文字脚本判定和回归测试，自动纪要语言恢复为中文。
- 30 分钟重复语料使用 Minutes 模板时，本机 Qwen 1.5B 的请求达到 300 秒读取超时。服务保留了转写。随后使用已有的 Briefing 模板、补充样本背景并调节本机模型的重复惩罚后复测。同一转写通过内置重生成入口成功产出中文纪要与标题，重生成耗时 155.69 秒。
- Windows 沙箱不能使用 Uvicorn 重载子进程。本次使用 `BACKEND_RELOAD=false`。pnpm 依赖使用 hoisted 安装方式，并在已安装后通过 `pnpm_config_verify_deps_before_run=false` 启动。

合成样本用于测量功能与资源占用。真实会议的转写字错率、说话人分离质量和纪要准确性需要用单独样本评估。

## 复现

虚构会议原文在 [p0_mandarin.txt](../scripts/fixtures/p0_mandarin.txt)。使用 Piper 和普通话权重生成原始 WAV，再用 FFmpeg 循环并转成 30 分钟样本。

```sh
piper -m zh_CN-huayan-medium.onnx -i scripts/fixtures/p0_mandarin.txt -f scenario.wav --sentence-silence 0.5
ffmpeg -stream_loop -1 -i scenario.wav -t 1800 -ar 16000 -ac 1 -c:a pcm_s16le mandarin-30m.wav
```

在本机启动兼容服务，并设置 `LLM_BASE_URL=http://127.0.0.1:8129/v1`、`LLM_MODEL=qwen2.5-1.5b-instruct`、`LLM_TIMEOUT_SECONDS=300`。将 `WHISPER_MODEL_SIZE` 指向预下载的 Whisper 权重目录，设置 `WHISPER_LOCAL_FILES_ONLY=true`、`WHISPER_LANGUAGE=zh`、`WHISPER_CPU_THREADS=8` 和 `DIARIZATION_ENABLED=false`。

```sh
llama-server -m qwen2.5-1.5b-instruct-q4_k_m.gguf --alias qwen2.5-1.5b-instruct --host 127.0.0.1 --port 8129 --ctx-size 16384 --threads 8 --threads-batch 8 --parallel 1 --no-warmup --temp 0.25 --seed 42 --repeat-last-n 1024 --repeat-penalty 1.12 --dry-multiplier 0.8 --dry-allowed-length 5
```

另一个终端启动 MediaScribe，使用虚拟环境的 Python 运行 [smoke_test.py](../scripts/smoke_test.py)。Windows 把 Python 路径替换为 `backend/.venv/Scripts/python.exe`。

```sh
pnpm dev
# 在另一个终端运行
backend/.venv/bin/python scripts/smoke_test.py mandarin-30m.wav --summary-length briefing \
  --context '录音为一段重复播放的模拟例会。按议题合并重复信息，输出最多六条简短中文要点，最后一条写完就结束。'
```
