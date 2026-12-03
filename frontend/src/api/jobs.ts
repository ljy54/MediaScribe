import { apiFetch, apiUrl } from '../utils/api'
import type { JobProgress } from '../hooks/useJobProgress'

export interface JobStageItem {
	stage: string
	status: string
	attempt: number
	started_at: number
	finished_at: number | null
	metrics: Record<string, unknown>
}

export interface JobSummaryItem extends JobProgress {
	parent_job_id?: string | null
	asset_id: string
	meeting_id: string | null
	type: 'TRANSCRIBE' | 'MEETING' | 'LOCALIZE' | 'TRANSLATE' | 'RENDER'
	render_mode?: 'subtitles' | 'dub' | 'clip' | null
	language: string | null
	target_langs?: string[]
	glossary_id?: string | null
	terminology_review?: boolean
	stage: string
	attempts: number
	created_at: number
	updated_at: number
	error_code: string | null
	duration_ms: number | null
	segment_count: number
	title: string | null
	filename?: string
}

export interface TerminologySummaryMeta {
	state: string
	version: number
	snapshot_version: number
	candidate_count: number
	summary_degraded: boolean
	confirmed_at: number | null
}

export interface JobDetailData extends JobSummaryItem {
	filename: string
	media_info: { kind?: string; audio_streams?: number; duration_ms?: number } | null
	input_snapshot?: Record<string, unknown> | null
	summary_markdown: string | null
	terminology_summary?: TerminologySummaryMeta | null
	stages: JobStageItem[]
	derived_jobs?: JobSummaryItem[]
}

export interface WordItem {
	start_ms: number
	end_ms: number
	text: string
	probability?: number | null
}

export interface TranscriptSegmentItem {
	id: number
	stable_id?: string
	source_version?: number
	position: number
	start_ms: number
	end_ms: number
	text: string
	lines: string[]
	words: WordItem[]
	speaker_id: number | null
	speaker_label: string | null
	timing_overflow: boolean
}

export interface SpeakerItem {
	id: number
	label: string
}

export interface SegmentsResponse {
	items: TranscriptSegmentItem[]
	total: number
	speakers: SpeakerItem[]
	current_version: number
	can_undo: boolean
}

export interface RevisionItem {
	version: number
	parent_version: number | null
	source: string
	note: string | null
	segment_count: number
	created_at: number
}

export type ExportFormat = 'srt' | 'vtt' | 'ass' | 'txt' | 'json' | 'md'

export interface ExportRecordItem {
	id: string
	job_id: string
	format: ExportFormat | 'mp4' | 'wav'
	filename: string
	mime_type: string
	size_bytes: number
	sha256: string
	options: Record<string, unknown>
	revision_version?: number | null
	is_historical?: boolean
	expires_at: number
	created_at: number
	download_url: string
}

async function parseJsonOrThrow<T>(res: Response): Promise<T> {
	const data = await res.json().catch(() => ({}))
	if (!res.ok) {
		throw new Error((data as { detail?: string }).detail || `Request failed (${res.status})`)
	}
	return data as T
}

export async function fetchJobs(limit = 20): Promise<JobSummaryItem[]> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs?limit=${limit}`))
	const data = await parseJsonOrThrow<{ items: JobSummaryItem[] }>(res)
	return data.items
}

export async function uploadMediaAsset(
	file: File,
): Promise<{ id: string; filename: string; size_bytes: number; sha256: string }> {
	const body = new FormData()
	body.append('file', file, file.name)
	const res = await apiFetch(apiUrl('/api/v1/assets'), {
		method: 'POST',
		body,
	})
	return parseJsonOrThrow(res)
}

export async function createMediaJob(payload: {
	asset_id: string
	type: 'TRANSCRIBE' | 'MEETING' | 'LOCALIZE'
	language?: string | null
	target_langs?: string[]
	glossary_id?: string | null
	terminology_review?: boolean
}): Promise<JobSummaryItem> {
	const res = await apiFetch(apiUrl('/api/v1/jobs'), {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(payload),
	})
	return parseJsonOrThrow<JobSummaryItem>(res)
}

export async function fetchJob(jobId: string): Promise<JobDetailData> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}`))
	return parseJsonOrThrow<JobDetailData>(res)
}

