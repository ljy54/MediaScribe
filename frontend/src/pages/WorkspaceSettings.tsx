import { useEffect, useState, type FormEvent } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { formValues, workspaceApi, type Audit, type Invite, type Role, type Team, type TeamMember } from '../api/workspaces'
import { useLocale, type AppLocale } from '../contexts/LocaleContext'
import { useWorkspace } from '../contexts/WorkspaceContext'
import ThemeToggle from '../components/ThemeToggle'
import type { TranslationKey } from '../locales/en'

const date = (value: number, locale: AppLocale) => new Date(value).toLocaleString(locale)
const roleKey = (role: Role): TranslationKey => `role.${role}`

export default function WorkspaceSettings() {
	const { locale, t } = useLocale()
	const { team, account, canManage, selectTeam, loadAccount } = useWorkspace()
	const { hash } = useLocation()
	const navigate = useNavigate()
	const [members, setMembers] = useState<TeamMember[]>([])
	const [invites, setInvites] = useState<Invite[]>([])
	const [audit, setAudit] = useState<Audit[]>([])
	const [busy, setBusy] = useState(false)
	const [error, setError] = useState('')
	const [newLink, setNewLink] = useState('')
	const base = `/teams/${team?.id}`
	const token = new URLSearchParams(hash.slice(1)).get('invite')
	const roles: Role[] = team?.role === 'OWNER' ? ['VIEWER', 'EDITOR', 'ADMIN'] : ['VIEWER', 'EDITOR']

	async function fetchTeam(signal?: { canceled: boolean }) {
		const [memberData, inviteData, auditData] = await Promise.all([
			workspaceApi<{ items: TeamMember[] }>(base + '/members'),
			canManage ? workspaceApi<{ items: Invite[] }>(base + '/invites') : null,
			canManage ? workspaceApi<{ items: Audit[] }>(base + '/audit') : null,
		])
		if (signal?.canceled) return
		setMembers(memberData.items)
		setInvites(inviteData?.items ?? [])
		setAudit(auditData?.items ?? [])
	}

	useEffect(() => {
		const pending = { canceled: false }
		void fetchTeam(pending).catch(failure => { if (!pending.canceled) setError(failure.message) })
		return () => { pending.canceled = true }
		// The shell remounts this page when the selected workspace changes.
	}, [base, canManage])

	async function run(action: () => Promise<void>) {
		setBusy(true)
		setError('')
		try { await action() }
		catch (failure) { setError(failure instanceof Error ? failure.message : t('workspace.updateFailed')) }
		finally { setBusy(false) }
	}

	function form(event: FormEvent<HTMLFormElement>, action: (values: Record<string, FormDataEntryValue>) => Promise<void>) {
		event.preventDefault()
		const target = event.currentTarget
		const values = formValues(target)
		void run(async () => { await action(values); target.reset() })
	}

	async function join(invite: string) {
		const joined = await workspaceApi<Team>('/teams/accept-invite', 'POST', { token: invite.trim() })
		selectTeam(joined)
		await loadAccount()
		navigate('/workspace', { replace: true })
	}

	return <main className="workspace-frame">
		<header className="workspace-heading">
			<div><h1>{team?.name}</h1><p>{account?.display_name} · {team ? t(roleKey(team.role)) : ''}</p></div>
			<ThemeToggle />
		</header>
		{error && <p className="workspace-error" role="alert">{error}</p>}
		{token && <section className="workspace-panel">
			<h2>{t('workspace.invitationTitle')}</h2>
			<p>{t('workspace.acceptUsing', { email: account?.email ?? '' })}</p>
			<button className="workspace-primary" disabled={busy} onClick={() => void run(() => join(token))}>{t('workspace.acceptBtn')}</button>
		</section>}
		<div className="workspace-columns">
			<section className="workspace-panel">
				<h2>{t('workspace.membersTitle')}</h2>
				<ul className="workspace-list">
					{members.map(member => {
						const manageable = canManage && member.role !== 'OWNER' && (member.role !== 'ADMIN' || team?.role === 'OWNER')
						return <li key={member.id} className="workspace-row">
							<div><strong>{member.display_name}</strong>{member.email && <small>{member.email}</small>}</div>
							{manageable ? <div className="workspace-actions">
								<select aria-label={t('workspace.roleForAria', { name: member.display_name })} value={member.role} disabled={busy} onChange={event => {
									const role = event.target.value
									void run(async () => { await workspaceApi(base + '/members/' + member.id, 'PATCH', { role }); await fetchTeam() })
								}}>{roles.map(role => <option key={role} value={role}>{t(roleKey(role))}</option>)}</select>
								<button type="button" disabled={busy} onClick={() => {
									if (window.confirm(t('workspace.removeConfirm', { name: member.display_name }))) {
										void run(async () => { await workspaceApi(base + '/members/' + member.id, 'DELETE'); await fetchTeam() })
									}
								}}>{t('common.remove')}</button>
							</div> : <span>{t(roleKey(member.role))}</span>}
						</li>
					})}
				</ul>
			</section>
			<section className="workspace-panel">
				<h2>{t('workspace.settingsTitle')}</h2>
				{canManage && <form className="workspace-form" onSubmit={event => form(event, async values => {
					await workspaceApi(base, 'PATCH', values); await loadAccount(); await fetchTeam()
				})}>
					<label>{t('workspace.nameLabel')}<input name="name" defaultValue={team?.name} required maxLength={100} /></label>
					<button disabled={busy}>{t('workspace.renameBtn')}</button>
				</form>}
				<form className="workspace-form" onSubmit={event => form(event, async values => {
					const created = await workspaceApi<Team>('/teams', 'POST', values)
					selectTeam(created); await loadAccount()
				})}>
					<label>{t('workspace.newLabel')}<input name="name" required maxLength={100} /></label>
					<button disabled={busy}>{t('workspace.createBtn')}</button>
				</form>
				{!token && <form className="workspace-form" onSubmit={event => form(event, async values => {
					const value = String(values.invite).trim()
					await join(value.includes('#invite=') ? value.split('#invite=').pop()! : value)
				})}>
					<label>{t('workspace.inviteCodeLabel')}<input name="invite" required /></label>
					<button disabled={busy}>{t('workspace.joinBtn')}</button>
				</form>}
			</section>
		</div>
		{canManage && <>
			<section className="workspace-panel">
				<h2>{t('workspace.invitationsTitle')}</h2>
				<form className="workspace-actions" onSubmit={event => form(event, async values => {
					const result = await workspaceApi<Invite & { token: string }>(base + '/invites', 'POST', values)
					setNewLink(`${location.origin}/workspace#invite=${result.token}`)
					await fetchTeam()
				})}>
					<label>{t('auth.email')}<input type="email" name="email" required /></label>
					<label htmlFor="invitation-role">{t('workspace.roleLabel')}<select id="invitation-role" name="role" defaultValue="EDITOR">{roles.map(role => <option key={role} value={role}>{t(roleKey(role))}</option>)}</select></label>
					<button className="workspace-primary" disabled={busy}>{t('workspace.createInviteBtn')}</button>
				</form>
				{newLink && <label>{t('workspace.inviteLinkLabel')}<input readOnly value={newLink} onFocus={event => event.target.select()} /></label>}
				<ul className="workspace-list">{invites.map(invite => <li key={invite.id} className="workspace-row">
					<div>{invite.email} · {t(roleKey(invite.role))}<small>{invite.used_at ? t('workspace.inviteAccepted') : invite.revoked_at ? t('workspace.inviteRevoked') : invite.expires_at <= Date.now() ? t('workspace.inviteExpired') : t('workspace.inviteExpires', { date: date(invite.expires_at, locale) })}</small></div>
					{!invite.used_at && !invite.revoked_at && invite.expires_at > Date.now() && roles.includes(invite.role) &&
						<button disabled={busy} onClick={() => void run(async () => {
							await workspaceApi(base + '/invites/' + invite.id, 'DELETE'); await fetchTeam()
						})}>{t('workspace.revokeBtn')}</button>}
				</li>)}</ul>
			</section>
			<section className="workspace-panel">
				<h2>{t('workspace.activityLogTitle')}</h2>
				{!audit.length && <p>{t('workspace.noActivity')}</p>}
				<ul className="workspace-list">{audit.map(entry => <li className="workspace-row" key={entry.id}>
					<div><strong>{entry.actor_name}</strong><small>{entry.action}{entry.target ? ` · ${entry.target}` : ''}</small></div>
					<time dateTime={new Date(entry.created_at).toISOString()}>{date(entry.created_at, locale)}</time>
				</li>)}</ul>
				{audit.length >= 50 && <button disabled={busy} onClick={() => void run(async () => {
					const next = await workspaceApi<{ items: Audit[] }>(base + '/audit?before_id=' + audit[audit.length - 1].id)
					setAudit(previous => [...previous, ...next.items])
				})}>{t('workspace.loadOlderActivity')}</button>}
			</section>
		</>}
	</main>
}
