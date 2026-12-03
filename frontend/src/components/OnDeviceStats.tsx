import React from 'react'
import { useLocale } from '../contexts/LocaleContext'
import { AppTheme } from '../styles/theme'
import { formatBytes } from '../utils/formatBytes'

/** What the browser measured for an on-device meeting (meeting.client_stats). */
export interface ClientStats {
	plan?: string | null
	backend?: 'webgpu' | 'wasm' | null
	threads?: number | null
	download?: { bytes: number; ms: number; cached: boolean } | null
	model_load_ms?: number | null
	transcription?: { chunks: number; audio_seconds: number; process_ms: number } | null
	diarization?: { audio_seconds: number; ms: number | null; speakers: number | null; model_bytes: number | null; model_load_ms: number | null } | null
	device?: { cores?: number | null; memory_gb?: number | null; mobile?: boolean | null } | null
}

const fmt = (ms: number) => (ms >= 60_000 ? `${Math.floor(ms / 60_000)}m ${Math.round((ms % 60_000) / 1000)}s` : `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)}s`)

const OnDeviceStats: React.FC<{ stats: ClientStats; theme: AppTheme }> = ({ stats, theme }) => {
	const { t } = useLocale()
	const parts: string[] = []
	if (stats.backend) parts.push(stats.backend === 'webgpu' ? t('onDeviceStats.gpu') : t('onDeviceStats.cpu', { threads: stats.threads ?? 1 }))
	if (stats.download) {
		parts.push(
			stats.download.cached
				? t('onDeviceStats.cached')
				: t('onDeviceStats.downloaded', { size: formatBytes(stats.download.bytes), time: fmt(stats.download.ms) }),
		)
	}
	if (typeof stats.model_load_ms === 'number') parts.push(t('onDeviceStats.loadedIn', { time: fmt(stats.model_load_ms) }))
	if (stats.transcription && stats.transcription.process_ms > 0) {
		const speed = stats.transcription.audio_seconds / (stats.transcription.process_ms / 1000)
		parts.push(t('onDeviceStats.transcribed', { speed: speed.toFixed(1) }))
	}
	if (stats.diarization && typeof stats.diarization.ms === 'number') {
		const speed = stats.diarization.audio_seconds / (stats.diarization.ms / 1000)
		parts.push(t('onDeviceStats.speakers', { time: fmt(stats.diarization.ms), speed: speed.toFixed(1) }))
	}
	if (parts.length === 0) return null
	return (
		<div style={{ fontSize: '12px', color: theme.secondaryText, marginTop: 6, lineHeight: 1.5 }} title={t('onDeviceStats.title')}>
			{t('onDeviceStats.prefix', { parts: parts.join(' · ') })}
		</div>
	)
}

export default OnDeviceStats
