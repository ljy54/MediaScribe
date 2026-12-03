# P3 翻译与术语库基线

验证日期为 2026-11-18。本次记录 P3 阶段实现的上下文翻译流水线、术语库管理（含 CSV/XLSX 导入导出与 NFKC 归一化）、双语字幕预览导出、看板统计与评测集 v1（10 场会议、120 句）的实测结果。

## 核心交付

- **上下文翻译流水线与缓存**（`backend/app/pipeline/translator.py`、`backend/app/services/translations.py`、`backend/app/pipeline/jobs.py`）：
  - 新增 `LOCALIZE` 任务类型与 `TRANSLATING` 阶段（`INGESTING → TRANSCRIBING → DIARIZING → SEGMENTING → TRANSLATING → SUMMARIZING → DONE`）。
  - 单段翻译注入前后各 1 句上下文、会议摘要与匹配到的术语“必须使用译法”列表，校验 `{"translation": "..."}` JSON 输出与术语命中情况；格式非法或术语违例时最多自动重试 2 次。
  - 以 `sha256(segment_text + target_lang + model + glossary_id + glossary_version)` 持久化缓存至 `translation_cache`，术语库更新版本后自动失效。
- **术语库与数据模型**（`backend/app/services/glossaries.py`、`backend/app/services/xlsx_io.py`、`backend/alembic/versions/0004_translation_and_glossary.py`）：
  - 新增 `glossaries`、`glossary_terms`、`translations`、`glossary_hits`、`translation_cache` 表及 `jobs.target_langs` / `jobs.glossary_id` 字段。
  - 实现大小写折叠与 Unicode NFKC 全半角归一化、词边界匹配与高优先级覆盖重叠匹配；内置零依赖 OOXML `.xlsx` 与 UTF-8 CSV 导入导出。
- **双语字幕、前端管理页与看板**（`backend/app/services/subtitles.py`、`frontend/src/pages/Glossaries.tsx`、`frontend/src/pages/JobDetail.tsx`、`frontend/src/pages/Dashboard.tsx`）：
  - 导出中心与 `<track>` 预览支持 `Source Only`、`Target` 与 `Bilingual` 三种模式，覆盖 SRT / WebVTT / ASS / TXT / JSON / Markdown。
  - 新增 `/glossaries` 术语库管理页与 `GET /api/v1/dashboard/summary` 一致率统计接口，并在 `/dashboard` 展示术语一致率、翻译失败率与术语库明细。

## 评测集 v1（10 场会议 · 120 句）实测

使用 [eval.py](../scripts/eval.py) 与 [eval_v1.json](../scripts/fixtures/eval_v1.json) 在隔离 SQLite 数据库上运行完整评测（基线模式含 5% 首次畸形 JSON 注入以验证重试恢复）：

| 指标 | 结果 | 目标 |
| --- | --- | --- |
| 会议场数 / 句数 | 10 场 / 120 句 | 10 场 / 120 句 |
| 翻译失败数 / 失败率 | 0 / 0.0% | < 2% |
| 术语应命中 / 实际命中 / 违例 | 35 / 35 / 0 | — |
| 术语一致率 (`glossary_consistency_rate`) | **100.0%** | ≥ 95% |
| 复跑缓存命中（第 1 场 12 句） | 12 / 12 | — |
| 双语导出产物 | `.srt` (2,056 B) / `.vtt` (2,064 B) / `.ass` (2,888 B) | 可生成下载 |

> 注：以上基线指标在离线基线提供器模式下测得；使用真实托管或本地大模型可通过 `scripts/eval.py --live` 实测并校准。

## 自动化测试与静态检查

- 后端测试（`backend/.venv/Scripts/python.exe -m pytest backend/tests -q`）：29 项全部通过（含 P0/P1/P2 回归及新增 5 项 P3 术语归一化、CSV/XLSX 往返、重试与上下文、本地化流水线与缓存失效、双语导出、看板统计和 `0003 → 0004 → 0003 → head` 迁移验证）。
- 代码检查（`ruff check`）：P3 涉及的 17 个 Python 文件全部通过。
- 前端类型检查与构建（`tsc --noEmit` 与 `vite build`）：零报错通过。

## 复现

```sh
backend/.venv/Scripts/python.exe -m pytest backend/tests -q
backend/.venv/Scripts/python.exe scripts/eval.py
node_modules\.bin\tsc.CMD --noEmit -p frontend\tsconfig.json
node_modules\.bin\vite.CMD build frontend
```
