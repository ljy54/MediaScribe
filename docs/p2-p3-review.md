# P2 / P3 完成情况审查记录

| 项 | 内容 |
|---|---|
| 审查日期 | 2026-11-18 |
| 审查范围 | P2（分句 + 字幕 + 编辑器）、P3（翻译 + 术语库），对照 [工程计划](工程计划.md) §7、[P2 基线](p2-baseline.md)、[P3 基线](p3-baseline.md) |
| 结论 | 功能大体已实现，自动化测试通过；**验收指标不成立**，并存在一个导致翻译数据丢失的严重缺陷 |

## 1. 复核结果

| 检查项 | 结果 |
|---|---|
| `pytest backend/tests` | 29 passed |
| `tsc --noEmit -p frontend/tsconfig.json` | 通过 |
| `ruff check`（P2/P3 新增文件） | 通过；全后端仍有 79 项，集中在遗留文件（`tasks.py`、`models.py`、`api/meetings.py`、`services/maintenance.py` 等） |
| `scripts/eval.py`、`scripts/eval_alignment.py` | 可复现基线文档数值，但指标本身不具备验收意义（见问题 3、4） |

## 2. 问题清单

| 编号 | 级别 | 里程碑 | 问题 | 状态 |
|---|---|---|---|---|
| R-1 | 🔴 严重 | P2×P3 | 撤销 / 恢复版本会级联删除整个任务的全部翻译 | 已修复（阶段 A，`0008`） |
| R-2 | 🔴 严重 | P2×P3 | 编辑原文后译文不失效；拆分 / 合并后译文丢失或缺失 | 已修复（阶段 A，`0008`） |
| R-3 | 🟠 高 | P2 | 首轮对齐误差评测引用同一 ASR 的时间戳 | 已支持独立参考，真实视频的导出与播放已验证，50 条音频起止听标待完成 |
| R-4 | 🟠 高 | P3 | 首轮评测使用回显参考译文的桩模型 | 已完成真实模型复测，人工盲评与拟上线模型复测待完成 |
| R-5 | 🟡 中 | P3 | 翻译阶段拿不到全文摘要上下文 | 已修复（阶段 B，`0009` 译前主题摘要与降级兜底） |
| R-6 | 🟡 中 | P3 | `POST /jobs/{id}/translate` 在请求线程中同步执行；并发请求触发唯一约束 500 | 已修复（阶段 A，`POST /jobs/{id}/translation-operations`） |
| R-7 | 🟡 中 | P3 | 手动修改译文后不重算术语命中，看板一致率失真 | 已修复（阶段 A） |
| R-8 | 🟢 低 | P2/P3 | 若干边界问题（术语库语种校验、LLM 分句切词重叠、批次边界） | 术语库语种校验与纠错上下文已在阶段 A 修复；分句边界待阶段 C 处理 |
| R-9 | 🟢 低 | 文档 | 工程计划与基线文档将"流程验证"表述为"验收通过" | 已更正 |

---

### R-1 撤销 / 恢复版本会删除全部翻译（已复现）