export async function fetchAllSegments(jobId: string): Promise<SegmentsResponse> {
	const first = await parseJsonOrThrow<SegmentsResponse>(
		await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/segments?offset=0&limit=250`)),
	)
	const items = [...first.items]
	while (items.length < first.total) {
		const page = await parseJsonOrThrow<SegmentsResponse>(
			await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/segments?offset=${items.length}&limit=250`)),
		)
		if (page.items.length === 0) break
		items.push(...page.items)
	}
	return { ...first, items }
}

export async function patchSegment(
	segmentId: number,
	payload: {
		text?: string
		start_ms?: number
		end_ms?: number
		speaker_label?: string | null
		clear_speaker?: boolean
	},
): Promise<{ item: TranscriptSegmentItem; current_version: number; can_undo: boolean }> {
	const res = await apiFetch(apiUrl(`/api/v1/segments/${segmentId}`), {
		method: 'PATCH',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(payload),
	})
	return parseJsonOrThrow(res)
}

export async function splitSegment(
	segmentId: number,
	payload: { split_ms?: number; char_offset?: number },
): Promise<{
	items: TranscriptSegmentItem[]
	retranslate_segment_ids?: number[]
	segment_count: number
	current_version: number
	can_undo: boolean
}> {
	const res = await apiFetch(apiUrl(`/api/v1/segments/${segmentId}/split`), {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(payload),
	})
	return parseJsonOrThrow(res)
}

export async function mergeSegments(
	jobId: string,
	segmentIds: number[],
): Promise<{
	item: TranscriptSegmentItem
	retranslate_segment_ids?: number[]
	segment_count: number
	current_version: number
	can_undo: boolean
}> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/segments/merge`), {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ segment_ids: segmentIds }),
	})
	return parseJsonOrThrow(res)
}

export async function undoSegments(
	jobId: string,
): Promise<{ version: number; restored_from: number; segment_count: number; can_undo: boolean }> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/segments/undo`), {
		method: 'POST',
	})
	return parseJsonOrThrow(res)
}

export async function renameSpeaker(
	jobId: string,
	speakerId: number,
	label: string,
): Promise<{ speaker: SpeakerItem; speakers: SpeakerItem[]; current_version: number; can_undo: boolean }> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/speakers/${speakerId}`), {
		method: 'PATCH',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ label }),
	})
	return parseJsonOrThrow(res)
}

export async function fetchRevisions(jobId: string): Promise<RevisionItem[]> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/revisions`))
	const data = await parseJsonOrThrow<{ items: RevisionItem[] }>(res)
	return data.items
}

export async function saveRevision(jobId: string, note?: string): Promise<RevisionItem> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/revisions`), {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ note: note?.trim() || null }),
	})
	return parseJsonOrThrow<RevisionItem>(res)
}

export async function restoreRevision(
	jobId: string,
	version: number,
): Promise<{ version: number; restored_from: number; segment_count: number; can_undo: boolean }> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/revisions/${version}/restore`), {
		method: 'POST',
	})
	return parseJsonOrThrow(res)
}

export async function fetchExports(jobId: string): Promise<ExportRecordItem[]> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/exports`))
	const data = await parseJsonOrThrow<{ items: ExportRecordItem[] }>(res)
	return data.items
}

export async function createExport(
	jobId: string,
	format: ExportFormat,
	includeSpeakers: boolean,
	options?: { lang?: string | null; bilingual?: boolean; subtitleVersion?: string },
): Promise<ExportRecordItem> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/exports`), {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({
			format,
			include_speakers: includeSpeakers,
			lang: options?.lang || null,
			bilingual: Boolean(options?.bilingual),
			subtitle_version: options?.subtitleVersion,
		}),
	})
	return parseJsonOrThrow<ExportRecordItem>(res)
}

export const assetMediaUrl = (assetId: string) => apiUrl(`/api/v1/assets/${assetId}/media`)

export const jobExportUrl = (
	jobId: string,
	format: ExportFormat,
	includeSpeakers = false,
	inline = false,
	options?: { lang?: string | null; bilingual?: boolean; subtitleVersion?: string },
) => {
	const params = new URLSearchParams({
		include_speakers: includeSpeakers ? 'true' : 'false',
	})
	if (inline) params.set('inline', 'true')
	if (options?.lang) params.set('lang', options.lang)
	if (options?.bilingual) params.set('bilingual', 'true')
	if (options?.subtitleVersion) params.set('subtitle_version', options.subtitleVersion)
	return apiUrl(`/api/v1/jobs/${jobId}/exports/${format}?${params.toString()}`)
}

