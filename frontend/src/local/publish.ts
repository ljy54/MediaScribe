import { getLocale, translate, type AppLocale } from '../contexts/LocaleContext'
import { apiFetch, apiUrl } from '../utils/api'
import { getLocalMeeting, patchLocalMeeting, type LocalMeeting } from './store'
import { getHistory, saveMeeting, storageOf } from '../utils/history'

/**
 * Keep the history index in step with the record.
 *
 * The list is rendered from the index and never opens IndexedDB, so a share
 * it does not know about is a share it labels "On this device".
 */
function noteShare(accountId: string, meetingId: string, published: boolean, sharedUntil: string | null): void {
	const meta = getHistory(accountId).find((m) => m.id === meetingId)
	if (!meta || storageOf(meta) !== 'local') return
	saveMeeting(accountId, { ...meta, published, shared_until: sharedUntil })
}

const TOKEN_PREFIX = 'meetscribe_owner_'

export interface PublishStatus {
	id: string
	published: boolean
	expires_at: string | null
	origin: string
}

/**
 * The secret that makes this browser the meeting's owner.
 *
 * There are no accounts, so ownership is "holds the token". Minted once per
 * meeting and never sent — only its hash goes to the server. Losing the
 * browser means losing the ability to unpublish early; the expiry still runs
 * on its own, which is the main reason not to default to "never".
 */
export function ownerToken(meetingId: string): string {
	const key = TOKEN_PREFIX + meetingId
	try {
		const existing = localStorage.getItem(key)
		if (existing) return existing
		const minted = crypto.randomUUID() + crypto.randomUUID()
		localStorage.setItem(key, minted)
		return minted
	} catch {
		// Private mode: a token that does not survive a reload is still a token
		// for this session, and reading never needs one.
		return crypto.randomUUID() + crypto.randomUUID()
	}
}

export const hasOwnerToken = (meetingId: string): boolean => {
	try {
		return localStorage.getItem(TOKEN_PREFIX + meetingId) !== null
	} catch {
		return false
	}
}

export const forgetOwnerToken = (meetingId: string): void => {
	try {
		localStorage.removeItem(TOKEN_PREFIX + meetingId)
	} catch {
		/* nothing to forget */
	}
}

/** Headers that prove this browser owns the meeting. */
export const ownerHeaders = (meetingId: string): Record<string, string> => ({ 'X-Owner-Token': ownerToken(meetingId) })

export const SHARE_DURATIONS: { label: string; seconds: number | null }[] = [
	{ label: '1 hour', seconds: 3600 },
	{ label: '1 day', seconds: 86_400 },
	{ label: '1 week', seconds: 604_800 },
	{ label: '1 month', seconds: 2_592_000 },
	// "Move to the cloud permanently", which is what every meeting recorded in
	// cloud mode already is — one chip rather than a second concept.
	{ label: 'Never', seconds: null },
]

export const DEFAULT_DURATION_SECONDS = 604_800

async function sendWorkspaceCopy(
	accountId: string, teamId: string, meeting: LocalMeeting, expiresInSeconds: number | null,
	existingOnly: boolean,
): Promise<PublishStatus> {
	const suffix = existingOnly ? '?existing_only=true' : ''
	const res = await apiFetch(apiUrl(`/api/meetings/${meeting.id}/publish${suffix}`, teamId), {
		method: 'POST',
		headers: { 'Content-Type': 'application/json', 'X-Expected-Account-ID': accountId },
		body: JSON.stringify({
			owner_token: ownerToken(meeting.id),
			expires_in_seconds: expiresInSeconds,
			title: meeting.title,
			started_at: meeting.started_at,
			transcript: meeting.transcript,
			summary_markdown: meeting.summary_markdown,
			context: meeting.context,
			summary_length: meeting.summary_length,
			summary_language_mode: meeting.summary_language_mode,
			summary_custom_language: meeting.summary_custom_language,
			timezone: meeting.timezone,
			duration_seconds: meeting.duration_seconds,
			word_count: meeting.word_count,
			speaker_count: meeting.speaker_count,
		}),
	})
	if (!res.ok) {
		const body = await res.json().catch(() => ({}))
		throw new Error(typeof body.detail === 'string' ? body.detail : `Could not share this meeting (HTTP ${res.status}).`)
	}
	return res.json()
}

