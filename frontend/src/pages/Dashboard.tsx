import { useState, useEffect, useContext, useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import { translateLanguageName, useLocale } from '../contexts/LocaleContext'
import { ThemeContext } from '../contexts/ThemeContext'
import type { TranslationKey } from '../locales/en'
import { apiFetch, apiUrl } from '../utils/api'
import { fetchDashboardSummary, type DashboardSummary } from '../api/jobs'
import { AppTheme, lightTheme, darkTheme } from '../styles/theme'
import { DashboardStats, FeatureSuggestion } from '../types'
import { formatMeetingDateShort } from '../utils/datetime'
import Spinner from '../components/Spinner'
import WorkspaceMetrics from '../components/dashboard/WorkspaceMetrics'
import StatCard from '../components/dashboard/StatCard'
import BarChart from '../components/dashboard/BarChart'
import PieChart from '../components/dashboard/PieChart'
import FeedbackTable from '../components/dashboard/FeedbackTable'
import LegalFooter from '../components/LegalFooter'

export default function Dashboard() {
	const { locale, t } = useLocale()
	const navigate = useNavigate()
	const themeContext = useContext(ThemeContext)
	if (!themeContext) throw new Error('ThemeContext not found')
	const { theme } = themeContext
	const currentThemeColors: AppTheme = theme === 'light' ? lightTheme : darkTheme

	const [stats, setStats] = useState<DashboardStats | null>(null)
	const [summary, setSummary] = useState<DashboardSummary | null>(null)
	const [isLoading, setIsLoading] = useState(true)
	const [error, setError] = useState<string | null>(null)
	const [timeframe, setTimeframe] = useState<'all_time' | 'today'>('all_time')

	const fetchStats = useCallback(async () => {
		try {
			const [response, summaryRes] = await Promise.all([
				apiFetch(apiUrl('/api/dashboard/stats')),
				fetchDashboardSummary().catch(() => null),
			])
			if (!response.ok) throw new Error(t('dashboard.fetchError'))
			setStats(await response.json())
			setSummary(summaryRes)
		} catch (err) {
			setError(err instanceof Error ? err.message : t('dashboard.unknownError'))
		} finally {
			setIsLoading(false)
		}
	}, [t])

	useEffect(() => {
		document.body.style.backgroundColor = currentThemeColors.background
		fetchStats()
	}, [currentThemeColors.background, fetchStats])

	const cardColors = {
		green: {
			bg: theme === 'light' ? '#f0fdf4' : '#143623',
			border: theme === 'light' ? '#a7f3d0' : '#15803d',
			text: theme === 'light' ? '#15803d' : '#a7f3d0',
		},
		blue: { bg: theme === 'light' ? '#eff6ff' : '#1e3a8a', border: theme === 'light' ? '#bfdbfe' : '#1e40af', text: theme === 'light' ? '#1d4ed8' : '#bfdbfe' },
		amber: {
			bg: theme === 'light' ? '#fffbeb' : '#422006',
			border: theme === 'light' ? '#fde68a' : '#b45309',
			text: theme === 'light' ? '#b45309' : '#fde68a',
		},
		purple: {
			bg: theme === 'light' ? '#f5f3ff' : '#2c1e48',
			border: theme === 'light' ? '#ddd6fe' : '#5b21b6',
			text: theme === 'light' ? '#5b21b6' : '#ddd6fe',
		},
		pink: { bg: theme === 'light' ? '#fdf2f8' : '#571332', border: theme === 'light' ? '#fbcfe8' : '#db2777', text: theme === 'light' ? '#db2777' : '#fbcfe8' },
		sky: { bg: theme === 'light' ? '#f0f9ff' : '#0c2f4a', border: theme === 'light' ? '#bae6fd' : '#0ea5e9', text: theme === 'light' ? '#0ea5e9' : '#bae6fd' },
	}

	if (isLoading)
		return (
			<div
				style={{
					color: currentThemeColors.text,
					display: 'flex',
					alignItems: 'center',
					justifyContent: 'center',
					gap: '10px',
					paddingTop: '50px',
				}}>
				<Spinner label={t('dashboard.loadingAria')} />
				{t('dashboard.loading')}
			</div>
		)
	if (error) return <div style={{ color: 'red', textAlign: 'center', paddingTop: '50px' }}>{t('common.errorPrefix', { message: error })}</div>
	if (!stats) return <div style={{ color: currentThemeColors.text, textAlign: 'center', paddingTop: '50px' }}>{t('dashboard.noStats')}</div>

	const displayStats = stats[timeframe]
	const lengthLabel = (key: string) => {
		const map: Record<string, TranslationKey> = {
			essence: 'summaryLength.essence',
			briefing: 'summaryLength.briefing',
			recap: 'summaryLength.recap',
			narrative: 'summaryLength.narrative',
			minutes: 'summaryLength.minutes',
		}
		const mapped = map[key.toLowerCase()]
		return mapped ? t(mapped) : key
	}
	return (
		<div
			style={{
				backgroundColor: currentThemeColors.background,
				color: currentThemeColors.text,
				padding: '24px',
				fontFamily: "'Inter Variable', 'Inter', sans-serif",
				minHeight: '100vh',
			}}>
			<button
				onClick={() => navigate('/record')}
				style={{
					background: 'none',
					border: 'none',
					cursor: 'pointer',
					color: currentThemeColors.secondaryText,
					fontSize: '15px',
					display: 'inline-flex',
					alignItems: 'center',
					gap: '8px',
					padding: '0',
					marginBottom: '24px',
				}}>
				{t('dashboard.backToRecordings')}
			</button>

			<header style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '32px', flexWrap: 'wrap', gap: '16px' }}>
				<div>
					<h1 style={{ margin: '0 0 4px 0', fontSize: '28px', fontWeight: 'bold' }}>{t('dashboard.title')}</h1>
					<p style={{ margin: 0, color: currentThemeColors.secondaryText }}>{t('dashboard.subtitle')}</p>
				</div>
				<div style={{ display: 'flex', backgroundColor: currentThemeColors.backgroundSecondary, borderRadius: '8px', padding: '4px' }}>
					<button
						onClick={() => setTimeframe('today')}
						style={{
							padding: '6px 12px',
							border: 'none',
							borderRadius: '6px',
							backgroundColor: timeframe === 'today' ? currentThemeColors.body : 'transparent',
							color: currentThemeColors.text,
							cursor: 'pointer',
						}}>
						{t('dashboard.today')}
					</button>
					<button
						onClick={() => setTimeframe('all_time')}
						style={{
							padding: '6px 12px',
							border: 'none',
							borderRadius: '6px',
							backgroundColor: timeframe === 'all_time' ? currentThemeColors.body : 'transparent',
							color: currentThemeColors.text,
							cursor: 'pointer',
						}}>
						{t('dashboard.allTime')}
					</button>
				</div>
			</header>

			<div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(250px, 1fr))', gap: '20px', marginBottom: '32px' }}>
				<StatCard title={t('dashboard.summariesGenerated')} value={displayStats.total_summaries} icon="📝" color={cardColors.blue} />
				<StatCard title={t('dashboard.wordsTranscribed')} value={displayStats.total_words} icon="✍️" color={cardColors.amber} />
				<StatCard title={t('dashboard.totalHours')} value={displayStats.total_duration_seconds} format="hours" icon="⏱️" color={cardColors.green} />
			</div>

			<div
				style={{
					backgroundColor: currentThemeColors.body,
					padding: '20px',
					borderRadius: '12px',
					border: `1px solid ${currentThemeColors.border}`,
					marginBottom: '32px',
				}}>
				<h3 style={{ margin: '0 0 16px 0', fontSize: '16px', fontWeight: 500 }}>{t('dashboard.interestingFacts')}</h3>
				<div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '20px' }}>
					<StatCard title={t('dashboard.avgSummaryWords')} value={stats.interesting_facts.avg_summary_words} icon="📊" color={cardColors.purple} />
					<StatCard title={t('dashboard.busiestHour')} value={stats.interesting_facts.busiest_hour} icon="⏰" color={cardColors.sky} />
				</div>
			</div>

			{summary && <WorkspaceMetrics summary={summary} />}

			{summary && (
				<div
					style={{
						backgroundColor: currentThemeColors.body,
						padding: '20px',
						borderRadius: '12px',
						border: `1px solid ${currentThemeColors.border}`,
						marginBottom: '32px',
					}}>
					<div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px', flexWrap: 'wrap', gap: '10px' }}>
						<h3 style={{ margin: 0, fontSize: '16px', fontWeight: 500 }}>{t('dashboard.translationConsistencyTitle')}</h3>
						<button
							type="button"
							onClick={() => navigate('/glossaries')}
							style={{
								padding: '6px 12px',
								borderRadius: '6px',
								border: `1px solid ${currentThemeColors.border}`,
								backgroundColor: currentThemeColors.backgroundSecondary,
								color: currentThemeColors.text,
								cursor: 'pointer',
								fontSize: '13px',
								fontFamily: 'inherit',
							}}>
							{t('dashboard.manageGlossaries')}
						</button>
					</div>
					<div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '16px', marginBottom: '16px' }}>
						<StatCard title={t('dashboard.glossaryConsistency')} value={`${(summary.glossary_consistency_rate * 100).toFixed(1)}%`} icon="📖" color={cardColors.green} />
						<StatCard title={t('dashboard.translatedSegments')} value={summary.total_translations} icon="🌐" color={cardColors.blue} />
						<StatCard title={t('dashboard.translationFailureRate')} value={`${(summary.translation_failure_rate * 100).toFixed(2)}%`} icon="⚠️" color={cardColors.amber} />
						<StatCard title={t('dashboard.termHitsExpected')} value={`${summary.total_matched_terms} / ${summary.total_expected_terms}`} icon="✅" color={cardColors.purple} />
					</div>
					{summary.by_glossary.length > 0 && (
						<div style={{ marginTop: '12px', fontSize: '13px', color: currentThemeColors.secondaryText }}>
							<strong style={{ color: currentThemeColors.text }}>{t('dashboard.byGlossary')}</strong>{' '}
							{summary.by_glossary.map((g) => `${g.name} (v${g.version}): ${(g.consistency_rate * 100).toFixed(1)}% (${g.matched}/${g.expected})`).join(' · ')}
						</div>
					)}
					{summary.top_violated_terms.length > 0 && (
						<div style={{ marginTop: '8px', fontSize: '13px', color: '#d97706' }}>
							{t('dashboard.topMismatches')}{' '}
							{summary.top_violated_terms.map((tItem) => `${tItem.source_term} → ${tItem.expected_target} (${tItem.violations}/${tItem.total})`).join(', ')}
						</div>
					)}
				</div>
			)}

			<div
				style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: '32px', marginBottom: '32px', alignItems: 'flex-start' }}>
				<div style={{ backgroundColor: currentThemeColors.body, padding: '20px', borderRadius: '12px', border: `1px solid ${currentThemeColors.border}` }}>
					<BarChart title={t('dashboard.deviceTypes')} data={stats.device_distribution} theme={currentThemeColors} />
				</div>
				<div style={{ backgroundColor: currentThemeColors.body, padding: '20px', borderRadius: '12px', border: `1px solid ${currentThemeColors.border}` }}>
					<PieChart title={t('dashboard.feedbackDist')} data={stats.feedback_counts} theme={currentThemeColors} />
				</div>
			</div>

			<div
				style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: '32px', marginBottom: '32px', alignItems: 'flex-start' }}>
				<div style={{ backgroundColor: currentThemeColors.body, padding: '20px', borderRadius: '12px', border: `1px solid ${currentThemeColors.border}` }}>
					<BarChart title={t('dashboard.lengthPrefs')} data={stats.length_distribution} theme={currentThemeColors} formatKey={lengthLabel} />
				</div>
				<div style={{ backgroundColor: currentThemeColors.body, padding: '20px', borderRadius: '12px', border: `1px solid ${currentThemeColors.border}` }}>
					<BarChart title={t('dashboard.langPrefs')} data={stats.language_distribution} theme={currentThemeColors} formatKey={(k) => translateLanguageName(k, locale)} />
				</div>
			</div>

			<div
				style={{
					backgroundColor: currentThemeColors.body,
					padding: '20px',
					borderRadius: '12px',
					border: `1px solid ${currentThemeColors.border}`,
					marginBottom: '32px',
				}}>
				<h3 style={{ margin: '0 0 16px 0', fontSize: '16px', fontWeight: 500 }}>{t('dashboard.featureSuggestions')}</h3>
				<div style={{ maxHeight: '300px', overflowY: 'auto' }}>
					{stats.feature_suggestions.length > 0 ? (
						<ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
							{stats.feature_suggestions.map((item: FeatureSuggestion) => (
								<li
									key={item.id}
									style={{
										padding: '12px',
										borderBottom: `1px solid ${currentThemeColors.backgroundSecondary}`,
										display: 'flex',
										alignItems: 'baseline',
										gap: '12px',
									}}>
									<p
										style={{
											margin: 0,
											flexGrow: 1,
											fontWeight: 500,
											textDecoration: item.status === 'done' ? 'line-through' : 'none',
											color: item.status === 'done' ? currentThemeColors.secondaryText : currentThemeColors.text,
										}}>
										{item.suggestion}
									</p>
									<span style={{ flexShrink: 0, fontSize: '12px', color: currentThemeColors.secondaryText, whiteSpace: 'nowrap' }}>
										{formatMeetingDateShort(item.submitted_at, locale)}
									</span>
								</li>
							))}
						</ul>
					) : (
						<p style={{ color: currentThemeColors.secondaryText, textAlign: 'center', padding: '20px 0' }}>{t('dashboard.noSuggestions')}</p>
					)}
				</div>
			</div>

			<div style={{ backgroundColor: currentThemeColors.body, padding: '20px', borderRadius: '12px', border: `1px solid ${currentThemeColors.border}` }}>
				<h2 style={{ margin: '0 0 16px 0', fontSize: '20px', fontWeight: 'bold' }}>{t('dashboard.feedbackLog')}</h2>
				<FeedbackTable entries={stats.feedback_log} theme={currentThemeColors} />
			</div>
			<LegalFooter theme={currentThemeColors} style={{ marginTop: '24px' }} />
		</div>
	)
}