export const exportDownloadUrl = (exportId: string) => apiUrl(`/api/v1/exports/${exportId}/download`)

export interface QualityCue {
	id: string
	segment_id: number
	position: number
	part: number
	start_ms: number
	end_ms: number
	source_text: string
	target_text: string
	source_lines: string[]
	target_lines: string[]
	issues: string[]
	blocking: boolean
	review_reason: string | null
	terms_expected: number
	terms_matched: number
	metrics: { source_cps: number; target_cps: number; source_limit: number; target_limit: number }
}

export interface SubtitleQuality {
	version: string
	target_lang: string
	include_speakers: boolean
	ready: boolean
	cues: QualityCue[]
	voices: string[]
}

export interface SubtitleSuggestion {
	text: string
	translation_id: number
	translation_version: number
}

export async function fetchSubtitleQuality(jobId: string, lang: string, includeSpeakers: boolean, signal: AbortSignal) {
	const query = new URLSearchParams({ lang, include_speakers: String(includeSpeakers) })
	return parseJsonOrThrow<SubtitleQuality>(
		await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/subtitle-quality?${query}`), { signal }),
	)
}

export async function postLocalization<T>(jobId: string, path: string, quality: SubtitleQuality, options: Record<string, unknown>) {
	return parseJsonOrThrow<T>(await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/${path}`), {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({
			lang: quality.target_lang, version: quality.version, include_speakers: quality.include_speakers, ...options,
		}),
	}))
}

// ── P3 Glossaries, Translations & Dashboard Summary ──────────────────────────

export interface GlossaryItem {
	id: string
	name: string
	source_lang: string
	target_lang: string
	description: string | null
	version: number
	term_count: number
	created_at: number
	updated_at: number
}

export interface GlossaryTermItem {
	id: number
	glossary_id: string
	source_term: string
	normalized_source: string
	target_term: string
	priority: number
	case_sensitive: boolean
	notes: string | null
	created_at: number
	updated_at: number
}

export interface GlossaryDetail extends GlossaryItem {
	terms: GlossaryTermItem[]
}

export interface TranslationItem {
	id: number
	job_id: string
	segment_id: number
	target_lang: string
	translated_text: string
	lines: string[]
	model: string
	glossary_id: string | null
	glossary_version: number
	source_fingerprint?: string | null
	version?: number
	expected_term_count: number
	hit_term_count: number
	violation_count: number
	status: string
	raw_status?: string
	qa_overflow?: boolean
	qa_issues?: string[]
	error_message: string | null
	updated_at: number
}

export interface LanguageTranslationStatus {
	target_lang: string
	segment_total: number
	valid: number
	missing: number
	stale: number
	unverified: number
	failed: number
	missing_segment_ids: number[]
	stale_segment_ids: number[]
	unverified_segment_ids: number[]
	failed_segment_ids: number[]
	outdated_segment_ids: number[]
	export_ready: boolean
}

export interface JobTranslationsResponse {
	job_id: string
	target_langs: string[]
	summary: {
		total: number
		failed: number
		stale?: number
		unverified?: number
		failure_rate: number
		expected_terms: number
		hit_terms: number
		violations: number
		consistency_rate: number
	}
	language_status?: Record<string, LanguageTranslationStatus>
	items: TranslationItem[]
}

interface Latency { samples: number; p50_ms: number | null; p95_ms: number | null }

