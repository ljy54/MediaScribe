# MediaScribe API

开发环境可在 `http://127.0.0.1:8000/docs` 查看 OpenAPI。浏览器通过同源代理访问 `http://localhost:5173/api`。

## 健康与请求定位

| 方法和路径 | 用途 |
| --- | --- |
| `GET /healthz` | 进程存活检查，返回 200 |
| `GET /readyz` | 检查迁移版本、存储可写与配置的 Redis。任一依赖不可用返回 503，响应包含 `checks` |
| `POST /api/v1/client-errors` | 有会话的浏览器提交固定错误类别。已配置 Sentry 时按帐号限速上报 |

HTTP 响应携带 `X-Request-ID`，可用于检索应用日志。任务详情中的 `trace_id` 保存初次创建请求的 ID，Worker 日志沿用此值。历史任务的 `trace_id` 可能为空。

## P4 登录、团队与分享

| 方法和路径 | 用途 |
| --- | --- |
| `POST /api/v1/auth/register` | 提交 `email`、`display_name`、`password`，创建账号和默认工作区，并设置会话 Cookie |
| `POST /api/v1/auth/login` | 提交 `email` 和 `password`。服务端限制短时间内重复尝试 |
| `GET /api/v1/auth/me` | 查询账号及可访问的工作区，返回 `teams[].id/name/role` |
| `POST /api/v1/auth/refresh` | 轮换刷新令牌，重新设置访问 Cookie 和刷新 Cookie |
| `POST /api/v1/auth/logout` | 撤销当前会话并清除 Cookie |
| `POST /api/v1/teams` · `PATCH /api/v1/teams/{id}` | 创建工作区和修改名称 |
| `GET /api/v1/teams/{id}/members` · `PATCH/DELETE /api/v1/teams/{id}/members/{user_id}` | 成员列表、调整角色、移除成员 |
| `GET/POST /api/v1/teams/{id}/invites` · `DELETE /api/v1/teams/{id}/invites/{invite_id}` | 列出、创建和撤销邀请。创建时提交目标邮箱、角色和可选的 `expires_in_hours` |
| `POST /api/v1/teams/accept-invite` | 已登录账号提交 `token` 并使用邀请指定的邮箱身份 |
| `GET /api/v1/teams/{id}/audit` | 管理员读取团队审计。用 `before_id` 翻页 |
| `GET /api/meetings` | 分页读取团队会议列表，接受 `offset`、`limit` |
| `GET/POST /api/v1/shares` | 编辑及以上角色可列出和创建分享。创建时提交 `job_id` 或 `meeting_id`，以及可选的 `expires_in_hours`（1–720 小时，默认 24） |
| `DELETE /api/v1/shares/{id}` | 撤销链接 |
| `POST /api/v1/shares/resolve` | 访客提交 `{"token":"..."}` 读取分享内容，通过 `offset` 分页读取任务分段 |

团队业务接口从 `X-Team-ID` 或 `team_id` 查询参数确定当前工作区。缺省使用账号最早加入的工作区。登录以 Cookie 维持会话，脚本需复用 HTTP 客户端的 Cookie Jar。访问令牌有效 15 分钟，刷新会话最长 30 天。未经登录的团队请求返回 401，角色权限不足返回 403，团队外的资源 ID 返回 404。分享和邀请的明文令牌仅在创建时返回，浏览器链接将令牌放在 URL 片段中。公开分享响应提供标题、纪要与转写。

权限为 Viewer（读和下载）、Editor（创建及编辑、创建及撤销链接）、Admin（管理低权限成员及邀请、审计）和 Owner（另可管理 Admin）。录音和浏览器转写仍沿用 `/api/meetings` 路径，与任务、资产、术语库和看板使用同一团队边界。

## P5 知识库和行动项