- **位置**：[segments.py#L171-L217](../backend/app/services/segments.py#L171-L217) `apply_snapshot`；[0004 迁移#L98-L100](../backend/alembic/versions/0004_translation_and_glossary.py#L98-L100)
- **原因**：`apply_snapshot` 先 `DELETE transcript_segments WHERE job_id=?` 再重建；`translations.segment_id`、`glossary_hits.segment_id` 均为 `ON DELETE CASCADE`，且 [session.py](../backend/app/db/session.py#L22) 开启了 `PRAGMA foreign_keys=ON`。快照 `build_snapshot` 不包含翻译。
- **复现**：翻译 3 段 → `save_revision` → `update_segment` → `undo_segments`，`translations` 由 3 条变为 0 条；随后 `create_export(..., lang="en", bilingual=True)` 抛出 `ERR_TRANSLATION_NOT_FOUND`。`job.target_langs` 仍保留 `en`，前端会显示存在该语种但无数据。
- **影响**：`undo_segments`、`restore_revision` 两个入口均受影响；用户一次 Ctrl+Z 即丢失全部译文。
- **修复方向**：
  - 方案 A：快照中携带每段的译文（按语种），`apply_snapshot` 一并恢复；
  - 方案 B：`apply_snapshot` 改为按位置 diff 更新而非全删重建，保留未变化分段的 `id`；
  - 补回归测试：翻译 → 编辑 → 撤销 / 恢复 → 译文与双语导出仍可用。

### R-2 编辑原文后译文不失效

- **位置**：[segments.py#L246-L322](../backend/app/services/segments.py#L246-L322) `update_segment`；`split_segment`、`merge_segments`
- **现象**：
  - `update_segment` 修改 `text` 后，原译文保持 `DONE`，导出得到"新原文 + 旧译文"；
  - `split_segment` 产生的新段无译文，双语导出该段只有原文；
  - `merge_segments` 删除的段其译文被级联删除，合并后的段保留的是其中一段的旧译文。
- **修复方向**：`translations` 记录源文 hash（或复用 `cache_key`），原文变更时将译文标记为 `STALE`；前端与导出显式提示过期译文，并提供"重译过期段"操作。

### R-3 P2 对齐评测为自比较

- **位置**：[eval_alignment.py#L163-L173](../scripts/eval_alignment.py#L163-L173)
- **问题**：
  - 误差定义为字幕 `start_ms/end_ms` 与本条字幕首 / 尾词时间戳之差；分句器本身将边界吸附到词边界，因此误差恒为 0；
  - 语料为合成数据，词时间戳按固定字长生成，与真实音频无关；
  - 计划要求"20 句**人工**抽检对齐误差 ≤0.5 s"，即对照真实音频；
  - "导出可播放"未验证：本机缺 `ffprobe`，脚本跳过外部校验，也未在播放器中实测。
- **结论**：P2 验收标准未达成。
- **处理建议**：安装 ffmpeg；用一段真实视频走完整 pipeline，`eval_alignment.py --job-id` 输出 20 句候选，人工对照音频记录真实起止时间并计算误差；用 ffprobe 与至少一个播放器（VLC/mpv）验证 SRT/VTT/ASS。

### R-4 P3 评测使用回显桩模型

- **位置**：[eval.py#L31-L48](../scripts/eval.py#L31-L48) `BaselineEvalLLM`
- **问题**：
  - 桩模型直接返回数据集中的参考译文，术语一致率必然为 100%，只验证了重试 / 缓存 / 统计流程的连通性，与翻译质量无关；
  - 计划要求"以基线校准"，`--live` 模式从未执行；
  - 计划 §8.2 要求的人工 1–5 分（忠实 / 通顺 / 术语）未实现；
  - 计划中"10 场会议"原用于纪要盲评，此处被挪作翻译数据集，纪要评测缺失。
- **结论**：P3 验收标准（一致率 ≥95%、失败率 <2%）未在真实模型上验证。
- **处理建议**：配置 API Key 后运行 `scripts/eval.py --live --output ...` 并存档报告；增加人工评分记录模板；纪要盲评另行规划。

### R-5 翻译阶段缺失全文摘要上下文

- **位置**：[pipeline/jobs.py#L314-L365](../backend/app/pipeline/jobs.py#L314-L365)、[translations.py#L98-L104](../backend/app/services/translations.py#L98-L104)
- **问题**：阶段顺序为 `SEGMENTING → TRANSLATING → SUMMARIZING`，且 `_summarize` 仅对 `MEETING` 类型生成摘要。流水线内翻译时 `summary_markdown` 为空，回退为前 8 段原文拼接，与计划 §5.6"全文摘要"不符。
- **修复方向**：翻译前生成轻量摘要（LOCALIZE 也适用），或将 SUMMARIZING 前移。

### R-6 翻译接口同步执行

- **位置**：[api/jobs.py](../backend/app/api/jobs.py) `translate_job_segments`
- **问题**：
  - 在请求线程内逐段串行调用 LLM（每段最多 3 次），长视频会超出 HTTP / 代理超时并长期占用 API 线程，违反计划 §6"长任务不要放请求线程"；
  - 同一任务同一语种的并发请求会因 `UNIQUE(segment_id, target_lang)` 冲突返回 500；
  - Worker 内 `translate_job` 写库前不校验租约，租约丢失后仍可能写入。
- **修复方向**：改为入队异步执行（复用 Job/Stage 或新增翻译任务），返回 202 并通过 SSE 推送进度；写入时加锁或 upsert。

### R-7 手动修改译文不重算术语

- **位置**：[translations.py#L284-L308](../backend/app/services/translations.py#L284-L308) `update_translation_text`
- **问题**：只更新文本与行，不更新 `hit_term_count`、`violation_count` 与 `glossary_hits`，看板一致率与实际不符。
- **修复方向**：修改后重新执行 `match_glossary_terms` + `verify_glossary_hits` 并重写命中记录。

### R-8 低优先级边界问题

- 翻译时未校验术语库 `target_lang` 与本次 `target_lang` 是否一致，可能把英文译法注入日文翻译。
- [segmenter.py#L393-L434](../backend/app/pipeline/segmenter.py#L393-L434) `_map_llm_items_to_cues`：LLM 在英文单词内部切分时，两个 cue 共享同一 token，导致时间重叠 / 词重复。
- LLM 分句按 30 条分批，批边界两侧无法合并。
- 翻译重试时未附带模型上一轮输出，纠错提示缺乏上下文。

### R-9 文档表述

- [工程计划.md#L7](工程计划.md#L7) 状态写为"本地测试与评测集 v1 验收通过"；[p2-baseline.md](p2-baseline.md)、[p3-baseline.md](p3-baseline.md) 同样以评测数值作为达标依据。
- 建议改为"流程验证通过，验收指标待真实数据 / 真实模型校准"，并在 §7.2 checklist 中将"对齐抽样脚本""评测集 v1"标注为部分完成。

## 3. Checklist 实际状态

| 里程碑 | 项 | 实际 |
|---|---|---|
| P2 | 规则 + LLM 分句、字幕约束、SRT/VTT/ASS、详情页、编辑器、导出记录 | ✅ 已实现（编辑器与翻译联动存在 R-1/R-2） |
| P2 | 对齐抽样脚本 | ⚠️ 已提供，评测方法无效（R-3） |
| P2 | 验收：20 句人工抽检 ≤0.5 s；导出可播放 | ❌ 未验证 |
| P3 | 翻译 pipeline、术语库 CRUD/导入导出、表与接口、双语导出、看板 | ✅ 已实现（R-5/R-6/R-7 已在阶段 A/B 全部修复） |
| P3 | 评测集 v1 | ⚠️ 数据与脚本已有，仅桩模型运行（R-4） |
| P3 | 验收：一致率 ≥95%；失败率 <2% | ❌ 未在真实模型上验证 |

## 4. 建议修复顺序

1. R-1、R-2：修复并补充"翻译 → 编辑 → 撤销 / 恢复 / 拆分 / 合并"回归测试。
2. R-3、R-4：真实视频人工对齐抽检、`eval.py --live` 实测，结果写回基线文档。
3. R-9：更正工程计划与基线文档表述。
4. R-6、R-7、R-5：翻译异步化、术语重算、摘要上下文。
5. R-8：按需处理。

## 附：R-1 / R-2 及阶段 A 回归测试

回归与验收用例位于 [test_review_regressions.py](../backend/tests/test_review_regressions.py)，原有两项 `xfail(strict=True)` 已移除标记并全部常规通过（7 项用例全部通过）：

- `test_undo_keeps_translations_and_bilingual_export`（R-1）：翻译 → 编辑 → 撤销后，译文数量与双语导出保持可用；
- `test_source_edit_invalidates_translation`（R-2）：修改原文后，旧译文标记为 `STALE`；
- 另覆盖：编辑/拆分/合并/撤销/恢复与预览标识 vs 正式导出拦截、历史导出保留下载、旧版无 `stable_id` 快照唯一精确匹配与 `UNVERIFIED` 兜底、手动改译文重算对应术语版本命中、异步重译派生任务与并发编辑/租约抢占保护、多维缓存键隔离、跨工作区/Viewer 权限边界以及 `0008` 空库/已有译文/旧快照迁移验证。
- 阶段 B（[test_stage_b_terminology.py](../backend/tests/test_stage_b_terminology.py)）进一步补齐 R-5 及译前术语审校验收：分块提取译前主题摘要与候选词接地校验、`REVIEWING` 持久化暂停/释放租约/超时豁免/跨重启恢复/取消重试、团队术语优先与任务级冻结快照、幂等单次确认分发、摘要失败降级兜底、已完成任务按需重译及 `0009` 迁移正反演练。
