import { useEffect, useState } from 'react'
import { apiFetch, apiUrl } from '../utils/api'

export type JobProgress = {
	id: string
	status: 'QUEUED' | 'INGESTING' | 'TRANSCRIBING' | 'DIARIZING' | 'SEGMENTING' | 'REVIEWING' | 'TRANSLATING' | 'SUMMARIZING' | 'RENDERING' | 'DONE' | 'FAILED' | 'CANCELED'
	progress: number
	revision: number
	error_code?: string | null
	error_message: string | null
	export_ids?: string[]
}

export const jobTerminal = (job: JobProgress) => ['DONE', 'FAILED', 'CANCELED'].includes(job.status)

export function useJobProgress(jobId: string | null) {
	const [generation, setGeneration] = useState(0)
	const [snapshot, setSnapshot] = useState<JobProgress | null>(null)

	function accept(next: JobProgress) {
		setSnapshot(previous => previous?.id === next.id && previous.revision >= next.revision ? previous : next)
	}

	useEffect(() => {
		if (!jobId) return
		const endpoint = apiUrl(`/api/v1/jobs/${jobId}`)
		const controller = new AbortController()
		let interval: ReturnType<typeof setInterval> | undefined
		let source: EventSource | undefined

		function stopPolling() {
			if (interval !== undefined) clearInterval(interval)
			interval = undefined
		}

		function update(next: JobProgress) {
			if (controller.signal.aborted) return
			accept(next)
		}

		async function poll() {
			try {
				const response = await apiFetch(endpoint, { signal: controller.signal })
				if (!response.ok) return
				const data = await response.json() as JobProgress
				update(data)
				if (jobTerminal(data)) stopPolling()
			} catch {
				// Leave the fallback timer available for the next retry.
			}
		}

		function fallback() {
			if (controller.signal.aborted || interval !== undefined) return
			interval = setInterval(() => void poll(), 1500)
			void poll()
		}

		fallback()
		if (typeof EventSource !== 'undefined') {
			source = new EventSource(apiUrl(`/api/v1/jobs/${jobId}/events`), { withCredentials: true })
			source.onopen = stopPolling
			source.addEventListener('job', event => {
				try {
					update(JSON.parse(event.data) as JobProgress)
				} catch {
					source?.close()
					fallback()
				}
			})
			source.onerror = () => {
				source?.close()
				fallback()
			}
		}
		return () => {
			controller.abort()
			stopPolling()
			source?.close()
		}
	}, [jobId, generation])

	async function action(name: 'cancel' | 'retry') {
		if (!jobId) return
		const response = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/${name}`), { method: 'POST' })
		const data = await response.json()
		if (!response.ok) throw new Error(data.detail || 'The job could not be updated.')
		accept(data as JobProgress)
		if (name === 'retry') setGeneration(value => value + 1)
	}

	return { job: snapshot?.id === jobId ? snapshot : null, action }
}
