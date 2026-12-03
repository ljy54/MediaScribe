import { getLocale, translate, type AppLocale } from '../contexts/LocaleContext'
import type { TranslationKey } from '../locales/en'

/**
 * Turns the backend's processing_stage / processing_total into a progress
 * label like "Step 2 of 3 · Identifying speakers".
 *
 * The pipeline differs by origin, which is why the backend sends the total:
 *   fresh recording  (2) — diarize, summarize        (already transcribed live)
 *   reprocessing old (3) — transcribe, diarize, summarize
 */
const LABEL_KEYS: Record<string, TranslationKey> = {
	transcribing: 'stage.transcribing',
	diarizing: 'stage.diarizing',
	segmenting: 'stage.segmenting',
	translating: 'stage.translating',
	summarizing: 'stage.summarizing',
}

// Longest pipeline first; a run's stages are the last `total` of these.
const PIPELINE = ['transcribing', 'diarizing', 'segmenting', 'translating', 'summarizing']

export interface StageProgress {
	label: string
	step: number | null
	total: number | null
}

export function describeStage(
	stage: string | null,
	total: number | null,
	fallback?: string,
	locale: AppLocale = getLocale(),
): StageProgress {
	const resolvedFallback = fallback ?? translate('stage.processing', undefined, locale)
	const key = stage ? LABEL_KEYS[stage] : undefined
	if (!stage || !key) return { label: resolvedFallback, step: null, total: null }
	const name = translate(key, undefined, locale)

	if (!total || total <= 0) return { label: name, step: null, total: null }

	// Take the tail of the pipeline matching this run's length, so a 2-step run
	// correctly reports diarizing as step 1 rather than step 2.
	const stages = PIPELINE.slice(Math.max(0, PIPELINE.length - total))
	const index = stages.indexOf(stage)
	if (index === -1) return { label: name, step: null, total: null }
	return { label: name, step: index + 1, total: stages.length }
}

/** "Identifying speakers… 2/3", or just the label when the count is unknown. */
export function stageText(
	stage: string | null,
	total: number | null,
	fallback?: string,
	locale: AppLocale = getLocale(),
): string {
	const { label, step, total: n } = describeStage(stage, total, fallback, locale)
	return step && n ? `${label}… ${step}/${n}` : `${label}…`
}
