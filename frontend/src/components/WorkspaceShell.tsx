import { useState, type MouseEvent } from 'react'
import { Link, Navigate, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { useLocale } from '../contexts/LocaleContext'
import { useWorkspace } from '../contexts/WorkspaceContext'
import { workspaceApi } from '../api/workspaces'
import LocaleToggle from './LocaleToggle'

export default function WorkspaceShell() {
	const { t } = useLocale()
	const { account, team, loading, error, mediaBusy, loadAccount, selectTeam, updateSession } = useWorkspace()
	const location = useLocation()
	const navigate = useNavigate()
	const [logoutError, setLogoutError] = useState('')
	if (loading) return <main className="workspace-frame"><p role="status">{t('nav.opening')}</p></main>
	if (error && !account) return <main className="workspace-frame"><p role="alert">{error}</p><button onClick={() => void loadAccount()}>{t('common.retry')}</button></main>
	if (!account || !team) {
		const { pathname, search, hash } = location
		return <Navigate to="/login" replace state={{ from: { pathname, search, hash } }} />
	}

	function blockNavigation(event: MouseEvent<HTMLAnchorElement>) {
		if (mediaBusy) event.preventDefault()
	}

	async function logout() {
		try {
			await workspaceApi('/auth/logout', 'POST')
			updateSession(null)
			navigate('/login', { replace: true })
		} catch (failure) {
			setLogoutError(failure instanceof Error ? failure.message : t('nav.signOutFailed'))
		}
	}

	return <>
		<header className="workspace-bar">
			<div className="workspace-bar-inner">
				<Link className="workspace-brand" to="/record" onClick={blockNavigation} aria-disabled={mediaBusy}>{t('common.appName')}</Link>
				<nav aria-label={t('nav.workspaceAria')}>
					<Link to="/record" onClick={blockNavigation} aria-disabled={mediaBusy}>{t('nav.media')}</Link>
					<Link to="/glossaries" onClick={blockNavigation} aria-disabled={mediaBusy}>{t('nav.glossaries')}</Link>
					<Link to="/knowledge" onClick={blockNavigation} aria-disabled={mediaBusy}>{t('nav.knowledge')}</Link>
					<Link to="/dashboard" onClick={blockNavigation} aria-disabled={mediaBusy}>{t('nav.dashboard')}</Link>
					<Link to="/workspace" onClick={blockNavigation} aria-disabled={mediaBusy}>{t('nav.team')}</Link>
				</nav>
				<label className="workspace-picker">
					<span className="workspace-accessible">{t('nav.activeWorkspace')}</span>
					<select disabled={mediaBusy} value={team.id} onChange={event => {
						const next = account.teams.find(item => item.id === event.target.value)
						if (next) {
							selectTeam(next)
							navigate('/record')
						}
					}}>
						{account.teams.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
					</select>
				</label>
				<LocaleToggle variant="workspace" />
				<button type="button" className="workspace-plain" disabled={mediaBusy} onClick={() => void logout()}>{t('nav.signOut')}</button>
			</div>
			{logoutError && <p role="alert" className="workspace-error">{logoutError}</p>}
		</header>
		<Outlet key={`${account.id}:${team.id}`} />
	</>
}