| 方法和路径 | 用途 |
| --- | --- |
| `GET /api/v1/kb/status` | 返回当前工作区已完成来源、可检索来源、文本切块数及向量待同步来源数 |
| `POST /api/v1/kb/sync` | Editor 或以上角色触发后台索引批次，返回 202；查看 `/status` 获取进度 |
| `POST /api/v1/kb/query` | 提交 `{"question":"…"}`，返回 `text/event-stream` |
| `GET /api/v1/action-items` | 团队成员按 `status`、`offset` 和 `limit` 查看行动项 |
| `GET /api/v1/action-proposals` | Editor 查看自己的待确认和已确认提案 |
| `POST /api/v1/action-proposals/extract` | 用可选的 `focus`、`job_id` 或 `meeting_id` 抽取行动项，返回 `{"proposal":…}`；无草稿时为 `null` |
| `POST /api/v1/action-proposals/create` | 提交 `title`、可选 `owner_name`、`due_date`（YYYY-MM-DD）以及来源，建立创建提案 |
| `POST /api/v1/action-proposals/status` | 提交 `item_id`、当前 `version` 和目标 `status`，建立状态变更提案 |
| `POST /api/v1/action-proposals/{id}/confirm` | 提案人确认并原子执行；重复确认返回既有结果 |
| `POST /api/v1/action-proposals/{id}/dismiss` | 提案人丢弃待确认提案 |
| `POST /api/v1/action-proposals/{id}/undo` | 提案人在版本匹配时撤销已执行的提案；检测到后续修改返回 409 |

问答事件顺序为 `sources`、一条或多条 `claim`（或一条 `refusal`）、`done`。每条 `claim` 含回答文字和服务器校验的 `citation`，后者提供标题、来源 ID、文本类型、原文摘录和可用的毫秒时间戳、分段 ID。连接中的权限失效会返回 `error` 事件并结束。客户端收到 `done.mode=extractive` 时将文字显示为匹配摘录。

行动项支持 `TODO`、`DOING`、`DONE`。待确认提案有效期为一小时，调用者必须同时属于对应团队并具备编辑权限。创建、状态变更、确认和撤销均经由服务端核验。抽取阶段每轮最多执行一次检索和四次证据读取。

## 资产和任务

| 方法和路径 | 用途 |
| --- | --- |
| `POST /api/v1/assets` | 通过 multipart 字段 `file` 上传媒体，成功返回 201、资产 ID、字节数和 SHA-256 |
| `GET /api/v1/assets/{id}` | 查询文件基本信息及已探测的媒体格式、时长、轨道 |
| `GET /api/v1/assets/{id}/media` | 返回原始音视频媒体文件，支持单段 `Range: bytes=…` 请求及 206 响应，供预览和精准定位 |
| `POST /api/v1/jobs` | 创建任务，成功返回 202。重复提交同一资产、类型和语言时返回原任务及 200 |
| `GET /api/v1/jobs` | 按可选的 `status` 筛选，使用 `offset` 和 `limit` 分页 |
| `GET /api/v1/jobs/{id}` | 查询状态、当前阶段、进度、已提交的段数、阶段耗时与错误信息 |
| `POST /api/v1/jobs/{id}/cancel` | 取消尚未结束的任务 |
| `POST /api/v1/jobs/{id}/retry` | 从失败或取消时的已提交断点继续 |
| `GET /api/v1/jobs/{id}/segments` | 分页获取段级/词级毫秒时间戳、换行字幕 `lines`、溢出标记 `timing_overflow`、说话人列表及当前版本号 |
| `GET /api/v1/jobs/{id}/events` | SSE 事件流，以 `Last-Event-ID` 续读 |

创建任务的 JSON 格式如下。

```json
{"asset_id":"<上传返回的 UUID>","type":"LOCALIZE","language":"zh","target_langs":["en"],"glossary_id":"<可选术语库 UUID>","terminology_review":true}
```

`TRANSCRIBE` 生成带词级时间戳和字幕切分的转写。`MEETING` 同时生成纪要和标题。`LOCALIZE`（或传入 `target_langs`）在分句后先生成译前主题摘要并执行上下文翻译与术语库校验；当 `terminology_review=true` 时，Worker 在分句完成后持久化译前主题摘要与候选术语草稿、释放执行租约并将任务转入 `REVIEWING`（待确认术语，不计入运行超时回收，支持取消与跨重启恢复），待编辑者确认后再进入翻译阶段。省略 `language` 时使用 Worker 的语音识别设置。

任务按 `QUEUED → INGESTING → TRANSCRIBING → DIARIZING → SEGMENTING → [REVIEWING → QUEUED →] TRANSLATING → SUMMARIZING → DONE` 推进，关闭或跳过的阶段记录为 `SKIPPED`。终态还包括 `FAILED` 和 `CANCELED`。SSE 以 `job` 为事件名，以任务修订序号为事件 ID，数据包括 `status`、`progress` 和 `revision`。

## 段落编辑与版本管理

