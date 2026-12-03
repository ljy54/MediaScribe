import { apiFetch, apiUrl } from '../utils/api'

export type Role = 'OWNER' | 'ADMIN' | 'EDITOR' | 'VIEWER'
export interface Team { id: string; name: string; role: Role }
export interface Account { id: string; email: string; display_name: string; teams: Team[] }
export interface TeamMember { id: string; display_name: string; email?: string; role: Role }
export interface Invite { id: string; email: string; role: Role; expires_at: number; used_at: number | null; revoked_at: number | null }
export interface Audit { id: number; actor_name: string; action: string; target: string | null; created_at: number }
export interface Share { id: string; expires_at: number; revoked_at: number | null; created_at: number }
export interface SharedContent {
	title: string
	summary: string | null
	transcript: string | null
	segments: Array<{ start_ms: number; end_ms: number; text: string }>
	next_offset: number | null
	expires_at: number
}

export async function workspaceApi<T>(
	path: string, method = 'GET', payload?: unknown, scope?: { teamId: string; accountId: string },
): Promise<T> {
	const headers = new Headers()
	if (scope) headers.set('X-Expected-Account-ID', scope.accountId)
	if (payload !== undefined) headers.set('Content-Type', 'application/json')
	const response = await apiFetch(apiUrl(`/api/v1${path}`, scope?.teamId), {
		method,
		headers,
		body: payload === undefined ? undefined : JSON.stringify(payload),
	})
	if (response.status === 204) return undefined as T
	const data = await response.json().catch(() => ({}))
	if (!response.ok) {
		const detail = typeof data.detail === 'string' ? data.detail : data.detail?.[0]?.msg
		throw new Error(detail || `Request failed (${response.status}).`)
	}
	return data as T
}

export function formValues(form: HTMLFormElement): Record<string, FormDataEntryValue> {
	const values: Record<string, FormDataEntryValue> = Object.create(null)
	new FormData(form).forEach((value, key) => { values[key] = value })
	return values
}
