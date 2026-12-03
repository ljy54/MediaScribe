const BASE = import.meta.env.VITE_API_BASE_URL ?? ''
const AUTH = '/api/v1/auth/'
let activeTeam: string | null = null
let activeAccount: string | null = null
let refreshing: Promise<boolean> | null = null

export const setApiWorkspace = (id: string | null) => { activeTeam = id }
export const setApiAccount = (id: string | null) => { activeAccount = id }
export const getApiAccount = () => activeAccount

export function apiUrl(path: string, teamId = activeTeam): string {
	if (!teamId || path.startsWith(AUTH) || path.startsWith('/api/v1/teams') || path.startsWith('/api/v1/shares/resolve')) {
		return BASE + path
	}
	return `${BASE}${path}${path.includes('?') ? '&' : '?'}team_id=${encodeURIComponent(teamId)}`
}

async function refreshSession(): Promise<boolean> {
	if (!refreshing) {
		const renew = async () => {
			const existing = await fetch(BASE + AUTH + 'me', { credentials: 'include' })
			if (existing.ok) return true
			if (existing.status !== 401) return false
			const renewed = await fetch(BASE + AUTH + 'refresh', { method: 'POST', credentials: 'include' })
			return renewed.ok
		}
		refreshing = (async () => navigator.locks ? await navigator.locks.request('mediascribe-auth-refresh', renew) : await renew())()
			.finally(() => { refreshing = null })
	}
	return refreshing
}

export async function apiFetch(url: string, init?: RequestInit): Promise<Response> {
	const accountAtStart = activeAccount
	const options: RequestInit = { ...init, credentials: 'include' }
	const response = await fetch(url, options)
	const pathname = new URL(url, window.location.origin).pathname
	if (response.status !== 401 || (pathname.startsWith(AUTH) && pathname !== AUTH + 'me')) return response
	if (accountAtStart !== activeAccount) return response
	if (await refreshSession()) {
		const retried = await fetch(url, options)
		if (retried.status !== 401) return retried
	}
	if (accountAtStart === activeAccount) window.dispatchEvent(new Event('mediascribe-session-expired'))
	return response
}