| 方法和路径 | 用途 |
| --- | --- |
| `PATCH /api/v1/segments/{segment_id}` | 修改段文本、起止毫秒或说话人标签；时间重叠返回 409 (`ERR_SEGMENT_OVERLAP`) |
| `POST /api/v1/segments/{segment_id}/split` | 按 `char_offset` 或 `split_ms` 拆分段落及词级时间戳 |
| `POST /api/v1/jobs/{id}/segments/merge` | 合并相邻多个段落 (`{"segment_ids": [...]}`) |
| `POST /api/v1/jobs/{id}/segments/undo` | 多步撤销至上一个版本快照 |
| `PATCH /api/v1/jobs/{id}/speakers/{speaker_id}` | 重命名说话人（支持合并到同名说话人）并同步更新关联会议转写 |
| `GET /api/v1/jobs/{id}/revisions` | 查询历史版本列表（`asr`、`segmenter`、`manual_edit`、`saved_version` 等） |
| `POST /api/v1/jobs/{id}/revisions` | 保存当前状态为显式版本（支持可选 `note`） |
| `POST /api/v1/jobs/{id}/revisions/{version}/restore` | 恢复到指定历史版本 |

## 翻译与术语库

| 方法和路径 | 用途 |
| --- | --- |
| `GET /api/v1/jobs/{id}/terminology` | 查询本任务的译前主题摘要、候选术语（含原文定位、语种校验与同形/团队术语冲突提示）、绑定的团队优先词条及已冻结的任务术语快照（Viewer 及以上可读） |
| `PATCH /api/v1/jobs/{id}/terminology` | 按 `expected_version` 修改主题摘要及候选术语状态（`APPROVED` / `SKIPPED` / `REMOVED` 或自定义任务词条）；草稿版本不匹配返回 409 (`ERR_VERSION_CONFLICT`)，同源异译冲突返回 409 (`ERR_TERMINOLOGY_CONFLICT`) |
| `POST /api/v1/jobs/{id}/terminology/extract` | 对已有分段的源任务按块提取译前主题上下文与候选术语（服务端核对原文出现位置、语种与团队术语库优先级） |
| `POST /api/v1/jobs/{id}/terminology/confirm` | 在单一数据库事务中校验 `expected_version`、按“团队术语优先、获批候选词仅入本任务快照”冻结 `frozen_snapshot`，记录确认者/时间/快照版本：若任务处于 `REVIEWING` 则置为 `QUEUED` 并在提交后通知 Worker（返回 202）；若任务已 `DONE` 且 `retranslate=true` 则按需将受影响分段标为 `STALE` 并派发异步重译；重复确认返回 200 (`already_confirmed=true`) 且不重复分发 |
| `POST /api/v1/jobs/{id}/translation-operations` | 提交异步按段或整任务重译（`target_lang`、可选 `segment_ids`、`glossary_id`、`expected_version`、`force`、`only_outdated`），返回 202 及派生任务 ID，复用 `GET /api/v1/jobs/{op_id}`、SSE 事件流和取消/重试接口 |
| `GET /api/v1/jobs/{id}/translation-operations` | 查询源任务关联的重译处理记录（`GET /api/v1/jobs/{id}` 的 `derived_jobs` 同时返回最近记录） |
| `POST /api/v1/jobs/{id}/translate` | **（已弃用，响应含 `Deprecation: true`）** 旧同步翻译入口，兼容既有脚本与迁移期调用 |
| `GET /api/v1/jobs/{id}/translations` | 查询任务翻译结果（可选 `?target_lang=en`）、术语一致率摘要及按语种导出就绪状态 `language_status`（有效、缺失、已过期、待核验、失败分段列表） |
| `PATCH /api/v1/translations/{translation_id}` | 人工修改或确认某分段的译文（可选 `expected_version`），更新源文本指纹、重算字幕换行与对应术语版本的命中统计 |
| `GET /api/v1/glossaries` / `POST /api/v1/glossaries` | 列出 / 创建术语库 |
| `GET /api/v1/glossaries/{id}` / `PATCH` / `DELETE` | 查询详情（含词条）、更新或删除术语库 |
| `POST /api/v1/glossaries/{id}/terms` / `PATCH` / `DELETE` | 新增、覆盖更新或删除词条，每次变更自动递增 `glossary.version` |
| `POST /api/v1/glossaries/{id}/terms/import` | 导入 CSV 或 XLSX 词表（自动做大小写与全半角 NFKC 归一化） |
| `GET /api/v1/glossaries/{id}/terms/export?fmt=csv\|xlsx` | 导出 CSV 或 XLSX 术语表 |
| `GET /api/v1/dashboard/summary` | 获取任务成功率、翻译失败率、术语一致率及按语种/术语库分布统计 |

