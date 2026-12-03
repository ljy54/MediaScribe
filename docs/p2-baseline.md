# P2 分句、字幕与段落编辑器基线

验证日期为 2026-11-18。本次记录 P2 阶段实现的分句服务、字幕格式导出、任务详情与段落编辑器、版本快照撤销及 20 句对齐抽样脚本的实测结果。

## 核心交付

- **两级分句与时间轴对齐**（`backend/app/pipeline/segmenter.py`、`backend/app/pipeline/jobs.py`）：
  - 在任务状态机中新增 `SEGMENTING` 阶段（`INGESTING → TRANSCRIBING → DIARIZING → SEGMENTING → SUMMARIZING → DONE`）。
  - 一级规则切分按标点、停顿（默认 `700 ms`）与说话人边界切分；二级 LLM 语义修正使用 Pydantic `TypeAdapter` 校验 `[{index, text, start_ms, end_ms}]` JSON 输出、字符序列保真与说话人不跨段，异常或未配置密钥时最多重试 2 次并自动降级至规则结果。
  - 字幕约束与吸附：单条时长 `1000–8000 ms`、中文每行 `≤ 20` 字 / 英文每行 `≤ 42` 字符、最多 2 行、不跨说话人；起止毫秒吸附到词级边界，超限按规则拆句或扩展静音并标记 `timing_overflow`。
- **字幕生成与导出中心**（`backend/app/services/subtitles.py`、`backend/app/services/exports.py`）：
  - 实现 SRT、WebVTT、ASS 及 TXT / JSON / Markdown 生成器，支持可选说话人标签与 ASS 样式配置。
  - 新增 Alembic 迁移 `0003_subtitles_and_editor.py`，建立 `transcript_revisions`、`subtitles` 与 `exports` 表，导出文件落盘于 `data_dir/exports/{job_id}/`，默认 7 天过期并由后台任务定期清理。
- **段落编辑、版本与前端工作台**（`backend/app/services/segments.py`、`frontend/src/pages/JobDetail.tsx`）：
  - 支持文本修改、毫秒级时间微调（`±100 ms` 及数值输入，重叠校验返回 409）、按字符偏移或时间戳拆分、相邻合并、说话人重命名、基于 `parent_version` 链的多步撤销（含 `Ctrl+Z`），以及显式保存版本与恢复。
  - 新增前端 `/jobs/:jobId` 页面，提供音视频播放与实时字幕预览（`<track>` + 同步字幕条）、转写段落列表、词级时间戳展开、行宽与时长约束提示和导出历史；并在 `/record` 与 `/summary/:mid` 补充直达入口。

## 20 句对齐抽样与自动检查

使用 [eval_alignment.py](../scripts/eval_alignment.py) 对 24 句中英双语、多说话人合成语料（切分为 27 条字幕）抽样 20 句评测：

| 指标 | 结果 |
| --- | --- |
| 抽样句数 | 20 / 27 |
| 平均绝对对齐误差 (`mean_abs_error_ms`) | 0.0 ms |
| 最大绝对对齐误差 (`max_abs_error_ms`) | 0 ms（全部 `≤ 500 ms`） |
| 约束违规数（越界/跨说话人/超 2 行或行宽） | 0 |
| 导出格式字节数 | SRT 3,037 B / VTT 3,072 B / ASS 4,337 B |

> 注：本机环境未安装 `ffprobe` 可执行文件，脚本跳过了外部 `ffprobe` 二进制字幕流探测（由单元测试校验 SRT/VTT/ASS 语法与时间戳格式）。

## 自动化测试与静态检查

- 后端测试（`backend/.venv/Scripts/python.exe -m pytest backend/tests -q`）：24 项全部通过（含 P0/P1 回归、规则切分与溢出标记、LLM JSON 重试与降级、段落编辑/拆分/合并/多步撤销/版本恢复、导出与过期清理、`0002 -> 0003 -> 0002 -> head` 迁移验证）。
- 代码检查（`ruff check`）：P2 新增与修改的 14 个 Python 文件全部通过。
- 前端构建（`tsc --noEmit` 与 `vite build`）：零报错通过。

## 复现

```sh
backend/.venv/Scripts/python.exe -m pytest backend/tests -q
backend/.venv/Scripts/python.exe scripts/eval_alignment.py
node_modules\.bin\tsc.CMD --noEmit -p frontend\tsconfig.json
node_modules\.bin\vite.CMD build frontend
```
