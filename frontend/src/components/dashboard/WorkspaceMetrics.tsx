import type { DashboardSummary } from '../../api/jobs'
import { translate, translateJobStatus, useLocale, type AppLocale } from '../../contexts/LocaleContext'

const time = (ms: number | null, locale: AppLocale) => {
	if (ms === null) return '—'
	if (ms < 60_000) return translate('duration.seconds', { n: (ms / 1000).toFixed(1) }, locale)
	return translate('duration.minutes', { n: (ms / 60_000).toFixed(1) }, locale)
}
const money = (micro: number | null, locale: AppLocale) =>
	micro === null ? '—' : `$${(micro / 1_000_000).toLocaleString(locale, { maximumFractionDigits: 6 })}`

export default function WorkspaceMetrics({ summary }: { summary: DashboardSummary }) {
	const { locale, t } = useLocale()
	const { jobs, latency, usage } = summary
	const metrics = [
		[t('metrics.jobs'), jobs.total],
		[t('metrics.successRate'), jobs.done + jobs.failed ? `${(jobs.success_rate * 100).toFixed(1)}%` : '—'],
		[t('metrics.mediaDuration'), time(jobs.media_duration_ms, locale)],
		[t('metrics.p95'), time(latency.p95_ms, locale)],
		[t('metrics.costUsd'), money(usage.cost_microusd, locale)],
		[t('metrics.costPerMin'), money(usage.cost_microusd_per_media_minute, locale)],
	]
	return <section className="workspace-frame workspace-metrics">
		<h2>{t('metrics.title')}</h2>
		<dl className="workspace-metric-grid">{metrics.map(([name, value]) =>
			<div key={String(name)}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
		<p>{t('metrics.summaryLine', { done: jobs.done, failed: jobs.failed, canceled: jobs.canceled, p50: time(latency.p50_ms, locale) })}</p>
		<div className="workspace-columns">
			<div className="workspace-panel">
				<h3>{t('metrics.stageLatency')}</h3>
				{summary.stages.length ? <ul className="workspace-list">{summary.stages.map(stage =>
					<li className="workspace-row" key={stage.stage}>
						<span>{translateJobStatus(stage.stage, locale)}<small>{t('metrics.samplesCompleted', { count: stage.samples })}</small></span>
						<span>P50 {time(stage.p50_ms, locale)} · P95 {time(stage.p95_ms, locale)}</span>
					</li>)}</ul> : <p>{t('metrics.noStages')}</p>}
			</div>
			<div className="workspace-panel">
				<h3>{t('metrics.failureReasons')}</h3>
				{summary.failure_reasons.length ? <ul className="workspace-list">{summary.failure_reasons.map(reason =>
					<li className="workspace-row" key={reason.code}><span>{reason.code}</span><strong>{reason.count}</strong></li>)}</ul> : <p>{t('metrics.noFailedJobs')}</p>}
				<h3>{t('metrics.jobLanguages')}</h3>
				{Object.entries(summary.job_languages).length ? <ul className="workspace-list">{Object.entries(summary.job_languages).map(([lang, count]) =>
					<li className="workspace-row" key={lang}><span>{lang}</span><strong>{count}</strong></li>)}</ul> : <p>{t('metrics.noJobsYet')}</p>}
			</div>
		</div>
		<div className="workspace-panel">
			<h3>{t('metrics.providerUsage')}</h3>
			<p>{t('metrics.calls', { count: usage.calls })}{usage.unpriced_calls > 0 && t('metrics.unpricedCalls', { count: usage.unpriced_calls })}</p>
			<ul className="workspace-list">{usage.providers.map(provider => <li className="workspace-row" key={`${provider.provider}/${provider.model}`}>
				<div><strong>{provider.model}</strong><small>{provider.provider} · {t('metrics.calls', { count: provider.calls })}</small></div>
				<span>{provider.audio_ms !== null && t('metrics.audioLabel', { duration: time(provider.audio_ms, locale) })}
					{provider.input_tokens !== null && t('metrics.inputTokens', { count: provider.input_tokens.toLocaleString(locale) })}
					{provider.output_tokens !== null && t('metrics.outputTokens', { count: provider.output_tokens.toLocaleString(locale) })}
					{money(provider.cost_microusd, locale)}</span>
			</li>)}</ul>
		</div>
	</section>
}