export async function publishMeeting(accountId: string, teamId: string, meetingId: string, expiresInSeconds: number | null): Promise<PublishStatus> {
	const meeting = await getLocalMeeting(accountId, meetingId)
	if (!meeting) throw new Error('This meeting is not stored for the signed-in account.')
	if (meeting.published_team_id && meeting.published_team_id !== teamId) {
		throw new Error('This meeting belongs to a different sharing workspace. Reload and try again.')
	}
	const status = await sendWorkspaceCopy(accountId, teamId, meeting, expiresInSeconds, false)
	await patchLocalMeeting(accountId, meeting.id, {
		published: true,
		shared_until: status.expires_at,
		published_team_id: teamId,
	})
	noteShare(accountId, meeting.id, true, status.expires_at)
	return status
}

/** Take the shared copy down now. */
export async function unpublishMeeting(accountId: string, meetingId: string): Promise<LocalMeeting | null> {
	const meeting = await getLocalMeeting(accountId, meetingId)
	if (!meeting) return null
	if (!meeting.published && !meeting.shared_until) return meeting
	const teamId = meeting.published_team_id
	if (!teamId) throw new Error('The workspace for this shared copy is unknown.')
	const res = await apiFetch(apiUrl(`/api/meetings/${meetingId}/publish`, teamId), {
		method: 'DELETE',
		headers: { 'X-Expected-Account-ID': accountId },
	})
	if (!res.ok && res.status !== 410) {
		const body = await res.json().catch(() => ({}))
		throw new Error(typeof body.detail === 'string' ? body.detail : `Could not stop sharing (HTTP ${res.status}).`)
	}
	const updated = await patchLocalMeeting(accountId, meetingId, { published: false, shared_until: null })
	noteShare(accountId, meetingId, false, null)
	return updated
}

/** Sync edits to the existing copy. A sync cannot recreate a removed copy. */
export async function syncSharedCopy(accountId: string, meeting: LocalMeeting): Promise<void> {
	const teamId = meeting.published_team_id
	if (!teamId || (!meeting.published && !meeting.shared_until)) return
	if (meeting.shared_until && msUntil(meeting.shared_until) <= 0) return
	try {
		await sendWorkspaceCopy(accountId, teamId, meeting, null, true)
	} catch (err) {
		console.warn('Could not update the shared copy; the link still shows the previous version.', err)
	}
}

export const shareUrl = (meetingId: string): string => `${window.location.origin}/summary/${meetingId}`

/**
 * A date, not a duration. "In 6 days" is ambiguous the moment you read it a
 * day later; "17 Sep, 14:32" is not.
 */
export function formatExpiry(iso: string, locale: AppLocale = getLocale()): string {
	const when = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : `${iso}Z`)
	return when.toLocaleString(locale, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

export function msUntil(iso: string): number {
	const when = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : `${iso}Z`)
	return when.getTime() - Date.now()
}

/** "6d left", "4 minutes" — short enough for a badge. */
export function shortRemaining(iso: string, locale: AppLocale = getLocale()): string {
	const ms = msUntil(iso)
	if (ms <= 0) return translate('shareRemaining.expired', undefined, locale)
	const minutes = Math.round(ms / 60_000)
	if (minutes < 60) return translate('shareRemaining.minutes', { n: minutes }, locale)
	const hours = Math.round(minutes / 60)
	if (hours < 48) return translate('shareRemaining.hours', { n: hours }, locale)
	return translate('shareRemaining.days', { n: Math.round(hours / 24) }, locale)
}
