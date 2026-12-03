import { useState, type FormEvent } from 'react'
import { Link, Navigate, useLocation, type Path } from 'react-router-dom'
import { formValues, workspaceApi, type Account } from '../api/workspaces'
import IcpNotice, { ICP_BEIAN } from '../components/IcpNotice'
import LocaleToggle from '../components/LocaleToggle'
import ThemeToggle from '../components/ThemeToggle'
import { useLocale } from '../contexts/LocaleContext'
import { useWorkspace } from '../contexts/WorkspaceContext'

export default function SignIn() {
	const { t } = useLocale()
	const { account, updateSession, loading } = useWorkspace()
	const location = useLocation()
	const [register, setRegister] = useState(false)
	const [busy, setBusy] = useState(false)
	const [error, setError] = useState('')
	const from = (location.state as { from?: Path } | null)?.from
	const inviteHash = from ? (from.pathname === '/workspace' ? from.hash : '') : location.hash
	const hasInvite = !!new URLSearchParams(inviteHash.slice(1)).get('invite')

	async function submit(event: FormEvent<HTMLFormElement>) {
		event.preventDefault()
		const payload = formValues(event.currentTarget)
		setBusy(true)
		setError('')
		try {
			updateSession(await workspaceApi<Account>(register ? '/auth/register' : '/auth/login', 'POST', payload))
		} catch (failure) {
			setError(failure instanceof Error ? failure.message : t('auth.signInFailed'))
		} finally {
			setBusy(false)
		}
	}

	const redirect = from ?? (hasInvite ? `/workspace${inviteHash}` : '/record')
	if (account) return <Navigate to={redirect} replace />
	return <main className="workspace-login workspace-frame">
		<div className="workspace-login-mark">
			<div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
				<ThemeToggle />
				<LocaleToggle />
			</div>
			<p className="workspace-brand">{t('common.appName')}</p>
			<h1>{t('auth.workspaceSubtitle')}</h1>
			<div className="workspace-wave" aria-hidden="true">
				{[18, 28, 48, 23, 63, 92, 59, 38, 68, 49, 27, 76, 100, 55, 31, 46, 19].map((height, n) =>
					<i key={n} style={{ height: `${height}%` }} />)}
			</div>
		</div>
		<form className="workspace-panel workspace-form" onSubmit={submit}>
			<h2>{register ? t('auth.createAccountTitle') : t('auth.signInTitle')}</h2>
			{hasInvite && <p>{t('auth.inviteNotice')}</p>}
			{register && <label>{t('auth.displayName')}<input required name="display_name" autoComplete="name" maxLength={100} /></label>}
			<label>{t('auth.email')}<input required type="email" name="email" autoComplete="username" /></label>
			<label>{t('auth.password')}<input required type="password" name="password" autoComplete={register ? 'new-password' : 'current-password'} minLength={register ? 8 : 1} maxLength={128} /></label>
			{error && <p className="workspace-error" role="alert">{error}</p>}
			<button className="workspace-primary" disabled={busy || loading}>{busy ? t('auth.pleaseWait') : register ? t('auth.createAccountBtn') : t('auth.signInBtn')}</button>
			<button className="workspace-plain" type="button" onClick={() => { setRegister(!register); setError('') }}>
				{register ? t('auth.useExistingAccount') : t('auth.switchToCreate')}
			</button>
			<Link to="/legal">{t('auth.privacyAndTerms')}</Link>
			<Link to="/legal">{t('auth.privacyAndTerms')}</Link>
			{ICP_BEIAN && (
				<p style={{ margin: 0, fontSize: '12px', textAlign: 'center', opacity: 0.7 }}>
					<IcpNotice />
				</p>
			)}
		</form>
	</main>
}
