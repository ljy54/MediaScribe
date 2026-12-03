import { useEffect, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { workspaceApi, type SharedContent } from '../api/workspaces'
import LocaleToggle from '../components/LocaleToggle'
import MarkdownView from '../components/MarkdownView'
import ThemeToggle from '../components/ThemeToggle'
import { useLocale } from '../contexts/LocaleContext'
import { useTheme } from '../contexts/ThemeContext'
import { getCurrentTheme } from '../styles/theme'

export default function SharedMedia() {
	const { locale, t } = useLocale()
	const { hash } = useLocation()
	const token = hash.slice(1)
	const { theme } = useTheme()
	const [data, setData] = useState<SharedContent | null>(null)
	const [error, setError] = useState('')
	const [busy, setBusy] = useState(false)
	useEffect(() => {
		let valid = true
		setData(null)
		setError('')
		if (!token) return
		void workspaceApi<SharedContent>('/shares/resolve', 'POST', { token })
			.then(result => { if (valid) setData(result) })
			.catch(failure => { if (valid) setError(failure.message) })
		return () => { valid = false }
	}, [token])

	async function loadMore(offset: number) {
		setBusy(true)
		try {
			const page = await workspaceApi<SharedContent>(`/shares/resolve?offset=${offset}`, 'POST', { token })
			setData(previous => previous ? { ...page, segments: [...previous.segments, ...page.segments] } : page)
		} catch (failure) {
			setError(failure instanceof Error ? failure.message : t('sharedMedia.loadError'))
		} finally {
			setBusy(false)
		}
	}

	return <main className="workspace-frame workspace-reading">
		<header className="workspace-heading">
			<span className="workspace-brand">{t('common.appName')}</span>
			<div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
				<LocaleToggle />
				<ThemeToggle />
			</div>
		</header>
		{(!token || error) && <p role="alert" className="workspace-error">{error || t('sharedMedia.missingToken')}</p>}
		{token && !error && !data && <p role="status">{t('sharedMedia.opening')}</p>}
		{data && !error && <>
			<h1>{data.title}</h1>
			<p>{t('sharedMedia.readOnlyExpiry', { date: new Date(data.expires_at).toLocaleString(locale) })}</p>
			{data.summary && <section className="workspace-panel"><h2>{t('sharedMedia.summary')}</h2><MarkdownView markdown={data.summary} theme={getCurrentTheme(theme)} /></section>}
			{(data.transcript || data.segments.length > 0) && <section className="workspace-panel">
				<h2>{t('sharedMedia.transcript')}</h2>
				{data.transcript && <p className="workspace-transcript">{data.transcript}</p>}
				<ol className="workspace-list">{data.segments.map((segment, index) => <li className="workspace-caption" key={index}>
					<time>{new Date(segment.start_ms).toISOString().slice(11, 19)}</time><span>{segment.text}</span>
				</li>)}</ol>
				{data.next_offset !== null && <button disabled={busy} onClick={() => void loadMore(data.next_offset!)}>{t('sharedMedia.loadMore')}</button>}
			</section>}
		</>}
	</main>
}