## 字幕质检与视频交付

以下接口适用于已完成的视频本地化任务。用 `GET /api/v1/jobs/{id}/subtitle-quality?lang=zh&include_speakers=false` 获取时间轴版本、字幕条和可用音色。每条字幕带有原转写段 ID、子条目序号、时间、原译文换行、阅读速度、术语命中和问题码。

| 接口 | 行为 |
| --- | --- |
| `POST /api/v1/jobs/{id}/subtitle-quality/reviews` | 提交 `lang`、`version`、`include_speakers`、`cue_id` 与 `reason`，保留对该条版本的例外理由。缺译、待核验、过期、翻译失败、越界和重叠须先修正。 |
| `POST /api/v1/jobs/{id}/subtitle-quality/suggestions` | 提交相同字幕定位字段，获取更短且符合术语约束的建议。响应带译文 ID 与版本，编辑者可通过现有译文更新接口采用。 |
| `POST /api/v1/jobs/{id}/video-exports` | 提交 `lang`、`version` 和 `include_speakers`。默认 `mode=subtitles` 烧录双语字幕。使用 `mode=dub` 时指定 `voice`、`rate`（−20 至 +35）及 `mix=replace\|duck`。 |
| `POST /api/v1/jobs/{id}/dub-clips` | 提交 `lang`、`version`、`include_speakers`、`cue_id`、`voice`、`rate`，可设置 `regenerate=true` 重配该条，并用于后续同一字幕条和音色配置的成片。 |

成片和试听提交返回 `202` 与派生任务 ID。复用现有任务和未过期文件时返回 `200`。派生任务使用 `type=RENDER`，可通过已有任务详情、`/events`、`/cancel` 与 `/retry` 跟踪。完成后按 `export_ids` 通过 `GET /api/v1/exports/{id}/download` 下载。成片和配音 SRT 也出现在原任务的导出历史。过期文件按既有保留时间清理。

字幕版和配音版都使用 H.264/AAC。配音字幕按实际语音输出生成，原声混音模式将原声降低到 20% 后与配音叠加。语音放不进可用时间窗时，任务报告 `ERR_DUB_TIMING` 和对应字幕条。源任务及已保存的字幕 MP4 可继续下载。

Viewer 可读取时间轴和下载授权产物。Editor 可复核、申请短译文建议、试听、重配和发起成片。版本变更返回 `409 ERR_VERSION_CONFLICT`。质检未通过返回 `409 ERR_SUBTITLE_QUALITY`。双语 SRT、VTT、ASS 的预览与正式导出可传 `subtitle_version` 锁定所见时间轴。

## 字幕与导出中心

| 方法和路径 | 用途 |
| --- | --- |
| `GET /api/v1/jobs/{id}/exports/{fmt}` | 生成并下载 `srt` / `vtt` / `ass` / `txt` / `json` / `md`，支持 `lang`、`bilingual`、`include_speakers`、`font_size`、`inline` 参数。`inline=true` 用于预览并显式标注 `[缺失译文]`、`[待核验]`、`[译文已过期]`；正式下载（`inline=false`）在所选语种存在缺失、过期或待核验译文时返回 409 (`ERR_TRANSLATION_INCOMPLETE`) |
| `POST /api/v1/jobs/{id}/exports` | 校验所选语种译文完整有效后保存导出历史及字幕文件记录（记录当时 `revision_version` 与译文摘要），默认保留 7 天 |
| `GET /api/v1/jobs/{id}/exports` | 列出任务尚未过期的导出记录，标识 `revision_version` 与 `is_historical` |
| `GET /api/v1/exports/{export_id}/download` | 按历史版本下载已保存的导出文件，不受源任务后续编辑影响，过期或不存在返回 404 |

## 兼容入口

`POST /api/meetings/{id}/upload` 保留原有浏览器整文件上传入口并返回 `job_id`。会议详情完成后仍通过原来的会议 URL 或导出接口访问。会议信息中的 `job_id` 可跳转至前端 `/jobs/{job_id}` 字幕预览与段落编辑页。
