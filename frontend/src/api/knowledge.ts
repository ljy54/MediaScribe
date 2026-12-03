import { apiFetch, apiUrl } from '../utils/api'

export interface Citation {
	id: number
	job_id: string | null
	meeting_id: string | null
	title: string
	section: 'transcript' | 'summary'
	start_ms: number | null
	end_ms: number | null
	segment_id: number | null
	excerpt: string
}

export interface Claim { text: string; citation: Citation }
export interface IndexStatus {
	eligible_sources: number
	indexed_sources: number
	pending_sources: number
	chunks: number
	embedding: string
}

export type ActionStatus = 'TODO' | 'DOING' | 'DONE'
export interface ActionItem {
	id: string
	title: string
	owner_name: string | null
	due_date: string | null
	status: ActionStatus
	version: number
	job_id: string | null
	meeting_id: string | null
}
export interface SourceSelection { job_id?: string; meeting_id?: string }
export type ActionOperation = {
	tool: 'create_action_item'
	title: string
	owner_name: string | null
	due_date: string | null
	chunk_id?: number
	job_id?: string
	meeting_id?: string
} | {
	tool: 'update_action_status'
	title: string
	item_id: string
	before: ActionStatus
	status: ActionStatus
}
export interface ActionProposal {
	id: string
	state: 'PENDING' | 'APPLIED' | 'UNDONE' | 'DISMISSED'
	operations: ActionOperation[]
	expires_at: number
}

type KnowledgeEvent =
	| { kind: 'sources'; data: { items: Citation[] } }
	| { kind: 'claim'; data: Claim }
	| { kind: 'refusal' | 'error'; data: { message: string } }
	| { kind: 'done'; data: { mode: 'model' | 'extractive' | 'none'; answered: boolean } }

export function citationPath(citation: Citation): string {
	if (citation.job_id) {
		const base = `/jobs/${citation.job_id}`
		if (citation.section === 'summary') return base + '#job-summary'
		const query = new URLSearchParams()
		if (citation.start_ms !== null) query.set('at_ms', String(citation.start_ms))
		if (citation.segment_id !== null) query.set('segment', String(citation.segment_id))
		return `${base}?${query}#job-transcript`
	}
	return `/summary/${citation.meeting_id}#meeting-${citation.section}`
}

export async function askKnowledge(question: string, signal: AbortSignal, receive: (event: KnowledgeEvent) => void) {
	const response = await apiFetch(apiUrl('/api/v1/kb/query'), {
		method: 'POST', signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ question }),
	})
	if (!response.ok) throw new Error(`Workspace query failed (${response.status}).`)
	if (!response.body) throw new Error('This browser could not open the answer stream.')
	const reader = response.body.getReader()
	const decoder = new TextDecoder()
	let buffer = ''
	let completed = false
	try {
		while (true) {
			const { done, value } = await reader.read()
			buffer += decoder.decode(value, { stream: !done })
			for (let boundary = buffer.indexOf('\n\n'); boundary !== -1; boundary = buffer.indexOf('\n\n')) {
				const record = buffer.slice(0, boundary)
				buffer = buffer.slice(boundary + 2)
				const [event, payload] = record.split('\n', 2)
				if (!event?.startsWith('event: ') || !payload?.startsWith('data: ')) continue
				const item = { kind: event.slice(7), data: JSON.parse(payload.slice(6)) } as KnowledgeEvent
				if (item.kind === 'error') throw new Error(item.data.message)
				if (item.kind === 'done') completed = true
				receive(item)
			}
			if (done) break
		}
		if (!completed) throw new Error('The answer stream ended before it completed.')
	} finally {
		await reader.cancel().catch(() => {})
		reader.releaseLock()
	}
}