export interface DashboardSummary {
	jobs: {
		total: number
		done: number
		failed: number
		canceled: number
		success_rate: number
		media_duration_ms: number
	}
	latency: Latency
	stages: Array<Latency & { stage: string }>
	failure_reasons: Array<{ code: string; count: number }>
	job_languages: Record<string, number>
	usage: {
		calls: number
		cost_microusd: number | null
		unpriced_calls: number
		cost_microusd_per_media_minute: number | null
		providers: Array<{
			provider: string; model: string; calls: number; priced_calls: number
			cost_microusd: number | null; input_tokens: number | null
			output_tokens: number | null; audio_ms: number | null
		}>
	}
	total_translations: number
	failed_translations: number
	translation_failure_rate: number
	total_expected_terms: number
	total_matched_terms: number
	total_violations: number
	glossary_consistency_rate: number
	by_target_lang: Array<{
		target_lang: string
		total: number
		failed: number
		expected: number
		matched: number
		consistency_rate: number
	}>
	by_glossary: Array<{
		glossary_id: string
		name: string
		version: number
		expected: number
		matched: number
		violations: number
		consistency_rate: number
	}>
	top_violated_terms: Array<{
		source_term: string
		expected_target: string
		total: number
		matched: number
		violations: number
	}>
}

export async function fetchGlossaries(): Promise<GlossaryItem[]> {
	const res = await apiFetch(apiUrl('/api/v1/glossaries'))
	const data = await parseJsonOrThrow<{ items: GlossaryItem[] }>(res)
	return data.items
}

export async function createGlossary(payload: {
	name: string
	source_lang: string
	target_lang: string
	description?: string
}): Promise<GlossaryItem> {
	const res = await apiFetch(apiUrl('/api/v1/glossaries'), {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(payload),
	})
	return parseJsonOrThrow<GlossaryItem>(res)
}

export async function fetchGlossary(glossaryId: string): Promise<GlossaryDetail> {
	const res = await apiFetch(apiUrl(`/api/v1/glossaries/${glossaryId}`))
	return parseJsonOrThrow<GlossaryDetail>(res)
}

export async function deleteGlossary(glossaryId: string): Promise<void> {
	const res = await apiFetch(apiUrl(`/api/v1/glossaries/${glossaryId}`), { method: 'DELETE' })
	if (!res.ok) {
		const data = await res.json().catch(() => ({}))
		throw new Error((data as { detail?: string }).detail || 'Failed to delete glossary')
	}
}

export async function upsertGlossaryTerm(
	glossaryId: string,
	payload: {
		source_term: string
		target_term: string
		priority?: number
		case_sensitive?: boolean
		notes?: string
	},
): Promise<{ term: GlossaryTermItem; glossary_version: number }> {
	const res = await apiFetch(apiUrl(`/api/v1/glossaries/${glossaryId}/terms`), {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(payload),
	})
	return parseJsonOrThrow(res)
}

export async function deleteGlossaryTerm(glossaryId: string, termId: number): Promise<{ deleted: boolean; glossary_version: number }> {
	const res = await apiFetch(apiUrl(`/api/v1/glossaries/${glossaryId}/terms/${termId}`), {
		method: 'DELETE',
	})
	return parseJsonOrThrow(res)
}

export async function importGlossaryTerms(
	glossaryId: string,
	file: File,
): Promise<{ imported: number; created: number; updated: number; skipped: number; version: number }> {
	const body = new FormData()
	body.append('file', file, file.name)
	const res = await apiFetch(apiUrl(`/api/v1/glossaries/${glossaryId}/terms/import`), {
		method: 'POST',
		body,
	})
	return parseJsonOrThrow(res)
}

export const glossaryExportUrl = (glossaryId: string, fmt: 'csv' | 'xlsx') =>
	apiUrl(`/api/v1/glossaries/${glossaryId}/terms/export?fmt=${fmt}`)

export async function translateJob(
	jobId: string,
	payload: { target_lang: string; glossary_id?: string | null; force?: boolean },
): Promise<{
	job_id: string
	target_lang: string
	total: number
	translated: number
	failed: number
	cache_hits: number
	expected_terms: number
	hit_terms: number
	violations: number
	consistency_rate: number
	items: TranslationItem[]
}> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/translate`), {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(payload),
	})
	return parseJsonOrThrow(res)
}

export async function createTranslationOperation(
	jobId: string,
	payload: {
		target_lang: string
		segment_ids?: number[] | null
		glossary_id?: string | null
		expected_version?: number | null
		expected_segment_versions?: Array<{
			segment_id: number
			source_version?: number | null
			translation_version?: number | null
		}> | null
		force?: boolean
		only_outdated?: boolean
	},
): Promise<JobSummaryItem> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/translation-operations`), {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(payload),
	})
	return parseJsonOrThrow<JobSummaryItem>(res)
}

