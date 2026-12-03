/**
 * Getting a local meeting out of the browser.
 *
 * Until meetings can be published (a later change), this is the only way a
 * local meeting reaches anyone else — which makes it a requirement of the
 * feature, not a nicety. It is also the answer to "my browser storage is the
 * only copy": a file the user controls.
 */
import { getLocale } from '../contexts/LocaleContext'
import type { LocalMeeting } from './store'

export function meetingToMarkdown(meeting: LocalMeeting): string {
	const locale = getLocale()
	const isZh = locale === 'zh-CN'
	const when = new Date(meeting.started_at).toLocaleString(locale)
	const parts = [`# ${meeting.title}`, '', `*${when}*`, '']
	if (meeting.duration_seconds) {
		const mins = Math.round(meeting.duration_seconds / 60)
		parts.push(isZh ? `*时长：约 ${mins} 分钟*` : `*Duration: ~${mins} min*`, '')
	}
	if (meeting.speaker_count) {
		parts.push(isZh ? `*说话人：${meeting.speaker_count} 位*` : `*Speakers: ${meeting.speaker_count}*`, '')
	}
	parts.push('---', '')
	parts.push(meeting.summary_markdown ?? (isZh ? '_此会议未生成摘要。_' : '_No summary was generated for this meeting._'))
	if (meeting.transcript) parts.push('', '---', '', isZh ? '## 转写原文' : '## Transcript', '', meeting.transcript)
	return parts.join('\n')
}

/** Slug that survives every filesystem people actually use. */
const safeName = (title: string) =>
	title
		.replace(/[^\w\s-]/g, '')
		.trim()
		.replace(/\s+/g, '-')
		.slice(0, 60) || 'meeting'

export function downloadMeetingMarkdown(meeting: LocalMeeting): void {
	const blob = new Blob([meetingToMarkdown(meeting)], { type: 'text/markdown;charset=utf-8' })
	const url = URL.createObjectURL(blob)
	const a = document.createElement('a')
	a.href = url
	a.download = `${safeName(meeting.title)}.md`
	document.body.appendChild(a)
	a.click()
	a.remove()
	// Revoking synchronously can cancel the download in Safari.
	setTimeout(() => URL.revokeObjectURL(url), 10_000)
}
