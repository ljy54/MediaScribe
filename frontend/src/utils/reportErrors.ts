import { apiUrl } from './api'

const allowed = new Set(['Error', 'TypeError', 'ReferenceError', 'SyntaxError', 'RangeError'])
let sentAt = 0

function report(kind: 'exception' | 'unhandled_rejection', error: unknown) {
	if (!(error instanceof Error) || error.name === 'AbortError' || Date.now() - sentAt < 60_000) return
	sentAt = Date.now()
	void fetch(apiUrl('/api/v1/client-errors'), {
		method: 'POST', credentials: 'include', keepalive: true,
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ kind, name: allowed.has(error.name) ? error.name : 'Other' }),
	}).catch(() => {})
}

export function startErrorReporting() {
	if (!import.meta.env.PROD) return
	window.addEventListener('error', event => report('exception', event.error))
	window.addEventListener('unhandledrejection', event => report('unhandled_rejection', event.reason))
}
