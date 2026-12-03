import { useCallback, useEffect, useState } from 'react'
import { useLocale } from '../contexts/LocaleContext'
import { apiFetch, apiUrl } from '../utils/api'

type Word = { start_ms: number, end_ms: number, text: string }
type Segment = Word & { id: number, speaker_label: string | null, words: Word[] }

function timestamp(milliseconds: number) {
	const seconds = Math.floor(milliseconds / 1000)
	return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}.${String(milliseconds % 1000).padStart(3, '0')}`
}

export default function TimedTranscript({ jobId }: { jobId: string }) {
	const { t } = useLocale()
	const [rows, setRows] = useState<Segment[]>([])
	const [total, setTotal] = useState(0)
	const [loading, setLoading] = useState(false)
	const [error, setError] = useState(false)

	const load = useCallback(async (offset: number, signal?: AbortSignal) => {
		setLoading(true)
		try {
			const res = await apiFetch(apiUrl(`/api/v1/jobs/${jobId}/segments?offset=${offset}&limit=40`), { signal })
			if (!res.ok) throw new Error('Transcript request failed')
			const data = await res.json()
			setRows(previous => offset === 0 ? data.items : [...previous, ...data.items])
			setTotal(data.total)
			setError(false)
		} catch {
			if (!signal?.aborted) setError(true)
		} finally {
			if (!signal?.aborted) setLoading(false)
		}
	}, [jobId])

	useEffect(() => {
		const controller = new AbortController()
		void load(0, controller.signal)
		return () => controller.abort()
	}, [load])

	return (
		<details style={{ marginTop: 12 }}>
			<summary>{t('timedTranscript.summary')}</summary>
			{error && <p role="alert">{t('timedTranscript.loadError')}</p>}
			{loading && <p role="status">{t('timedTranscript.loading')}</p>}
			{rows.map(segment => (
				<div key={segment.id} style={{ marginTop: 10 }}>
					<small>{timestamp(segment.start_ms)} – {timestamp(segment.end_ms)} {segment.speaker_label}</small>
					<div>{segment.text}</div>
					{segment.words.length > 0 && (
						<details>
							<summary>{t('timedTranscript.wordTimestamps')}</summary>
							<ul>
								{segment.words.map((word, index) => (
									<li key={index}>{timestamp(word.start_ms)} – {timestamp(word.end_ms)} {word.text}</li>
								))}
							</ul>
						</details>
					)}
				</div>
			))}
			{(error || rows.length < total) && (
				<button type="button" disabled={loading} onClick={() => void load(rows.length)}>{t('timedTranscript.loadMore')}</button>
			)}
		</details>
	)
}
