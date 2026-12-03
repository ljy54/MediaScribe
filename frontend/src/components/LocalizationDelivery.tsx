import { useEffect, useState, type CSSProperties } from 'react'
import {
	exportDownloadUrl, fetchExports, postLocalization, type ExportRecordItem, type JobSummaryItem,
	type QualityCue, type SubtitleQuality, type SubtitleSuggestion,
} from '../api/jobs'
import { translateJobStatus, useLocale } from '../contexts/LocaleContext'
import { jobTerminal, useJobProgress } from '../hooks/useJobProgress'
import type { TranslationKey } from '../locales/en'
import { formatTimestampMs } from '../utils/subtitleMetrics'

interface Props {
	jobId: string
	quality: SubtitleQuality
	canEdit: boolean
	derived: JobSummaryItem[]
	records: ExportRecordItem[]
	onRecords: (records: ExportRecordItem[]) => void
	onOperation: (job: JobSummaryItem) => void
	onQuality: (quality: SubtitleQuality) => void
	onSeek: (cue: QualityCue) => void
	onApply: (suggestion: SubtitleSuggestion) => Promise<void>
	cardStyle: CSSProperties
	buttonStyle: (primary?: boolean, disabled?: boolean) => CSSProperties
}

const rowStyle: CSSProperties = { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 12px' }

export default function LocalizationDelivery({
	jobId, quality, canEdit, derived, records, onRecords, onOperation, onQuality, onSeek, onApply, cardStyle, buttonStyle,
}: Props) {
	const { t, locale } = useLocale()
	const [taskId, setTaskId] = useState(() =>
		derived.find(item => item.render_mode && item.target_langs?.includes(quality.target_lang))?.id ?? null,
	)
	const { job: live, action } = useJobProgress(taskId)
	const [selectedId, setSelectedId] = useState('')
	const [voiceChoice, setVoiceChoice] = useState('')
	const [rate, setRate] = useState(0)
	const [mix, setMix] = useState<'replace' | 'duck'>('replace')
	const [reason, setReason] = useState('')
	const [suggestion, setSuggestion] = useState<SubtitleSuggestion | null>(null)
	const [busy, setBusy] = useState(false)
	const [error, setError] = useState('')
	const voice = quality.voices.includes(voiceChoice) ? voiceChoice : quality.voices[0] ?? ''
	const flagged = quality.cues.filter(cue => cue.issues.length)
	const pending = flagged.filter(cue => !cue.review_reason).length
	const cue = quality.cues.find(item => item.id === selectedId) ?? flagged[0] ?? quality.cues[0]
	const preview = cue && records.find(item =>
		item.format === 'wav' && item.options.cue_id === cue.id && item.options.voice === voice && item.options.rate === rate,
	)
	const liveStatus = live?.status
	const running = Boolean(taskId && !['DONE', 'FAILED', 'CANCELED'].includes(liveStatus ?? ''))

	useEffect(() => {
		if (liveStatus !== 'DONE') return
		let active = true
		void fetchExports(jobId).then(items => {
			if (active) onRecords(items)
		}).catch(err => {
			if (active) setError(err instanceof Error ? err.message : '')
		})
		return () => { active = false }
	}, [jobId, liveStatus, taskId, onRecords])

	async function perform(operation: () => Promise<void>) {
		setBusy(true)
		setError('')
		try {
			await operation()
		} catch (err) {
			setError(err instanceof Error ? err.message : t('job.exportFailed'))
		} finally {
			setBusy(false)
		}
	}

	function queue(mode: 'subtitles' | 'dub' | 'clip', regenerate = false) {
		void perform(async () => {
			const result = mode === 'clip'
				? await postLocalization<JobSummaryItem>(jobId, 'dub-clips', quality, { cue_id: cue.id, voice, rate, regenerate })
				: await postLocalization<JobSummaryItem>(jobId, 'video-exports', quality, { mode, voice: voice || null, rate, mix })
			setTaskId(result.id)
			onOperation(result)
			if (jobTerminal(result)) onRecords(await fetchExports(jobId))
		})
	}

	return (
		<section style={cardStyle} id="job-subtitle-quality" aria-labelledby="subtitle-quality-title">
			<div style={{ ...rowStyle, justifyContent: 'space-between' }}>
				<h2 id="subtitle-quality-title" style={{ fontSize: 16, margin: 0 }}>{t('delivery.quality')}</h2>
				<output aria-live="polite">
					{pending ? t('delivery.pending', { count: pending }) : t('delivery.ready', { count: quality.cues.length })}
				</output>
			</div>
			{cue && (
				<div style={{ display: 'grid', gap: 8, marginTop: 12, fontSize: 13 }}>
					<div style={rowStyle}>
						<label>
							{t('delivery.cue')}{' '}
							<select value={cue.id} onChange={event => {
								setSelectedId(event.target.value)
								setReason('')
								setSuggestion(null)
							}}>
								{quality.cues.map(item => (
									<option value={item.id} key={item.id}>
										{item.issues.length && !item.review_reason ? '• ' : ''}#{item.position + 1}.{item.part + 1} · {formatTimestampMs(item.start_ms)}
									</option>
								))}
							</select>
						</label>
						<button type="button" style={buttonStyle()} onClick={() => onSeek(cue)}>{t('delivery.seek')}</button>
						<span>{t('delivery.speed', { source: cue.metrics.source_cps, target: cue.metrics.target_cps })}</span>
						{cue.terms_expected > 0 && <span>{t('delivery.terms', { matched: cue.terms_matched, total: cue.terms_expected })}</span>}
					</div>
					<div>{cue.source_lines.join(' / ')}</div>
					<strong>{cue.target_lines.join(' / ')}</strong>
					{cue.issues.length > 0 && <div>{cue.issues.map(code => t(`delivery.issue.${code}` as TranslationKey)).join(' · ')}</div>}
					{cue.review_reason && <div>{t('delivery.reviewed', { reason: cue.review_reason })}</div>}
					{canEdit && !cue.blocking && cue.issues.length > 0 && !cue.review_reason && (
						<div style={rowStyle}>
							<input aria-label={t('delivery.reason')} placeholder={t('delivery.reason')} value={reason} maxLength={500}
								onChange={event => setReason(event.target.value)} />
							<button type="button" disabled={busy || !reason.trim()} style={buttonStyle(false, busy || !reason.trim())}
								onClick={() => void perform(async () => {
									onQuality(await postLocalization<SubtitleQuality>(jobId, 'subtitle-quality/reviews', quality, { cue_id: cue.id, reason }))
									setReason('')
								})}>{t('delivery.review')}</button>
							{cue.issues.some(issue => ['LINE_WIDTH', 'LINE_COUNT', 'READING_SPEED'].includes(issue)) &&
								<button type="button" disabled={busy} style={buttonStyle(false, busy)} onClick={() => void perform(async () => {
									setSuggestion(await postLocalization<SubtitleSuggestion>(jobId, 'subtitle-quality/suggestions', quality, { cue_id: cue.id }))
								})}>{t('delivery.shorten')}</button>}
						</div>
					)}
					{suggestion && (
						<div style={rowStyle}>
							<span>{suggestion.text}</span>
							<button type="button" disabled={busy} style={buttonStyle()} onClick={() => void perform(async () => {
								await onApply(suggestion)
								setSuggestion(null)
							})}>{t('delivery.apply')}</button>
						</div>
					)}
				</div>
			)}
			{canEdit && (
				<div style={{ borderTop: '1px solid color-mix(in srgb, currentColor 17%, transparent)', marginTop: 14, paddingTop: 12 }}>
					<div style={rowStyle}>
						<button type="button" disabled={busy || running || !quality.ready} style={buttonStyle(true, busy || running || !quality.ready)}
							onClick={() => queue('subtitles')}>{t('delivery.subtitleMp4')}</button>
						{quality.voices.length > 0 && (
							<>
								<label>{t('delivery.voice')}{' '}<select value={voice} onChange={event => setVoiceChoice(event.target.value)}>
									{quality.voices.map(item => <option key={item}>{item}</option>)}
								</select></label>
								<label>{t('delivery.rate')}{' '}<input type="number" min={-20} max={35} step={1} value={rate}
									style={{ width: '5em' }} onChange={event => setRate(Math.max(-20, Math.min(35, Math.trunc(Number(event.target.value)))))}
								/>%</label>
								<label>{t('delivery.mix')}{' '}<select value={mix} onChange={event => setMix(event.target.value === 'duck' ? 'duck' : 'replace')}>
									<option value="replace">{t('delivery.replace')}</option><option value="duck">{t('delivery.duck')}</option>
								</select></label>
								<button type="button" disabled={busy || running || !quality.ready} style={buttonStyle(false, busy || running || !quality.ready)}
									onClick={() => queue('dub')}>{t('delivery.dubMp4')}</button>
							</>
						)}
					</div>
					{cue && voice && !cue.blocking && (
						<div style={{ ...rowStyle, marginTop: 8 }}>
							<button type="button" disabled={busy || running} style={buttonStyle(false, busy || running)}
								onClick={() => queue('clip')}>{t('delivery.preview')}</button>
							<button type="button" disabled={busy || running} style={buttonStyle(false, busy || running)}
								onClick={() => queue('clip', true)}>{t('delivery.regenerate')}</button>
							{preview && <audio aria-label={t('delivery.preview')} controls preload="none" src={exportDownloadUrl(preview.id)} />}
						</div>
					)}
				</div>
			)}
			{live && <div style={{ ...rowStyle, marginTop: 12 }} role="status">
				{translateJobStatus(live.status, locale)}
				<progress aria-label={t('job.progressAria')} value={live.progress} max={100} />
				{live.error_message && <span>{live.error_message}</span>}
				{live.export_ids?.map(id => {
					const record = records.find(item => item.id === id)
					return record && <a href={exportDownloadUrl(id)} key={id} download>{record.filename}</a>
				})}
				{canEdit && (running || live.status === 'FAILED' || live.status === 'CANCELED') && (
					<button type="button" disabled={busy} style={buttonStyle(false, busy)}
						onClick={() => void perform(() => action(running ? 'cancel' : 'retry'))}>
						{running ? t('common.cancel') : t('delivery.retry')}
					</button>
				)}
			</div>}
			{error && <p role="alert">{error}</p>}
		</section>
	)
}