export async function fetchJobTranslations(jobId: string, targetLang?: string): Promise<JobTranslationsResponse> {
	const suffix = targetLang ? `?target_lang=${encodeURIComponent(targetLang)}` : ''
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/translations${suffix}`))
	return parseJsonOrThrow<JobTranslationsResponse>(res)
}

export async function patchTranslation(
	translationId: number,
	translatedText: string,
	expectedVersion?: number | null,
): Promise<TranslationItem> {
	const body: Record<string, unknown> = { translated_text: translatedText }
	if (expectedVersion != null) body.expected_version = expectedVersion
	const res = await apiFetch(apiUrl(`/api/v1/translations/${translationId}`), {
		method: 'PATCH',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(body),
	})
	return parseJsonOrThrow<TranslationItem>(res)
}

export async function fetchDashboardSummary(): Promise<DashboardSummary> {
	const res = await apiFetch(apiUrl('/api/v1/dashboard/summary'))
	return parseJsonOrThrow<DashboardSummary>(res)
}

// ── Stage B: Pre-translation Topic Summary & Terminology Review ──────────────

export interface TerminologyConflictInfo {
	kind: 'team_glossary' | 'workspace_glossary' | 'homonym'
	glossary_id?: string
	glossary_name?: string
	team_term_id?: number | null
	team_source_term?: string
	team_target_term?: string
	same_target?: boolean
	resolution?: string
	alternatives?: string[]
}

export interface TerminologyCandidateItem {
	id: string
	source_term: string
	normalized_source?: string
	target_term: string
	target_lang: string
	case_sensitive: boolean
	priority: number
	notes: string | null
	segment_ids: number[]
	segment_positions: number[]
	source_excerpt: string | null
	grounded?: boolean
	lang_warning: string | null
	status: 'APPROVED' | 'SKIPPED' | 'REMOVED'
	conflict: TerminologyConflictInfo | null
}

export interface TerminologyTeamTermItem {
	id: number | null
	glossary_id: string
	glossary_name: string
	target_lang: string
	source_term: string
	normalized_source: string
	target_term: string
	priority: number
	case_sensitive: boolean
	notes: string | null
}

export interface JobTerminologyData {
	id?: string
	job_id: string
	terminology_review: boolean
	exists: boolean
	state: 'NONE' | 'PENDING' | 'CONFIRMED' | 'AUTO'
	version: number
	snapshot_version: number
	confirmed_by: string | null
	confirmed_by_name: string | null
	confirmed_at: number | null
	topic_summary: string
	summary_degraded: boolean
	degradation_reason: string | null
	chunk_count: number
	model: string
	target_langs: string[]
	team_terms: TerminologyTeamTermItem[]
	candidates: TerminologyCandidateItem[]
	frozen_snapshot: Record<string, unknown>
	updated_at: number | null
}

export interface TerminologyConfirmResponse {
	already_confirmed: boolean
	dispatched: boolean
	job: JobSummaryItem
	terminology: JobTerminologyData
	retranslate_jobs: JobSummaryItem[]
}

export async function fetchJobTerminology(jobId: string): Promise<JobTerminologyData> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/terminology`))
	return parseJsonOrThrow<JobTerminologyData>(res)
}

export async function patchJobTerminology(
	jobId: string,
	payload: {
		expected_version: number
		topic_summary?: string | null
		candidates?: Array<Partial<TerminologyCandidateItem>> | null
	},
): Promise<JobTerminologyData> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/terminology`), {
		method: 'PATCH',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(payload),
	})
	return parseJsonOrThrow<JobTerminologyData>(res)
}

export async function extractJobTerminology(
	jobId: string,
	targetLangs?: string[],
): Promise<JobTerminologyData> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/terminology/extract`), {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ target_langs: targetLangs ?? null }),
	})
	return parseJsonOrThrow<JobTerminologyData>(res)
}

export async function confirmJobTerminology(
	jobId: string,
	payload: {
		expected_version: number
		topic_summary?: string | null
		candidates?: Array<Partial<TerminologyCandidateItem>> | null
		retranslate?: boolean
	},
): Promise<TerminologyConfirmResponse> {
	const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/terminology/confirm`), {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(payload),
	})
	return parseJsonOrThrow<TerminologyConfirmResponse>(res)
}
