import { useState } from 'react'
import { workspaceApi, type Share } from '../api/workspaces'
import { useLocale } from '../contexts/LocaleContext'
import { useActiveWorkspace } from '../contexts/WorkspaceContext'

export default function WorkspaceShares({ id, kind, teamId, workspaceName, prepare }: {
	id: string
	kind: 'job' | 'meeting'
	teamId: string
	workspaceName?: string
	prepare?: () => Promise<void>
}) {
	const { locale, t } = useLocale()
	const { account } = useActiveWorkspace()
	const scope = { teamId, accountId: account.id }
	const [items, setItems] = useState<Share[]>([])
	const [busy, setBusy] = useState(false)
	const [error, setError] = useState('')
	const [link, setLink] = useState('')
	const [hours, setHours] = useState(24)
	const key = kind === 'job' ? 'job_id' : 'meeting_id'

	async function load() {
		setItems((await workspaceApi<{ items: Share[] }>(`/shares?${key}=${id}`, 'GET', undefined, scope)).items)
	}

	async function run(fn: () => Promise<void>) {
		setError('')
		setBusy(true)
		try { await fn() }
		catch (failure) { setError(failure instanceof Error ? failure.message : t('workspaceShares.updateError')) }
		finally { setBusy(false) }
	}

	return <details className="workspace-panel workspace-share" onToggle={event => {
		if (event.currentTarget.open) void run(load)
	}}>
		<summary>{t('workspaceShares.title')}</summary>
		<form className="workspace-actions" onSubmit={event => {
			event.preventDefault()
			void run(async () => {
				if (prepare) await prepare()
				const share = await workspaceApi<Share & { token: string }>('/shares', 'POST', { [key]: id, expires_in_hours: hours }, scope)
				setLink(`${location.origin}/share#${share.token}`)
				await load()
			})
		}}>
			{prepare && <p>{t('workspaceShares.prepareNote', { workspace: workspaceName ?? t('workspaceShares.defaultWorkspace') })}</p>}
			<label>{t('workspaceShares.lifetime')}<select value={hours} onChange={event => setHours(Number(event.target.value))}>
				<option value={1}>{t('workspaceShares.hour1')}</option><option value={24}>{t('workspaceShares.day1')}</option>
				<option value={168}>{t('workspaceShares.day7')}</option><option value={720}>{t('workspaceShares.day30')}</option>
			</select></label>
			<button className="workspace-primary" disabled={busy}>{t('workspaceShares.createLink')}</button>
		</form>
		{link && <label>{t('workspaceShares.shareLink')}<input value={link} readOnly onFocus={event => event.target.select()} /></label>}
		{error && <p role="alert" className="workspace-error">{error}</p>}
		<ul className="workspace-list">{items.map(item => <li className="workspace-row" key={item.id}>
			<span>{item.revoked_at ? t('workspaceShares.revoked') : item.expires_at <= Date.now() ? t('workspaceShares.expired') : t('workspaceShares.expires', { date: new Date(item.expires_at).toLocaleString(locale) })}</span>
			{!item.revoked_at && item.expires_at > Date.now() &&
				<button disabled={busy} onClick={() => void run(async () => {
					await workspaceApi(`/shares/${item.id}`, 'DELETE', undefined, scope)
					setLink('')
					await load()
				})}>{t('workspaceShares.revoke')}</button>}
		</li>)}</ul>
	</details>
}
