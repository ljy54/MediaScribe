import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { workspaceApi } from '../api/workspaces'
import type { ActionItem, ActionProposal, ActionStatus, SourceSelection } from '../api/knowledge'
import { useLocale } from '../contexts/LocaleContext'
import { useWorkspace } from '../contexts/WorkspaceContext'
import type { TranslationKey } from '../locales/en'

const stateKey: Record<ActionStatus, TranslationKey> = { TODO: 'actions.todo', DOING: 'actions.doing', DONE: 'actions.done' }
const states: ActionStatus[] = ['TODO', 'DOING', 'DONE']
const PAGE_SIZE = 50

function ProposalReview({ proposal, busy, error, close, resolve }: {
	proposal: ActionProposal
	busy: boolean
	error: string
	close: () => void
	resolve: (operation: 'confirm' | 'dismiss') => void
}) {
	const { t } = useLocale()
	const dialog = useRef<HTMLDialogElement>(null)
	useEffect(() => {
		const element = dialog.current
		element?.showModal()
		return () => { element?.close() }
	}, [])
	return <dialog ref={dialog} className="knowledge-dialog workspace-panel" onCancel={event => {
		event.preventDefault()
		if (!busy) close()
	}} aria-labelledby="review-proposal-title">
		<h2 id="review-proposal-title">{t('actions.reviewTitle')}</h2>
		<ul className="workspace-list">{proposal.operations.map((op, index) => <li className="workspace-row" key={index}>
			<div><strong>{op.title}</strong>
				{op.tool === 'create_action_item'
					? <small>{[t('actions.createAction'), op.owner_name, op.due_date].filter(Boolean).join(' · ')}</small>
					: <small>{t(stateKey[op.before])} → {t(stateKey[op.status])}</small>}
				{op.tool === 'create_action_item' && (op.job_id || op.meeting_id) &&
					<Link target="_blank" rel="noopener noreferrer" to={op.job_id ? `/jobs/${op.job_id}#job-transcript` : `/summary/${op.meeting_id}#meeting-transcript`}>
						{t('actions.openSource')}
					</Link>}
			</div>
		</li>)}</ul>
		{error && <p className="workspace-error" role="alert">{error}</p>}
		<div className="workspace-actions">
			<button type="button" disabled={busy} onClick={close}>{t('actions.reviewLater')}</button>
			<button type="button" disabled={busy} onClick={() => resolve('dismiss')}>{t('actions.discard')}</button>
			<button type="button" className="workspace-primary" disabled={busy} onClick={() => resolve('confirm')}>{t('actions.confirmChanges')}</button>
		</div>
	</dialog>
}

