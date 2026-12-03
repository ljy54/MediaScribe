import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { askKnowledge, citationPath, type Citation, type Claim, type IndexStatus } from '../api/knowledge'
import { workspaceApi } from '../api/workspaces'
import ActionBoard from '../components/ActionBoard'
import { translate, useLocale } from '../contexts/LocaleContext'
import { useWorkspace } from '../contexts/WorkspaceContext'
import { formatTimestampMs } from '../utils/subtitleMetrics'

const details = (citation: Citation) => citation.start_ms !== null
	? formatTimestampMs(citation.start_ms) : citation.section === 'summary' ? translate('knowledge.summary') : translate('knowledge.transcript')

export default function Knowledge() {
	const { t } = useLocale()
	const { team, canEdit } = useWorkspace()
	const [params] = useSearchParams()
	const actions = params.get('view') === 'actions'
	const job = params.get('job_id')
	const meeting = params.get('meeting_id')
	const source = job ? { job_id: job } : meeting ? { meeting_id: meeting } : {}
	const [index, setIndex] = useState<IndexStatus | null>(null)
	const [indexError, setIndexError] = useState('')
	const [syncing, setSyncing] = useState(false)
	const [question, setQuestion] = useState('')
	const [asked, setAsked] = useState('')
	const [claims, setClaims] = useState<Claim[]>([])
	const [sources, setSources] = useState<Citation[]>([])
	const [refusal, setRefusal] = useState('')
	const [mode, setMode] = useState('')
	const [error, setError] = useState('')
	const [busy, setBusy] = useState(false)
	const flight = useRef<AbortController | null>(null)

	const loadIndex = useCallback(async () => {
		try {
			setIndex(await workspaceApi<IndexStatus>('/kb/status'))
			setIndexError('')
		} catch (failure) { setIndexError(failure instanceof Error ? failure.message : t('knowledge.indexUnavailable')) }
	}, [t])

	useEffect(() => {
		void loadIndex()
		const timer = window.setInterval(() => void loadIndex(), 8000)
		return () => { window.clearInterval(timer); flight.current?.abort() }
	}, [loadIndex])

	async function sync() {
		setSyncing(true)
		setIndexError('')
		try {
			await workspaceApi('/kb/sync', 'POST')
			await loadIndex()
		} catch (failure) {
			setIndexError(failure instanceof Error ? failure.message : t('knowledge.syncError'))
		} finally { setSyncing(false) }
	}

	async function submit(event: FormEvent<HTMLFormElement>) {
		event.preventDefault()
		const clean = question.trim()
		if (clean.length < 2 || busy) return
		setAsked(clean)
		setClaims([])
		setSources([])
		setRefusal('')
		setMode('')
		setError('')
		setBusy(true)
		const controller = new AbortController()
		flight.current = controller
		try {
			await askKnowledge(clean, controller.signal, item => {
				if (item.kind === 'sources') setSources(item.data.items)
				if (item.kind === 'claim') setClaims(previous => [...previous, item.data])
				if (item.kind === 'refusal') setRefusal(item.data.message)
				if (item.kind === 'done') setMode(item.data.mode)
			})
		} catch (failure) {
			if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : t('knowledge.askError'))
		} finally {
			if (flight.current === controller) { flight.current = null; setBusy(false) }
		}
	}

	return <main className="workspace-frame knowledge-page">
		<header className="knowledge-heading">
			<div><h1>{t('knowledge.title')}</h1><p>{team?.name}</p></div>
			<div className="knowledge-index">
				{index && <span>{t('knowledge.indexedCount', { indexed: index.indexed_sources, eligible: index.eligible_sources })}</span>}
				{canEdit && <button type="button" disabled={syncing || index?.pending_sources === 0} onClick={() => void sync()}>
					{syncing ? t('knowledge.startingSync') : t('knowledge.syncIndex')}
				</button>}
			</div>
		</header>
		{indexError && <p role="alert" className="workspace-error">{indexError}</p>}
		<nav aria-label={t('knowledge.tabsAria')} className="knowledge-tabs">
			<Link to="/knowledge" aria-current={actions ? undefined : 'page'}>{t('knowledge.tabAsk')}</Link>
			<Link to="/knowledge?view=actions" aria-current={actions ? 'page' : undefined}>{t('knowledge.tabActions')}</Link>
		</nav>
		{actions ? <ActionBoard source={source} /> : <div className="knowledge-desk">
			<section className="workspace-panel knowledge-answer" aria-labelledby="ask-knowledge-title">
				<h2 id="ask-knowledge-title">{t('knowledge.askTitle')}</h2>
				<form className="workspace-form" onSubmit={submit}>
					<label className="workspace-accessible" htmlFor="knowledge-question">{t('knowledge.questionLabel')}</label>
					<textarea id="knowledge-question" rows={3} value={question} maxLength={500}
						onChange={event => setQuestion(event.target.value)} placeholder={t('knowledge.questionPlaceholder')} />
					<div className="workspace-actions">
						<button className="workspace-primary" disabled={busy || question.trim().length < 2}>{t('knowledge.askButton')}</button>
						{busy && <button type="button" onClick={() => flight.current?.abort()}>{t('knowledge.stopButton')}</button>}
					</div>
				</form>
				{asked && <div className="knowledge-response" aria-live="polite">
					<h3>{asked}</h3>
					{mode === 'extractive' && claims.length > 0 && <p className="knowledge-mode">{t('knowledge.matchingExcerpts')}</p>}
					{claims.map((claim, index) => <p key={index}>
						{claim.text}{' '}<Link to={citationPath(claim.citation)} aria-label={t('knowledge.citationAria', { index: index + 1, title: claim.citation.title })}>[{index + 1}]</Link>
					</p>)}
					{refusal && <p>{refusal}</p>}
					{busy && <p role="status">{sources.length ? t('knowledge.checkingSources') : t('knowledge.searchingIndex')}</p>}
				</div>}
				{error && <p role="alert" className="workspace-error">{error}</p>}
			</section>
			<aside className="workspace-panel knowledge-sources" aria-labelledby="knowledge-sources-title">
				<h2 id="knowledge-sources-title">{t('knowledge.sourcesTitle')}</h2>
				{!sources.length && <p>{asked ? t('knowledge.noMatchingPassages') : t('knowledge.passagesHint')}</p>}
				<ol className="workspace-list">{sources.map(citation => <li key={citation.id}>
					<Link to={citationPath(citation)}>{citation.title}</Link>
					<small>{details(citation)}</small>
					<p>{citation.excerpt}</p>
				</li>)}</ol>
			</aside>
		</div>}
	</main>
}