export default function ActionBoard({ source }: { source: SourceSelection }) {
	const { t } = useLocale()
	const { canEdit } = useWorkspace()
	const [items, setItems] = useState<ActionItem[]>([])
	const [proposals, setProposals] = useState<ActionProposal[]>([])
	const [review, setReview] = useState<ActionProposal | null>(null)
	const [filter, setFilter] = useState<ActionStatus | ''>('')
	const [page, setPage] = useState(0)
	const [busy, setBusy] = useState(false)
	const [error, setError] = useState('')
	const [notice, setNotice] = useState('')
	const [loading, setLoading] = useState(true)

	const load = useCallback(async (active: () => boolean = () => true) => {
		const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(page * PAGE_SIZE) })
		if (filter) params.set('status', filter)
		const [entries, history] = await Promise.all([
			workspaceApi<{ items: ActionItem[] }>(`/action-items?${params}`),
			canEdit ? workspaceApi<{ items: ActionProposal[] }>('/action-proposals') : null,
		])
		if (!active()) return
		setItems(entries.items)
		setProposals(history?.items ?? [])
		setLoading(false)
	}, [canEdit, page, filter])

	useEffect(() => {
		let active = true
		setLoading(true)
		void load(() => active).catch(failure => {
			if (active) { setError(failure.message); setLoading(false) }
		})
		return () => { active = false }
	}, [load])

	async function run(fn: () => Promise<void>) {
		setBusy(true)
		setError('')
		setNotice('')
		try { await fn() }
		catch (failure) { setError(failure instanceof Error ? failure.message : t('actions.requestFailed')) }
		finally { setBusy(false) }
	}

	async function stage(path: string, payload: object) {
		setReview(await workspaceApi<ActionProposal>(`/action-proposals/${path}`, 'POST', payload))
	}

	function create(event: FormEvent<HTMLFormElement>) {
		event.preventDefault()
		const form = event.currentTarget
		const values = new FormData(form)
		void run(async () => {
			await stage('create', {
				title: String(values.get('title')).trim(), owner_name: String(values.get('owner')).trim() || null,
				due_date: String(values.get('due_date')) || null, ...source,
			})
			form.reset()
			await load()
		})
	}

	function resolve(action: 'confirm' | 'dismiss' | 'undo', proposal: ActionProposal) {
		void run(async () => {
			await workspaceApi(`/action-proposals/${proposal.id}/${action}`, 'POST')
			setReview(null)
			setNotice(action === 'confirm' ? t('actions.confirmedNotice') : action === 'undo' ? t('actions.undoneNotice') : t('actions.dismissedNotice'))
			await load()
		})
	}

	const pending = proposals.filter(proposal => proposal.state === 'PENDING')
	const history = proposals.filter(proposal => proposal.state === 'APPLIED')

	return <section className="knowledge-actions">
		{canEdit && <div className="workspace-columns">
			<section className="workspace-panel">
				<h2>{t('actions.extractTitle')}</h2>
				<form className="workspace-form" onSubmit={event => {
					event.preventDefault()
					const focus = String(new FormData(event.currentTarget).get('focus')).trim()
					void run(async () => {
						const { proposal } = await workspaceApi<{ proposal: ActionProposal | null }>('/action-proposals/extract', 'POST', { focus, ...source })
						if (proposal) { setReview(proposal); await load() }
						else setNotice(t('actions.noneFound'))
					})
				}}>
					<label>{t('actions.focusLabel')} <input name="focus" maxLength={240} placeholder={t('actions.focusPlaceholder')} /></label>
					{(source.job_id || source.meeting_id) && <p>{t('actions.selectedSourceHint')} <Link to="/knowledge?view=actions">{t('actions.searchAllSources')}</Link></p>}
					<button type="submit" className="workspace-primary" disabled={busy}>{t('actions.findBtn')}</button>
				</form>
				{pending.length > 0 && <ul className="workspace-list">{pending.map(proposal => <li key={proposal.id} className="workspace-row">
					<span>{t('actions.pendingItem', { count: proposal.operations.length, title: proposal.operations[0]?.title ?? '' })}</span>
					<button type="button" disabled={busy} onClick={() => { setError(''); setReview(proposal) }}>{t('actions.reviewBtn')}</button>
				</li>)}</ul>}
			</section>
			<section className="workspace-panel">
				<h2>{t('actions.draftTitle')}</h2>
				<form className="workspace-form" onSubmit={create}>
					<label>{t('actions.actionField')}<input name="title" required maxLength={240} /></label>
					<div className="workspace-actions">
						<label>{t('actions.ownerField')}<input name="owner" maxLength={100} /></label>
						<label>{t('actions.dueDateField')}<input name="due_date" type="date" /></label>
					</div>
					<button disabled={busy}>{t('actions.reviewDraft')}</button>
				</form>
			</section>
		</div>}

		{error && !review && <p role="alert" className="workspace-error">{error}</p>}
		{notice && <p role="status">{notice}</p>}
		<section className="workspace-panel">
			<div className="workspace-heading">
				<h2>{t('actions.listTitle')}</h2>
				<label>{t('actions.filterStatus')}<select value={filter} onChange={event => { setFilter(event.target.value as ActionStatus | ''); setPage(0) }}>
					<option value="">{t('actions.allStatuses')}</option>
					{states.map(state => <option key={state} value={state}>{t(stateKey[state])}</option>)}
				</select></label>
			</div>
			{loading && <p role="status">{t('actions.loading')}</p>}
			{!loading && !items.length && <p>{t('actions.empty')}</p>}
			<ul className="workspace-list">{items.map(item => <li key={item.id} className="workspace-row">
				<div><strong>{item.title}</strong>
					<small>{[item.owner_name, item.due_date, t(stateKey[item.status])].filter(Boolean).join(' · ')}</small>
					{item.job_id && <Link to={`/jobs/${item.job_id}`}>{t('actions.openSource')}</Link>}
					{item.meeting_id && <Link to={`/summary/${item.meeting_id}`}>{t('actions.openSource')}</Link>}
				</div>
				{canEdit && <select aria-label={t('actions.changeStatusAria', { title: item.title })} value={item.status} disabled={busy} onChange={event => {
					const status = event.target.value as ActionStatus
					void run(async () => { await stage('status', { item_id: item.id, version: item.version, status }); await load() })
				}}>
					{states.map(state => <option key={state} value={state}>{t(stateKey[state])}</option>)}
				</select>}
			</li>)}</ul>
			{(page > 0 || items.length === PAGE_SIZE) && <div className="workspace-actions">
				<button type="button" disabled={page === 0 || loading} onClick={() => setPage(page - 1)}>{t('actions.prevPage')}</button>
				<button type="button" disabled={items.length < PAGE_SIZE || loading} onClick={() => setPage(page + 1)}>{t('actions.nextPage')}</button>
			</div>}
		</section>

		{canEdit && history.length > 0 && <section className="workspace-panel">
			<h2>{t('actions.confirmedTitle')}</h2>
			<ul className="workspace-list">{history.map(proposal => <li key={proposal.id} className="workspace-row">
				<div><strong>{proposal.operations[0]?.title}</strong><small>{t(proposal.operations.length === 1 ? 'actions.changeSingular' : 'actions.changePlural', { count: proposal.operations.length })}</small></div>
				<button type="button" disabled={busy} onClick={() => {
					if (window.confirm(t('actions.undoConfirm'))) resolve('undo', proposal)
				}}>{t('common.undo')}</button>
			</li>)}</ul>
		</section>}
		{review && <ProposalReview proposal={review} busy={busy} error={error} close={() => setReview(null)} resolve={action => resolve(action, review)} />}
	</section>
}
