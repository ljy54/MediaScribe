import WorkspaceShares from '../components/WorkspaceShares'
import { translateJobStatus, useLocale } from '../contexts/LocaleContext'
import { useWorkspace } from '../contexts/WorkspaceContext'
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import MarkdownView from '../components/MarkdownView'
import ThemeToggle from '../components/ThemeToggle'
import Spinner from '../components/Spinner'
import LegalFooter from '../components/LegalFooter'
import { useTheme } from '../contexts/ThemeContext'
import { AppTheme, darkTheme, lightTheme } from '../styles/theme'
import { jobTerminal, useJobProgress } from '../hooks/useJobProgress'
import {
	assetMediaUrl,
	confirmJobTerminology,
	createExport,
	createTranslationOperation,
	exportDownloadUrl,
	type ExportFormat,
	type ExportRecordItem,
	extractJobTerminology,
	fetchAllSegments,
	fetchExports,
	fetchGlossaries,
	fetchJob,
	fetchJobTerminology,
	fetchJobTranslations,
	fetchSubtitleQuality,
	fetchRevisions,
	type GlossaryItem,
	type JobDetailData,
	jobExportUrl,
	type JobTerminologyData,
	type LanguageTranslationStatus,
	mergeSegments,
	patchJobTerminology,
	patchSegment,
	patchTranslation,
	renameSpeaker,
	restoreRevision,
	type RevisionItem,
	saveRevision,
	type SpeakerItem,
	splitSegment,
	type TerminologyCandidateItem,
	type TranscriptSegmentItem,
	type TranslationItem,
	type SubtitleQuality,
	undoSegments,
} from '../api/jobs'
import { analyzeCueConstraints, formatTimestampMs } from '../utils/subtitleMetrics'
import LocalizationDelivery from '../components/LocalizationDelivery'
import { formatBytes } from '../utils/formatBytes'

const STAGES_ORDER = ['INGESTING', 'TRANSCRIBING', 'DIARIZING', 'SEGMENTING', 'TRANSLATING', 'SUMMARIZING']

export default function JobDetail() {
	const { locale, t } = useLocale()
	const { jobId } = useParams<{ jobId: string }>()
	const navigate = useNavigate()
	const location = useLocation()
	const { canEdit, team } = useWorkspace()
	const { theme } = useTheme()
	const colors: AppTheme = theme === 'light' ? lightTheme : darkTheme

	const { job: liveJob, action: jobAction } = useJobProgress(jobId ?? null)
	const [job, setJob] = useState<JobDetailData | null>(null)
	const [segments, setSegments] = useState<TranscriptSegmentItem[]>([])
	const [speakers, setSpeakers] = useState<SpeakerItem[]>([])
	const [currentVersion, setCurrentVersion] = useState(0)
	const [canUndo, setCanUndo] = useState(false)
	const [revisions, setRevisions] = useState<RevisionItem[]>([])
	const [exportsList, setExportsList] = useState<ExportRecordItem[]>([])
	const [loading, setLoading] = useState(true)
	const [busy, setBusy] = useState(false)
	const [error, setError] = useState<string | null>(null)
	const [notice, setNotice] = useState<string | null>(null)

	// Media & subtitle preview state
	const mediaRef = useRef<HTMLMediaElement | null>(null)
	const [currentTimeMs, setCurrentTimeMs] = useState(0)
	const [activeSegId, setActiveSegId] = useState<number | null>(null)

	// Editor state
	const [editingId, setEditingId] = useState<number | null>(null)
	const [editText, setEditText] = useState('')
	const [editStartMs, setEditStartMs] = useState(0)
	const [editEndMs, setEditEndMs] = useState(0)
	const [editSpeaker, setEditSpeaker] = useState('')

	// Split state
	const [splittingSeg, setSplittingSeg] = useState<TranscriptSegmentItem | null>(null)
	const [splitCharOffset, setSplitCharOffset] = useState<number>(1)

	// Multi-select merge state
	const [selectedIds, setSelectedIds] = useState<number[]>([])

	// Speaker rename state
	const [renamingSpeaker, setRenamingSpeaker] = useState<SpeakerItem | null>(null)
	const [speakerDraft, setSpeakerDraft] = useState('')

	// Version saving & history drawer
	const [versionNote, setVersionNote] = useState('')
	const [showVersions, setShowVersions] = useState(false)
	const [overflowOnly, setOverflowOnly] = useState(false)

	// Export options
	const [includeSpeakersInSubs, setIncludeSpeakersInSubs] = useState(false)
	const [vttRevisionKey, setVttRevisionKey] = useState(0)
	const [qualityState, setQualityState] = useState<{ key: string; quality: SubtitleQuality } | null>(null)
	const [qualityError, setQualityError] = useState('')

	// P3 Translation & Bilingual state
	const [glossaries, setGlossaries] = useState<GlossaryItem[]>([])
	const [targetLang, setTargetLang] = useState('en')
	const [selectedGlossaryId, setSelectedGlossaryId] = useState<string>('')
	const [forceRetranslate, setForceRetranslate] = useState(false)
	const [translations, setTranslations] = useState<TranslationItem[]>([])
	const [availableTargetLangs, setAvailableTargetLangs] = useState<string[]>([])
	const [languageStatuses, setLanguageStatuses] = useState<Record<string, LanguageTranslationStatus>>({})
	const [activeSubLang, setActiveSubLang] = useState<string>('')
	const [subtitleMode, setSubtitleMode] = useState<'source' | 'target' | 'bilingual'>('source')
	const [editingTranslationId, setEditingTranslationId] = useState<number | null>(null)
	const [editingTranslationVer, setEditingTranslationVer] = useState<number | null>(null)
	const [editTranslationText, setEditTranslationText] = useState('')
	const [activeTransOpId, setActiveTransOpId] = useState<string | null>(null)
	const [activeTransOpLang, setActiveTransOpLang] = useState<string>('')
	const { job: liveTransOp, action: transOpAction } = useJobProgress(activeTransOpId)
	const [translationStats, setTranslationStats] = useState<{
		consistency_rate: number
		expected_terms: number
		hit_terms: number
		violations: number
		failed: number
	} | null>(null)

	// Stage B: Pre-translation Topic Summary & Terminology Review state
	const [terminology, setTerminology] = useState<JobTerminologyData | null>(null)
	const [termSummaryDraft, setTermSummaryDraft] = useState('')
	const [termCandidatesDraft, setTermCandidatesDraft] = useState<TerminologyCandidateItem[]>([])
	const [termDirty, setTermDirty] = useState(false)
	const termSyncRef = useRef<{ dirty: boolean; key: string }>({ dirty: false, key: '' })

	const applyTerminologyResponse = useCallback((data: JobTerminologyData, forceSync = false) => {
		setTerminology(data)
		const nextKey = `${data.job_id}:${data.state}:${data.version}`
		if (forceSync || (!termSyncRef.current.dirty && nextKey !== termSyncRef.current.key)) {
			setTermSummaryDraft(data.topic_summary || '')
			setTermCandidatesDraft(data.candidates.map((c) => ({ ...c })))
			termSyncRef.current = { dirty: false, key: nextKey }
			setTermDirty(false)
		}
	}, [])

	const markTermDirty = () => {
		termSyncRef.current.dirty = true
		setTermDirty(true)
	}

	const applyTranslationResponse = useCallback((trRes: Awaited<ReturnType<typeof fetchJobTranslations>>) => {
		setTranslations(trRes.items)
		setAvailableTargetLangs(trRes.target_langs)
		setLanguageStatuses(trRes.language_status ?? {})
		setTranslationStats(trRes.summary.total > 0 ? trRes.summary : null)
	}, [])

	const loadAll = useCallback(async () => {
		if (!jobId) return
		try {
			const detail = await fetchJob(jobId)
			setJob(detail)
			const [segRes, revRes, expRes, trRes, glossList, termRes] = await Promise.all([
				fetchAllSegments(jobId),
				fetchRevisions(jobId),
				fetchExports(jobId),
				fetchJobTranslations(jobId),
				fetchGlossaries().catch(() => []),
				fetchJobTerminology(jobId).catch(() => null),
			])
			setSegments(segRes.items)
			setSpeakers(segRes.speakers)
			setCurrentVersion(segRes.current_version)
			setCanUndo(segRes.can_undo)
			setRevisions(revRes)
			setExportsList(expRes)
			setGlossaries(glossList)
			applyTranslationResponse(trRes)
			if (termRes) {
				applyTerminologyResponse(termRes)
			}
			if (detail.target_langs && detail.target_langs.length > 0 && targetLang === 'en') {
				setTargetLang(detail.target_langs[0])
			}
			if (trRes.target_langs.length > 0 && !activeSubLang) {
				setActiveSubLang(trRes.target_langs[0])
			}
			if (detail.glossary_id && !selectedGlossaryId) {
				setSelectedGlossaryId(detail.glossary_id)
			}
			const runningDerived = detail.derived_jobs?.find((d) => d.type === 'TRANSLATE' && !jobTerminal(d))
			if (runningDerived && !activeTransOpId) {
				setActiveTransOpId(runningDerived.id)
				setActiveTransOpLang(runningDerived.target_langs?.[0] || '')
			}
			setError(null)
		} catch (err) {
			setError(err instanceof Error ? err.message : t('job.loadError'))
		} finally {
			setLoading(false)
		}
	}, [jobId, t, applyTranslationResponse, applyTerminologyResponse])

	useEffect(() => {
		void loadAll()
	}, [loadAll])

	// Refresh translations & derived jobs when an async translation operation finishes.
	const liveTransOpStatus = liveTransOp?.status
	const liveTransOpRevision = liveTransOp?.revision
	useEffect(() => {
		if (!jobId || !liveTransOp) return
		if (!jobTerminal(liveTransOp)) return
		const completedLang = activeTransOpLang || targetLang.trim().toLowerCase()
		void (async () => {
			try {
				const [detail, trRes, segRes, expRes] = await Promise.all([
					fetchJob(jobId),
					fetchJobTranslations(jobId),
					fetchAllSegments(jobId),
					fetchExports(jobId),
				])
				setJob(detail)
				setSegments(segRes.items)
				setCurrentVersion(segRes.current_version)
				setCanUndo(segRes.can_undo)
				setExportsList(expRes)
				applyTranslationResponse(trRes)
				setVttRevisionKey((k) => k + 1)
				if (liveTransOp.error_code === 'ERR_TRANSLATION_CONFLICT') {
					setError(liveTransOp.error_message || t('job.transOpConflict'))
				} else if (liveTransOp.status === 'DONE') {
					if (completedLang) {
						setActiveSubLang(completedLang)
						setSubtitleMode((prev) => (prev === 'source' ? 'bilingual' : prev))
					}
					setNotice(t('job.transOpCompleted', { lang: completedLang }))
				} else if (liveTransOp.status === 'FAILED') {
					setError(liveTransOp.error_message || t('job.translationFailed'))
				}
			} catch (err) {
				setError(err instanceof Error ? err.message : t('job.loadError'))
			} finally {
				setActiveTransOpId(null)
			}
		})()
	}, [jobId, liveTransOpStatus, liveTransOpRevision])
	const liveRevision = liveJob?.revision
	const liveStatus = liveJob?.status
	useEffect(() => {
		if (!jobId || liveRevision === undefined) return
		void loadAll()
	}, [jobId, liveRevision, liveStatus, loadAll])

	const effectiveStatus = liveJob?.status ?? job?.status ?? 'QUEUED'
	const effectiveProgress = liveJob?.progress ?? job?.progress ?? 0
	const editable = canEdit && ['DONE', 'FAILED', 'CANCELED'].includes(effectiveStatus)
	const localizationLang = job?.type === 'LOCALIZE' && job.media_info?.kind === 'video' && effectiveStatus === 'DONE'
		? (activeSubLang || availableTargetLangs[0] || null)
		: null
	const qualityKey = `${jobId}:${localizationLang}:${includeSpeakersInSubs}:${vttRevisionKey}:${job?.revision}`
	const quality = qualityState?.key === qualityKey ? qualityState.quality : null
	useEffect(() => {
		if (!jobId || !localizationLang) return
		const controller = new AbortController()
		setQualityError('')
		void fetchSubtitleQuality(jobId, localizationLang, includeSpeakersInSubs, controller.signal)
			.then(data => {
				if (!controller.signal.aborted) setQualityState({ key: qualityKey, quality: data })
			})
			.catch(err => {
				if (!controller.signal.aborted) setQualityError(err instanceof Error ? err.message : t('job.loadError'))
			})
		return () => controller.abort()
	}, [jobId, localizationLang, includeSpeakersInSubs, qualityKey, t])

	const activeCue = useMemo(() => {
		if (segments.length === 0) return null
		const byTime = segments.find((s) => currentTimeMs >= s.start_ms && currentTimeMs <= s.end_ms)
		if (byTime) return byTime
		if (activeSegId !== null) return segments.find((s) => s.id === activeSegId) ?? null
		return segments[0]
	}, [segments, currentTimeMs, activeSegId])

	const overflowCount = useMemo(() => segments.filter((s) => s.timing_overflow).length, [segments])
	const displayedSegments = useMemo(
		() => (overflowOnly ? segments.filter((s) => s.timing_overflow) : segments),
		[segments, overflowOnly],
	)

	const selectionConsecutive = useMemo(() => {
		if (selectedIds.length < 2) return false
		const positions = selectedIds
			.map((id) => segments.find((s) => s.id === id)?.position ?? -1)
			.sort((a, b) => a - b)
		if (positions.some((p) => p < 0)) return false
		for (let i = 1; i < positions.length; i++) {
			if (positions[i] !== positions[i - 1] + 1) return false
		}
		return true
	}, [selectedIds, segments])

	const refreshAfterMutation = useCallback(async () => {
		if (!jobId) return
		const [segRes, revRes, trRes, expRes] = await Promise.all([
			fetchAllSegments(jobId),
			fetchRevisions(jobId),
			fetchJobTranslations(jobId),
			fetchExports(jobId),
		])
		setSegments(segRes.items)
		setSpeakers(segRes.speakers)
		setCurrentVersion(segRes.current_version)
		setCanUndo(segRes.can_undo)
		setRevisions(revRes)
		setExportsList(expRes)
		applyTranslationResponse(trRes)
		setVttRevisionKey((k) => k + 1)
	}, [jobId, applyTranslationResponse])

	const runMutation = useCallback(
		async (fn: () => Promise<void>, successMessage?: string) => {
			setBusy(true)
			setError(null)
			setNotice(null)
			try {
				await fn()
				await refreshAfterMutation()
				if (successMessage) setNotice(successMessage)
			} catch (err) {
				setError(err instanceof Error ? err.message : t('job.operationFailed'))
			} finally {
				setBusy(false)
			}
		},
		[refreshAfterMutation, t],
	)

	const handleUndo = useCallback(() => {
		if (!jobId || !canUndo || busy) return
		void runMutation(async () => {
			await undoSegments(jobId)
		}, t('job.undidChange'))
	}, [jobId, canUndo, busy, runMutation, t])

	// Ctrl+Z / Cmd+Z keyboard shortcut for undo when not editing inside an input.
	useEffect(() => {
		const onKeyDown = (e: KeyboardEvent) => {
			if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && !e.shiftKey) {
				const tag = (e.target as HTMLElement | null)?.tagName
				if (tag === 'INPUT' || tag === 'TEXTAREA') return
				if (canUndo && editable && !busy) {
					e.preventDefault()
					handleUndo()
				}
			}
		}
		window.addEventListener('keydown', onKeyDown)
		return () => window.removeEventListener('keydown', onKeyDown)
	}, [canUndo, editable, busy, handleUndo])

	const startEdit = (seg: TranscriptSegmentItem) => {
		setEditingId(seg.id)
		setEditText(seg.text)
		setEditStartMs(seg.start_ms)
		setEditEndMs(seg.end_ms)
		setEditSpeaker(seg.speaker_label ?? '')
		setSplittingSeg(null)
	}

	const saveEdit = () => {
		if (editingId === null) return
		const targetId = editingId
		void runMutation(async () => {
			await patchSegment(targetId, {
				text: editText,
				start_ms: editStartMs,
				end_ms: editEndMs,
				speaker_label: editSpeaker.trim() || null,
				clear_speaker: !editSpeaker.trim(),
			})
			setEditingId(null)
		}, t('job.segmentUpdated'))
	}

	const startSplit = (seg: TranscriptSegmentItem) => {
		setSplittingSeg(seg)
		setSplitCharOffset(Math.max(1, Math.floor(seg.text.trim().length / 2)))
		setEditingId(null)
	}

	const confirmSplit = () => {
		if (!splittingSeg) return
		const targetId = splittingSeg.id
		void runMutation(async () => {
			await splitSegment(targetId, { char_offset: splitCharOffset })
			setSplittingSeg(null)
		}, t('job.segmentSplit'))
	}

	const handleMergePair = (firstId: number, secondId: number) => {
		if (!jobId) return
		void runMutation(async () => {
			await mergeSegments(jobId, [firstId, secondId])
			setSelectedIds([])
		}, t('job.segmentsMerged'))
	}

	const handleMergeSelected = () => {
		if (!jobId || !selectionConsecutive) return
		void runMutation(async () => {
			await mergeSegments(jobId, selectedIds)
			setSelectedIds([])
		}, t('job.selectedMerged'))
	}

	const handleRenameSpeaker = () => {
		if (!jobId || !renamingSpeaker || !speakerDraft.trim()) return
		const spId = renamingSpeaker.id
		const nextLabel = speakerDraft.trim()
		void runMutation(async () => {
			await renameSpeaker(jobId, spId, nextLabel)
			setRenamingSpeaker(null)
			setSpeakerDraft('')
		}, t('job.speakerRenamed', { name: nextLabel }))
	}

	const handleSaveVersion = () => {
		if (!jobId) return
		void runMutation(async () => {
			await saveRevision(jobId, versionNote)
			setVersionNote('')
			setShowVersions(true)
		}, t('job.versionSaved'))
	}

	const handleRestoreVersion = (version: number) => {
		if (!jobId) return
		void runMutation(async () => {
			await restoreRevision(jobId, version)
		}, t('job.versionRestored', { version }))
	}

	const handleExport = async (fmt: ExportFormat) => {
		if (!jobId) return
		setBusy(true)
		setError(null)
		try {
			const exportLang = subtitleMode === 'source' ? null : (activeSubLang || availableTargetLangs[0] || null)
			const record = await createExport(jobId, fmt, includeSpeakersInSubs, {
				lang: exportLang,
				bilingual: subtitleMode === 'bilingual' && Boolean(exportLang),
				subtitleVersion: subtitleMode === 'bilingual' ? quality?.version : undefined,
			})
			const updated = await fetchExports(jobId)
			setExportsList(updated)
			const link = document.createElement('a')
			link.href = exportDownloadUrl(record.id)
			link.download = record.filename
			document.body.appendChild(link)
			link.click()
			link.remove()
			setNotice(t('job.exportedNotice', { filename: record.filename, size: formatBytes(record.size_bytes) }))
		} catch (err) {
			setError(err instanceof Error ? err.message : t('job.exportFailed'))
		} finally {
			setBusy(false)
		}
	}

	const resolvedActiveLang = activeSubLang || availableTargetLangs[0] || ''
	const activeLangStatus: LanguageTranslationStatus | null = resolvedActiveLang
		? (languageStatuses[resolvedActiveLang] ?? null)
		: null

	const formatIncompleteDetails = useCallback(
		(st: LanguageTranslationStatus | null): string => {
			if (!st) return ''
			const parts: string[] = []
			if (st.missing > 0) parts.push(t('job.countMissing', { count: st.missing }))
			if (st.stale > 0) parts.push(t('job.countStale', { count: st.stale }))
			if (st.unverified > 0) parts.push(t('job.countUnverified', { count: st.unverified }))
			if (st.failed > 0) parts.push(t('job.countFailed', { count: st.failed }))
			return parts.join(' · ')
		},
		[t],
	)

	const translationsBySegmentId = useMemo(() => {
		const map = new Map<number, TranslationItem>()
		if (!resolvedActiveLang) return map
		for (const item of translations) {
			if (item.target_lang === resolvedActiveLang) map.set(item.segment_id, item)
		}
		return map
	}, [translations, resolvedActiveLang])

	const submitRetranslate = async (options?: {
		lang?: string
		segmentIds?: number[] | null
		onlyOutdated?: boolean
		force?: boolean
	}) => {
		const cleanLang = (options?.lang ?? targetLang).trim().toLowerCase()
		if (!jobId || !cleanLang) return
		setBusy(true)
		setError(null)
		setNotice(null)
		try {
			const op = await createTranslationOperation(jobId, {
				target_lang: cleanLang,
				segment_ids: options?.segmentIds ?? null,
				glossary_id: selectedGlossaryId || null,
				expected_version: currentVersion,
				force: options?.force ?? forceRetranslate,
				only_outdated: Boolean(options?.onlyOutdated),
			})
			setTargetLang(cleanLang)
			setActiveTransOpLang(cleanLang)
			if (jobTerminal(op)) {
				const [detail, trRes] = await Promise.all([fetchJob(jobId), fetchJobTranslations(jobId)])
				setJob(detail)
				applyTranslationResponse(trRes)
				setActiveSubLang(cleanLang)
				setSubtitleMode((prev) => (prev === 'source' ? 'bilingual' : prev))
				setVttRevisionKey((k) => k + 1)
				setNotice(t('job.transOpCompleted', { lang: cleanLang }))
			} else {
				setActiveTransOpId(op.id)
				setNotice(
					t('job.transOpSubmitted', {
						count: op.segment_count,
						lang: cleanLang,
					}),
				)
			}
		} catch (err) {
			setError(err instanceof Error ? err.message : t('job.translationFailed'))
			void refreshAfterMutation()
		} finally {
			setBusy(false)
		}
	}

	const handleTranslate = async () => {
		await submitRetranslate()
	}

	const handleSaveTranslationEdit = async (overrideId?: number, overrideText?: string, overrideVer?: number | null) => {
		const trId = overrideId ?? editingTranslationId
		const textToSave = overrideText ?? editTranslationText
		const expVer = overrideId !== undefined ? overrideVer : editingTranslationVer
		if (trId === null || !jobId) return
		setBusy(true)
		setError(null)
		try {
			await patchTranslation(trId, textToSave, expVer)
			const [trRes, expRes] = await Promise.all([fetchJobTranslations(jobId), fetchExports(jobId)])
			applyTranslationResponse(trRes)
			setExportsList(expRes)
			setEditingTranslationId(null)
			setEditingTranslationVer(null)
			setVttRevisionKey((k) => k + 1)
			setNotice(t('job.translationUpdated'))
		} catch (err) {
			setError(err instanceof Error ? err.message : t('job.translationUpdateFailed'))
		} finally {
			setBusy(false)
		}
	}

	const reloadTerminologyAfterConflict = async () => {
		if (!jobId) return
		const fresh = await fetchJobTerminology(jobId).catch(() => null)
		if (fresh) applyTerminologyResponse(fresh, true)
	}

	const handleExtractTerminology = async () => {
		if (!jobId) return
		setBusy(true)
		setError(null)
		setNotice(null)
		try {
			const cleanLang = targetLang.trim().toLowerCase()
			const langs = job?.target_langs && job.target_langs.length > 0 ? job.target_langs : cleanLang ? [cleanLang] : ['en']
			const updated = await extractJobTerminology(jobId, langs)
			applyTerminologyResponse(updated, true)
			setNotice(t('job.termExtractedNotice', { count: updated.candidates.length }))
		} catch (err) {
			setError(err instanceof Error ? err.message : t('job.operationFailed'))
		} finally {
			setBusy(false)
		}
	}

	const handleSaveTerminologyDraft = async () => {
		if (!jobId) return
		setBusy(true)
		setError(null)
		setNotice(null)
		try {
			const updated = await patchJobTerminology(jobId, {
				expected_version: terminology?.version ?? 0,
				topic_summary: termSummaryDraft,
				candidates: termCandidatesDraft,
			})
			applyTerminologyResponse(updated, true)
			setNotice(t('job.termSavedNotice', { version: updated.version }))
		} catch (err) {
			setError(err instanceof Error ? err.message : t('job.operationFailed'))
			await reloadTerminologyAfterConflict()
		} finally {
			setBusy(false)
		}
	}

	const handleConfirmTerminology = async () => {
		if (!jobId) return
		setBusy(true)
		setError(null)
		setNotice(null)
		try {
			let baseVersion = terminology?.version ?? 0
			if (!terminology?.exists) {
				const created = await patchJobTerminology(jobId, {
					expected_version: 0,
					topic_summary: termSummaryDraft,
					candidates: termCandidatesDraft,
				})
				baseVersion = created.version
			}
			const res = await confirmJobTerminology(jobId, {
				expected_version: baseVersion,
				topic_summary: termSummaryDraft,
				candidates: termCandidatesDraft,
				retranslate: true,
			})
			applyTerminologyResponse(res.terminology, true)
			const detail = await fetchJob(jobId)
			setJob(detail)
			if (res.retranslate_jobs && res.retranslate_jobs.length > 0) {
				const firstOp = res.retranslate_jobs[0]
				setActiveTransOpId(firstOp.id)
				setActiveTransOpLang(firstOp.target_langs?.[0] || '')
			} else if (effectiveStatus === 'DONE') {
				const trRes = await fetchJobTranslations(jobId)
				applyTranslationResponse(trRes)
			}
			if (res.already_confirmed) {
				setNotice(t('job.termAlreadyConfirmedNotice'))
			} else if (res.dispatched) {
				setNotice(t('job.termConfirmedNotice', { snapshot: res.terminology.snapshot_version }))
			} else {
				setNotice(t('job.termConfirmedDoneNotice', { snapshot: res.terminology.snapshot_version }))
			}
		} catch (err) {
			setError(err instanceof Error ? err.message : t('job.operationFailed'))
			await reloadTerminologyAfterConflict()
		} finally {
			setBusy(false)
		}
	}

	const handleAddCustomTerm = () => {
		const defaultLang =
			terminology?.target_langs?.[0] ||
			job?.target_langs?.[0] ||
			targetLang.trim().toLowerCase() ||
			'en'
		markTermDirty()
		setTermCandidatesDraft((prev) => [
			...prev,
			{
				id: `custom-${Date.now()}-${prev.length}`,
				source_term: '',
				target_term: '',
				target_lang: defaultLang,
				case_sensitive: false,
				priority: 90,
				notes: null,
				segment_ids: [],
				segment_positions: [],
				source_excerpt: null,
				grounded: false,
				lang_warning: null,
				status: 'APPROVED',
				conflict: null,
			},
		])
	}

	const seekTo = (seg: TranscriptSegmentItem) => {
		setActiveSegId(seg.id)
		setCurrentTimeMs(seg.start_ms)
		if (mediaRef.current) {
			mediaRef.current.currentTime = seg.start_ms / 1000
		}
	}

	const citationParams = new URLSearchParams(location.search)
	const at = citationParams.get('at_ms')
	const citedTime = at !== null && /^\d+$/.test(at) && Number.isSafeInteger(Number(at)) ? Number(at) : null
	const citationSegment = citationParams.get('segment')
	const citedSegmentId = location.hash === '#job-transcript'
		? segments.find(segment => String(segment.id) === citationSegment)?.id
			?? segments.find(segment => citedTime !== null && segment.start_ms <= citedTime && citedTime < segment.end_ms)?.id
		: undefined

	useEffect(() => {
		if (loading || !job || !['#job-transcript', '#job-summary'].includes(location.hash)) return
		if (citedSegmentId !== undefined) setOverflowOnly(false)
		const frame = requestAnimationFrame(() => {
			const target = citedSegmentId !== undefined ? `segment-${citedSegmentId}` : location.hash.slice(1)
			document.getElementById(target)?.scrollIntoView({ block: 'start' })
		})
		if (location.hash === '#job-transcript' && citedTime !== null) {
			setCurrentTimeMs(citedTime)
			const media = mediaRef.current
			if (media?.readyState && Number.isFinite(citedTime)) media.currentTime = citedTime / 1000
		}
		return () => cancelAnimationFrame(frame)
	}, [citedSegmentId, citedTime, job, loading, location.hash])

	const seekCitation = (media: HTMLMediaElement) => {
		if (location.hash === '#job-transcript' && citedTime !== null && Number.isFinite(citedTime)) {
			media.currentTime = citedTime / 1000
		}
	}

	const cardStyle: React.CSSProperties = {
		backgroundColor: colors.background,
		border: `1px solid ${colors.border}`,
		borderRadius: 12,
		padding: '14px 16px',
		marginBottom: 14,
	}

	const btnStyle = (primary = false, disabled = false): React.CSSProperties => ({
		padding: '6px 12px',
		borderRadius: 6,
		border: primary ? 'none' : `1px solid ${colors.border}`,
		backgroundColor: primary ? colors.button.primary : colors.backgroundSecondary,
		color: primary ? colors.button.primaryText : colors.text,
		fontSize: 13,
		fontWeight: 500,
		fontFamily: 'inherit',
		cursor: disabled ? 'not-allowed' : 'pointer',
		opacity: disabled ? 0.5 : 1,
	})

	if (loading && !job) {
		return (
			<div className="page-container" style={{ maxWidth: 960, margin: '0 auto', padding: 24, color: colors.text }}>
				<p style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
					<Spinner label={t('job.loadingAria')} /> {t('job.loading')}
				</p>
			</div>
		)
	}

	if (!job) {
		return (
			<div className="page-container" style={{ maxWidth: 960, margin: '0 auto', padding: 24, color: colors.text }}>
				<button type="button" onClick={() => navigate('/record')} style={btnStyle()}>
					{t('job.backToRecord')}
				</button>
				<p style={{ marginTop: 16, color: colors.button.danger }}>{error || t('job.notFound')}</p>
			</div>
		)
	}

	const isVideo = job.media_info?.kind === 'video'
	const previewLang = subtitleMode === 'source' ? null : (activeSubLang || availableTargetLangs[0] || null)
	const previewBilingual = subtitleMode === 'bilingual' && Boolean(previewLang)
	const activeQualityCue = previewBilingual
		? quality?.cues.find(cue => cue.start_ms <= currentTimeMs && currentTimeMs < cue.end_ms)
		: undefined
	const vttTrackSrc =
		segments.length > 0 && (!previewBilingual || !localizationLang || quality)
			? `${jobExportUrl(job.id, 'vtt', includeSpeakersInSubs, true, {
				lang: previewLang, bilingual: previewBilingual, subtitleVersion: previewBilingual ? quality?.version : undefined,
			})}&v=${vttRevisionKey}`
			: undefined
	const editMetrics = editingId !== null ? analyzeCueConstraints(editText, editStartMs, editEndMs) : null
	const canEditTerminology = canEdit && ['REVIEWING', 'DONE', 'FAILED', 'CANCELED'].includes(effectiveStatus)
	const canConfirmTerminology = canEdit && ['REVIEWING', 'DONE'].includes(effectiveStatus)
	const showTerminologySection =
		effectiveStatus === 'REVIEWING' ||
		(segments.length > 0 && (Boolean(terminology?.exists) || editable))

	const terminologySection = showTerminologySection ? (
		<div
			id="job-terminology"
			style={{
				...cardStyle,
				border:
					effectiveStatus === 'REVIEWING'
						? '2px solid #f59e0b'
						: `1px solid ${colors.border}`,
			}}>
			<div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
				<div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
					<h2 style={{ margin: 0, fontSize: 16 }}>{t('job.termTitle')}</h2>
					{terminology?.exists && (
						<span
							style={{
								fontSize: 11,
								padding: '2px 8px',
								borderRadius: 999,
								fontWeight: 600,
								backgroundColor:
									terminology.state === 'CONFIRMED'
										? 'rgba(34, 197, 94, 0.14)'
										: terminology.state === 'PENDING'
											? 'rgba(245, 158, 11, 0.18)'
											: colors.backgroundSecondary,
								color:
									terminology.state === 'CONFIRMED'
										? colors.button.primary
										: terminology.state === 'PENDING'
											? '#d97706'
											: colors.secondaryText,
							}}>
							{terminology.state} · v{terminology.version}
						</span>
					)}
				</div>
				<div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
					{canEditTerminology && segments.length > 0 && (
						<button type="button" disabled={busy} onClick={() => void handleExtractTerminology()} style={btnStyle(false, busy)}>
							{t('job.termExtractBtn')}
						</button>
					)}
					{canEditTerminology && (
						<button type="button" disabled={busy} onClick={handleAddCustomTerm} style={btnStyle(false, busy)}>
							{t('job.termAddCandidate')}
						</button>
					)}
				</div>
			</div>

			{effectiveStatus === 'REVIEWING' && (
				<p
					role="status"
					style={{
						margin: '10px 0 0',
						padding: '8px 10px',
						borderRadius: 6,
						backgroundColor: 'rgba(245, 158, 11, 0.14)',
						color: '#d97706',
						fontSize: 13,
						fontWeight: 500,
					}}>
					{t('job.termAwaitingBanner')}
				</p>
			)}

			{terminology?.summary_degraded && (
				<p
					role="status"
					style={{
						margin: '8px 0 0',
						padding: '6px 10px',
						borderRadius: 6,
						backgroundColor: 'rgba(245, 158, 11, 0.12)',
						color: '#b45309',
						fontSize: 12,
					}}>
					{t('job.termDegradedWarning', { reason: terminology.degradation_reason || 'fallback' })}
				</p>
			)}

			{terminology?.exists && terminology.snapshot_version > 0 && (
				<p style={{ margin: '8px 0 0', fontSize: 12, color: colors.secondaryText }}>
					{terminology.state === 'CONFIRMED'
						? t('job.termConfirmedMeta', {
								snapshot: terminology.snapshot_version,
								by: terminology.confirmed_by_name || terminology.confirmed_by || 'Editor',
								time: terminology.confirmed_at ? new Date(terminology.confirmed_at).toLocaleString(locale) : '—',
							})
						: t('job.termAutoMeta', { snapshot: terminology.snapshot_version })}
				</p>
			)}

			<div style={{ marginTop: 10 }}>
				<label style={{ display: 'block', fontSize: 12, fontWeight: 600, marginBottom: 4, color: colors.secondaryText }}>
					{t('job.termTopicSummaryLabel')}
				</label>
				<textarea
					value={termSummaryDraft}
					disabled={!canEditTerminology || busy}
					onChange={(e) => {
						markTermDirty()
						setTermSummaryDraft(e.target.value)
					}}
					placeholder={t('job.termTopicSummaryPlaceholder')}
					rows={2}
					style={{
						width: '100%',
						boxSizing: 'border-box',
						padding: '7px 10px',
						borderRadius: 6,
						border: `1px solid ${colors.input.border}`,
						backgroundColor: colors.input.background,
						color: colors.input.text,
						fontFamily: 'inherit',
						fontSize: 13,
						resize: 'vertical',
					}}
				/>
			</div>

			{terminology && terminology.team_terms.length > 0 && (
				<div style={{ marginTop: 10 }}>
					<div style={{ fontSize: 12, fontWeight: 600, color: colors.secondaryText, marginBottom: 5 }}>
						{t('job.termTeamPriorityHeading', { count: terminology.team_terms.length })}
					</div>
					<div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
						{terminology.team_terms.map((tt, idx) => (
							<span
								key={`${tt.glossary_id}-${tt.id ?? idx}`}
								style={{
									fontSize: 12,
									padding: '3px 8px',
									borderRadius: 999,
									border: `1px solid ${colors.border}`,
									backgroundColor: colors.backgroundSecondary,
								}}>
								<strong>{tt.source_term}</strong> → {tt.target_term}{' '}
								<span style={{ color: colors.secondaryText }}>({tt.target_lang})</span>
							</span>
						))}
					</div>
				</div>
			)}

			<div style={{ marginTop: 12 }}>
				<div style={{ fontSize: 12, fontWeight: 600, color: colors.secondaryText, marginBottom: 6 }}>
					{t('job.termCandidatesHeading', { count: termCandidatesDraft.filter((c) => c.status !== 'REMOVED').length })}
				</div>
				{termCandidatesDraft.filter((c) => c.status !== 'REMOVED').length === 0 ? (
					<p style={{ margin: 0, fontSize: 13, color: colors.secondaryText }}>{t('job.termNoCandidates')}</p>
				) : (
					<div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
						{termCandidatesDraft.map((cand, idx) => {
							if (cand.status === 'REMOVED') return null
							const isSkipped = cand.status === 'SKIPPED'
							return (
								<div
									key={cand.id || idx}
									style={{
										padding: '8px 10px',
										borderRadius: 8,
										border: `1px solid ${cand.conflict ? '#f59e0b' : colors.border}`,
										backgroundColor: colors.backgroundSecondary,
										opacity: isSkipped ? 0.72 : 1,
									}}>
									<div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
										<input
											type="text"
											aria-label={t('job.termSourceTerm')}
											placeholder={t('job.termSourceTerm')}
											value={cand.source_term}
											disabled={!canEditTerminology || busy}
											onChange={(e) => {
												const val = e.target.value
												markTermDirty()
												setTermCandidatesDraft((prev) =>
													prev.map((item, i) => (i === idx ? { ...item, source_term: val } : item)),
												)
											}}
											style={{
												minWidth: 130,
												flex: '1 1 130px',
												padding: '5px 8px',
												borderRadius: 6,
												border: `1px solid ${colors.input.border}`,
												backgroundColor: colors.input.background,
												color: colors.input.text,
												fontSize: 13,
											}}
										/>
										<span style={{ color: colors.secondaryText }}>→</span>
										<input
											type="text"
											aria-label={t('job.termTargetTerm')}
											placeholder={t('job.termTargetTerm')}
											value={cand.target_term}
											disabled={!canEditTerminology || busy}
											onChange={(e) => {
												const val = e.target.value
												markTermDirty()
												setTermCandidatesDraft((prev) =>
													prev.map((item, i) => (i === idx ? { ...item, target_term: val } : item)),
												)
											}}
											style={{
												minWidth: 150,
												flex: '1 1 150px',
												padding: '5px 8px',
												borderRadius: 6,
												border: `1px solid ${colors.input.border}`,
												backgroundColor: colors.input.background,
												color: colors.input.text,
												fontSize: 13,
											}}
										/>
										<input
											type="text"
											value={cand.target_lang}
											disabled={!canEditTerminology || busy}
											onChange={(e) => {
												const val = e.target.value
												markTermDirty()
												setTermCandidatesDraft((prev) =>
													prev.map((item, i) => (i === idx ? { ...item, target_lang: val } : item)),
												)
											}}
											style={{
												width: 48,
												padding: '5px 6px',
												borderRadius: 6,
												border: `1px solid ${colors.input.border}`,
												backgroundColor: colors.input.background,
												color: colors.input.text,
												fontSize: 12,
												textAlign: 'center',
											}}
										/>
										<label style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 12 }}>
											<input
												type="checkbox"
												checked={cand.case_sensitive}
												disabled={!canEditTerminology || busy}
												onChange={(e) => {
													const checked = e.target.checked
													markTermDirty()
													setTermCandidatesDraft((prev) =>
														prev.map((item, i) => (i === idx ? { ...item, case_sensitive: checked } : item)),
													)
												}}
											/>
											{t('job.termCaseSensitive')}
										</label>
										{canEditTerminology && (
											<div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
												<button
													type="button"
													disabled={busy}
													onClick={() => {
														markTermDirty()
														setTermCandidatesDraft((prev) =>
															prev.map((item, i) =>
																i === idx
																	? { ...item, status: item.status === 'APPROVED' ? 'SKIPPED' : 'APPROVED' }
																	: item,
															),
														)
													}}
													style={btnStyle(cand.status === 'APPROVED', busy)}>
													{cand.status === 'APPROVED' ? t('job.termStatusApproved') : t('job.termStatusSkipped')}
												</button>
												<button
													type="button"
													disabled={busy}
													onClick={() => {
														markTermDirty()
														setTermCandidatesDraft((prev) =>
															prev.map((item, i) => (i === idx ? { ...item, status: 'REMOVED' } : item)),
														)
													}}
													style={btnStyle(false, busy)}>
													{t('job.termRemoveBtn')}
												</button>
											</div>
										)}
									</div>

									{(cand.source_excerpt || (cand.segment_ids && cand.segment_ids.length > 0)) && (
										<div style={{ marginTop: 6, fontSize: 12, color: colors.secondaryText, display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
											{cand.source_excerpt && <span>“{cand.source_excerpt}”</span>}
											{cand.segment_ids?.map((sid, sIdx) => {
												const segObj = segments.find((s) => s.id === sid)
												const posLabel =
													cand.segment_positions?.[sIdx] != null
														? cand.segment_positions[sIdx] + 1
														: segObj
															? segObj.position + 1
															: sid
												return (
													<button
														key={sid}
														type="button"
														onClick={() => {
															if (segObj) {
																seekTo(segObj)
																document.getElementById(`segment-${segObj.id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
															}
														}}
														style={{
															border: 'none',
															background: 'none',
															padding: 0,
															color: colors.button.primary,
															cursor: 'pointer',
															fontSize: 12,
															fontFamily: 'inherit',
															fontWeight: 600,
														}}>
														#{posLabel}
													</button>
												)
											})}
										</div>
									)}

									{cand.conflict && (
										<div style={{ marginTop: 5, fontSize: 12, color: '#d97706', display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
											{cand.conflict.kind === 'team_glossary' && (
												<span>
													⚠ {t('job.termConflictTeam', { glossary: cand.conflict.glossary_name || '', target: cand.conflict.team_target_term || '' })}
												</span>
											)}
											{cand.conflict.kind === 'workspace_glossary' && (
												<span>
													⚠ {t('job.termConflictWorkspace', { glossary: cand.conflict.glossary_name || '', target: cand.conflict.team_target_term || '' })}
												</span>
											)}
											{cand.conflict.alternatives && cand.conflict.alternatives.length > 0 && (
												<span style={{ display: 'inline-flex', gap: 4, alignItems: 'center', flexWrap: 'wrap' }}>
													⚠ {t('job.termConflictHomonym')}
													{cand.conflict.alternatives.map((alt) => (
														<button
															key={alt}
															type="button"
															disabled={!canEditTerminology || busy}
															onClick={() => {
																markTermDirty()
																setTermCandidatesDraft((prev) =>
																	prev.map((item, i) => (i === idx ? { ...item, target_term: alt, status: 'APPROVED' } : item)),
																)
															}}
															style={{
																padding: '1px 6px',
																borderRadius: 999,
																border: `1px solid ${colors.border}`,
																backgroundColor: colors.background,
																color: colors.text,
																cursor: canEditTerminology ? 'pointer' : 'default',
																fontSize: 11,
															}}>
															{alt}
														</button>
													))}
												</span>
											)}
										</div>
									)}

									{cand.lang_warning && (
										<div style={{ marginTop: 4, fontSize: 12, color: '#d97706' }}>
											⚠ {cand.lang_warning}
										</div>
									)}
								</div>
							)
						})}
					</div>
				)}
			</div>

			{canEditTerminology && (
				<div style={{ marginTop: 12, display: 'flex', flexWrap: 'wrap', gap: 8, justifyContent: 'flex-end' }}>
					<button
						type="button"
						disabled={busy || (!termDirty && Boolean(terminology?.exists))}
						onClick={() => void handleSaveTerminologyDraft()}
						style={btnStyle(false, busy || (!termDirty && Boolean(terminology?.exists)))}>
						{t('job.termSaveDraft')}
					</button>
					{canConfirmTerminology && (Boolean(terminology?.exists) || termDirty) && (
						<button
							type="button"
							disabled={busy}
							onClick={() => void handleConfirmTerminology()}
							style={btnStyle(true, busy)}>
							{effectiveStatus === 'REVIEWING'
								? t('job.termConfirmAndTranslate')
								: t('job.termConfirmAndRetranslate')}
						</button>
					)}
				</div>
			)}
		</div>
	) : null

	return (
		<div className="page-container" style={{ maxWidth: 980, margin: '0 auto', padding: '14px 20px 32px', color: colors.text }}>
			{/* Top bar */}
			<div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 10, marginBottom: 14 }}>
				<div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
					<button type="button" onClick={() => navigate('/record')} style={btnStyle()}>
						{t('job.recordBtn')}
					</button>
					{job.meeting_id && (
						<button type="button" onClick={() => navigate(`/summary/${job.meeting_id}`)} style={btnStyle()}>
							{t('job.summaryViewBtn')}
						</button>
					)}
				</div>
				<ThemeToggle />
			</div>

			{/* Job Header & Pipeline Stages */}
			<div style={cardStyle}>
				<div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12 }}>
					<div>
						<h1 style={{ margin: 0, fontSize: 22, fontFamily: "'Jost Variable', Jost, sans-serif" }}>
							{job.title || job.filename}
						</h1>
						<div style={{ marginTop: 6, display: 'flex', flexWrap: 'wrap', gap: 10, fontSize: 13, color: colors.secondaryText }}>
							<span>{t('job.statusLabel')} <strong style={{ color: colors.text }}>{translateJobStatus(effectiveStatus, locale)}</strong> ({effectiveProgress}%)</span>
							<span>{t('job.typeLabel')} {job.type}</span>
							{job.duration_ms != null && <span>{t('job.durationLabel')} {formatTimestampMs(job.duration_ms)}</span>}
							<span>{t('job.segmentsLabel')} {segments.length}</span>
							<span>{t('job.revisionLabel')} v{currentVersion}</span>
							{overflowCount > 0 && (
								<span style={{ color: '#d97706', fontWeight: 600 }}>{t('job.overflowCount', { count: overflowCount })}</span>
							)}
						</div>
					</div>
					<div style={{ display: 'flex', gap: 8 }}>
						{canEdit && liveJob && !jobTerminal(liveJob) && (
							<button type="button" disabled={busy} onClick={() => void jobAction('cancel')} style={btnStyle(false, busy)}>
								{t('job.cancel')}
							</button>
						)}
						{canEdit && (effectiveStatus === 'FAILED' || effectiveStatus === 'CANCELED') && (
							<button type="button" disabled={busy} onClick={() => void jobAction('retry')} style={btnStyle(true, busy)}>
								{t('job.retry')}
							</button>
						)}
					</div>
				</div>

				<progress aria-label={t('job.progressAria')} value={effectiveProgress} max={100} style={{ width: '100%', marginTop: 10, height: 8 }} />

				<div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 10 }}>
					{STAGES_ORDER.map((stageName) => {
						const st = job.stages.find((item) => item.stage === stageName)
						const status = st?.status ?? (effectiveStatus === stageName ? 'RUNNING' : 'PENDING')
						const elapsed = typeof st?.metrics?.elapsed_ms === 'number' ? ` (${(st.metrics.elapsed_ms / 1000).toFixed(1)}s)` : ''
						return (
							<span
								key={stageName}
								style={{
									fontSize: 12,
									padding: '3px 8px',
									borderRadius: 999,
									border: `1px solid ${colors.border}`,
									backgroundColor: status === 'DONE' ? 'rgba(34, 197, 94, 0.12)' : status === 'RUNNING' ? 'rgba(59, 130, 246, 0.14)' : colors.backgroundSecondary,
									color: status === 'FAILED' ? colors.button.danger : colors.text,
								}}>
								{translateJobStatus(stageName, locale)}: {translateJobStatus(status, locale)}{elapsed}
							</span>
						)
					})}
				</div>

				{(error || job.error_message) && (
					<p role="alert" style={{ marginTop: 10, marginBottom: 0, color: colors.button.danger, fontSize: 14 }}>
						{error || job.error_message}
					</p>
				)}
				{notice && (
					<p role="status" style={{ marginTop: 10, marginBottom: 0, color: colors.button.primary, fontSize: 14 }}>
						{notice}
					</p>
				)}
			</div>

			{effectiveStatus === 'REVIEWING' && terminologySection}

			{/* Media & Subtitle Preview */}
			{segments.length > 0 && (
				<div style={cardStyle}>
					<h2 style={{ margin: '0 0 10px', fontSize: 16 }}>{t('job.previewTitle')}</h2>
					{isVideo ? (
						<video
							ref={(el) => { mediaRef.current = el }}
							onLoadedMetadata={event => seekCitation(event.currentTarget)}
							controls
							src={assetMediaUrl(job.asset_id)}
							onTimeUpdate={(e) => setCurrentTimeMs(Math.round(e.currentTarget.currentTime * 1000))}
							style={{ width: '100%', maxHeight: 340, borderRadius: 8, backgroundColor: '#000' }}>
							{vttTrackSrc && <track kind="subtitles" src={vttTrackSrc} srcLang={job.language || 'und'} label={t('job.subtitlesTrackLabel')} default />}
						</video>
					) : (
						<audio
							ref={(el) => { mediaRef.current = el }}
							onLoadedMetadata={event => seekCitation(event.currentTarget)}
							controls
							src={assetMediaUrl(job.asset_id)}
							onTimeUpdate={(e) => setCurrentTimeMs(Math.round(e.currentTarget.currentTime * 1000))}
							style={{ width: '100%' }}
						/>
					)}

					<div
						style={{
							marginTop: 10,
							padding: '12px 16px',
							borderRadius: 8,
							backgroundColor: theme === 'light' ? '#111827' : '#090d16',
							color: '#f9fafb',
							textAlign: 'center',
							minHeight: 54,
							display: 'flex',
							flexDirection: 'column',
							justifyContent: 'center',
							gap: 4,
						}}>
						{activeQualityCue ? (
							<>
								<div style={{ fontSize: 11, color: '#9ca3af' }}>
									{formatTimestampMs(activeQualityCue.start_ms)} → {formatTimestampMs(activeQualityCue.end_ms)}
								</div>
								{activeQualityCue.source_lines.map((line, index) => <div key={`src-${index}`}>{line}</div>)}
								{activeQualityCue.target_lines.map((line, index) => <div key={`tgt-${index}`} style={{ color: '#93c5fd' }}>{line}</div>)}
							</>
						) : activeCue ? (
							<>
								<div style={{ fontSize: 11, color: '#9ca3af' }}>
									{formatTimestampMs(activeCue.start_ms)} → {formatTimestampMs(activeCue.end_ms)}
									{activeCue.speaker_label ? ` · ${activeCue.speaker_label}` : ''}
								</div>
								{subtitleMode !== 'target' &&
									(activeCue.lines?.length ? activeCue.lines : [activeCue.text]).map((line, i) => (
										<div key={`src-${i}`} style={{ fontSize: 17, lineHeight: 1.35, fontWeight: 500 }}>
											{line}
										</div>
									))}
								{subtitleMode !== 'source' && (() => {
									const tr = translationsBySegmentId.get(activeCue.id)
									if (!tr || tr.status === 'MISSING' || tr.status === 'FAILED' || !tr.translated_text) {
										return (
											<div style={{ fontSize: subtitleMode === 'bilingual' ? 14 : 16, lineHeight: 1.35, fontWeight: 500, color: '#fca5a5' }}>
												{t('job.previewMissing')}
											</div>
										)
									}
									if (tr.status === 'STALE') {
										return (
											<div style={{ fontSize: subtitleMode === 'bilingual' ? 14 : 16, lineHeight: 1.35, fontWeight: 500, color: '#fbbf24' }}>
												{t('job.previewStale', { text: tr.translated_text })}
											</div>
										)
									}
									if (tr.status === 'UNVERIFIED') {
										return (
											<div style={{ fontSize: subtitleMode === 'bilingual' ? 14 : 16, lineHeight: 1.35, fontWeight: 500, color: '#fbbf24' }}>
												{t('job.previewUnverified', { text: tr.translated_text })}
											</div>
										)
									}
									const lines = tr.lines?.length ? tr.lines : [tr.translated_text]
									return lines.map((line, i) => (
										<div
											key={`tgt-${i}`}
											style={{
												fontSize: subtitleMode === 'bilingual' ? 15 : 17,
												lineHeight: 1.35,
												fontWeight: 500,
												color: subtitleMode === 'bilingual' ? '#93c5fd' : '#f9fafb',
											}}>
											{line}
										</div>
									))
								})()}
							</>
						) : (
							<span style={{ fontSize: 13, color: '#9ca3af' }}>{t('job.noActiveCue')}</span>
						)}
					</div>
				</div>
			)}

			{localizationLang && qualityError && <p role="alert">{qualityError}</p>}
			{quality && jobId && (
				<LocalizationDelivery
					key={`subtitle-quality-${jobId}`}
					jobId={jobId}
					quality={quality}
					canEdit={editable}
					derived={job.derived_jobs ?? []}
					records={exportsList}
					onRecords={setExportsList}
					onOperation={operation => setJob(previous => previous && ({
						...previous, derived_jobs: [operation, ...(previous.derived_jobs ?? []).filter(item => item.id !== operation.id)],
					}))}
					onQuality={data => setQualityState({ key: qualityKey, quality: data })}
					onSeek={cue => {
						setActiveSegId(cue.segment_id)
						setCurrentTimeMs(cue.start_ms)
						if (mediaRef.current) mediaRef.current.currentTime = cue.start_ms / 1000
					}}
					onApply={result => handleSaveTranslationEdit(result.translation_id, result.text, result.translation_version)}
					cardStyle={cardStyle}
					buttonStyle={btnStyle}
				/>
			)}
			{job.summary_markdown && <section id="job-summary" style={cardStyle}>
				<h2>{t('job.summaryTitle')}</h2>
				<MarkdownView markdown={job.summary_markdown} theme={colors} />
			</section>}
			{canEdit && effectiveStatus === 'DONE' && <p><Link to={`/knowledge?view=actions&job_id=${job.id}`}>{t('job.extractActions')}</Link></p>}
			{canEdit && team && effectiveStatus === 'DONE' && <WorkspaceShares key={job.id} id={job.id} kind="job" teamId={team.id} />}

			{effectiveStatus !== 'REVIEWING' && terminologySection}

			{/* Translation & Glossary Panel */}
			{segments.length > 0 && (editable || availableTargetLangs.length > 0) && (
				<div style={cardStyle}>
					<div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 10, marginBottom: 10 }}>
						<h2 style={{ margin: 0, fontSize: 16 }}>{t('job.translationPanelTitle')}</h2>
						{editable && (
							<button type="button" onClick={() => navigate('/glossaries')} style={btnStyle()}>
								{t('job.manageGlossaries')}
							</button>
						)}
					</div>
					{editable && (
						<div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
							<label style={{ fontSize: 13, display: 'flex', alignItems: 'center', gap: 6 }}>
								{t('job.targetLangLabel')}
								<input
									type="text"
									value={targetLang}
									onChange={(e) => setTargetLang(e.target.value)}
									placeholder="en"
									style={{
										width: 64,
										padding: '5px 8px',
										borderRadius: 6,
										border: `1px solid ${colors.input.border}`,
										backgroundColor: colors.input.background,
										color: colors.input.text,
										fontSize: 13,
									}}
								/>
							</label>
							<select
								aria-label={t('job.glossaryAria')}
								value={selectedGlossaryId}
								onChange={(e) => setSelectedGlossaryId(e.target.value)}
								style={{
									padding: '6px 10px',
									borderRadius: 6,
									border: `1px solid ${colors.input.border}`,
									backgroundColor: colors.input.background,
									color: colors.input.text,
									fontSize: 13,
								}}>
								<option value="">{t('job.noGlossary')}</option>
								{glossaries.map((g) => (
									<option key={g.id} value={g.id}>
										{t('job.glossaryOption', { name: g.name, src: g.source_lang, tgt: g.target_lang, count: g.term_count })}
									</option>
								))}
							</select>
							<label style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 12 }}>
								<input type="checkbox" checked={forceRetranslate} onChange={(e) => setForceRetranslate(e.target.checked)} />
								{t('job.bypassCache')}
							</label>
							<button
								type="button"
								disabled={busy || Boolean(liveTransOp && !jobTerminal(liveTransOp)) || !targetLang.trim()}
								onClick={() => void handleTranslate()}
								style={btnStyle(true, busy || Boolean(liveTransOp && !jobTerminal(liveTransOp)) || !targetLang.trim())}>
								{t('job.translateSubtitles')}
							</button>
							{activeLangStatus && activeLangStatus.outdated_segment_ids.length > 0 && (
								<button
									type="button"
									disabled={busy || Boolean(liveTransOp && !jobTerminal(liveTransOp))}
									onClick={() =>
										void submitRetranslate({
											lang: resolvedActiveLang,
											segmentIds: activeLangStatus.outdated_segment_ids,
										})
									}
									style={btnStyle(false, busy || Boolean(liveTransOp && !jobTerminal(liveTransOp)))}>
									{t('job.retranslateOutdated', { count: activeLangStatus.outdated_segment_ids.length })}
								</button>
							)}
							{selectedIds.length > 0 && (resolvedActiveLang || targetLang.trim()) && (
								<button
									type="button"
									disabled={busy || Boolean(liveTransOp && !jobTerminal(liveTransOp))}
									onClick={() =>
										void submitRetranslate({
											lang: resolvedActiveLang || targetLang,
											segmentIds: selectedIds,
										})
									}
									style={btnStyle(false, busy || Boolean(liveTransOp && !jobTerminal(liveTransOp)))}>
									{t('job.retranslateSelected', { count: selectedIds.length })}
								</button>
							)}
						</div>
					)}

					{liveTransOp && !jobTerminal(liveTransOp) && (
						<div
							style={{
								marginTop: 10,
								padding: '8px 12px',
								borderRadius: 8,
								backgroundColor: colors.backgroundSecondary,
								border: `1px solid ${colors.border}`,
								display: 'flex',
								flexWrap: 'wrap',
								justifyContent: 'space-between',
								alignItems: 'center',
								gap: 10,
								fontSize: 13,
							}}>
							<span>
								{t('job.transOpRunning', {
									lang: activeTransOpLang || targetLang,
									status: translateJobStatus(liveTransOp.status, locale),
									progress: liveTransOp.progress,
								})}
							</span>
							{canEdit && (
								<button type="button" onClick={() => void transOpAction('cancel')} style={btnStyle()}>
									{t('job.cancel')}
								</button>
							)}
						</div>
					)}

					{availableTargetLangs.length > 0 && (
						<div style={{ marginTop: 10, display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'center', fontSize: 13 }}>
							<span>{t('job.previewAndExport')}</span>
							{(['source', 'target', 'bilingual'] as const).map((mode) => (
								<button
									key={mode}
									type="button"
									onClick={() => {
										setSubtitleMode(mode)
										setVttRevisionKey((k) => k + 1)
									}}
									style={btnStyle(subtitleMode === mode)}>
									{mode === 'source'
										? t('job.modeSource')
										: mode === 'target'
											? t('job.modeTarget', { lang: resolvedActiveLang })
											: t('job.modeBilingual', { lang: resolvedActiveLang })}
								</button>
							))}
							{availableTargetLangs.length > 1 && (
								<select
									aria-label={t('job.activeTransLangAria')}
									value={resolvedActiveLang}
									onChange={(e) => {
										setActiveSubLang(e.target.value)
										setVttRevisionKey((k) => k + 1)
									}}
									style={{
										padding: '5px 8px',
										borderRadius: 6,
										border: `1px solid ${colors.input.border}`,
										backgroundColor: colors.input.background,
										color: colors.input.text,
										fontSize: 13,
									}}>
									{availableTargetLangs.map((l) => (
										<option key={l} value={l}>{l}</option>
									))}
								</select>
							)}
							{activeLangStatus && (
								<span
									style={{
										fontSize: 12,
										padding: '2px 8px',
										borderRadius: 999,
										backgroundColor: activeLangStatus.export_ready ? 'rgba(34, 197, 94, 0.14)' : 'rgba(245, 158, 11, 0.16)',
										color: activeLangStatus.export_ready ? colors.button.primary : '#d97706',
										fontWeight: 600,
									}}>
									{activeLangStatus.export_ready
										? t('job.langReadinessReady', { valid: activeLangStatus.valid, total: activeLangStatus.segment_total })
										: t('job.langReadinessIncomplete', {
												valid: activeLangStatus.valid,
												total: activeLangStatus.segment_total,
												details: formatIncompleteDetails(activeLangStatus),
											})}
								</span>
							)}
							{translationStats && (
								<span style={{ color: colors.secondaryText }}>
									{t('job.glossaryConsistency')} <strong style={{ color: colors.text }}>{(translationStats.consistency_rate * 100).toFixed(1)}%</strong>{' '}
									{t('job.glossaryTermsStats', {
										hit: translationStats.hit_terms,
										expected: translationStats.expected_terms,
										violations: translationStats.violations > 0 ? t('job.glossaryViolations', { count: translationStats.violations }) : '',
									})}
								</span>
							)}
						</div>
					)}

					{job.derived_jobs && job.derived_jobs.length > 0 && (
						<details style={{ marginTop: 10 }}>
							<summary style={{ cursor: 'pointer', fontSize: 12, color: colors.secondaryText }}>
								{t('job.transOpHistory', { count: job.derived_jobs.length })}
							</summary>
							<div style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 4 }}>
								{job.derived_jobs.map((op) => (
									<div
										key={op.id}
										style={{
											fontSize: 12,
											padding: '5px 8px',
											borderRadius: 6,
											backgroundColor: colors.backgroundSecondary,
											display: 'flex',
											flexWrap: 'wrap',
											justifyContent: 'space-between',
											gap: 8,
										}}>
										<span>
											<strong>{op.title || op.type}</strong> · {translateJobStatus(op.status, locale)} ({op.progress}%)
											{op.error_message ? ` — ${op.error_message}` : ''}
										</span>
										<span style={{ color: colors.secondaryText }}>
											{new Date(op.created_at).toLocaleTimeString(locale)}
										</span>
									</div>
								))}
							</div>
						</details>
					)}
				</div>
			)}

			{/* Speakers Bar */}
			{speakers.length > 0 && (
				<div style={cardStyle}>
					<div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
						<strong style={{ fontSize: 14 }}>{t('job.speakersLabel')}</strong>
						{speakers.map((sp) => (
							<button
								key={sp.id}
								type="button"
								disabled={!editable || busy}
								onClick={() => {
									setRenamingSpeaker(sp)
									setSpeakerDraft(sp.label)
								}}
								title={t('job.renameSpeakerTitle')}
								style={btnStyle(false, !editable || busy)}>
								{sp.label} ✎
							</button>
						))}
					</div>
					{renamingSpeaker && (
						<div style={{ display: 'flex', gap: 8, marginTop: 10, alignItems: 'center' }}>
							<input
								type="text"
								aria-label={t('job.newSpeakerAria')}
								value={speakerDraft}
								onChange={(e) => setSpeakerDraft(e.target.value)}
								style={{
									padding: '6px 10px',
									borderRadius: 6,
									border: `1px solid ${colors.input.border}`,
									backgroundColor: colors.input.background,
									color: colors.input.text,
									fontSize: 13,
								}}
							/>
							<button type="button" disabled={busy || !speakerDraft.trim()} onClick={handleRenameSpeaker} style={btnStyle(true, busy)}>
								{t('job.saveName')}
							</button>
							<button type="button" onClick={() => setRenamingSpeaker(null)} style={btnStyle()}>
								{t('common.cancel')}
							</button>
						</div>
					)}
				</div>
			)}

			{/* Export Center */}
			{segments.length > 0 && (
				<div style={cardStyle}>
					<div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
						<h2 style={{ margin: 0, fontSize: 16 }}>{t('job.exportTitle')}</h2>
						<label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, cursor: 'pointer' }}>
							<input
								type="checkbox"
								checked={includeSpeakersInSubs}
								onChange={(e) => setIncludeSpeakersInSubs(e.target.checked)}
							/>
							{t('job.includeSpeakers')}
						</label>
					</div>
					{subtitleMode !== 'source' && activeLangStatus && !activeLangStatus.export_ready && (
						<p
							role="status"
							style={{
								margin: '10px 0 0',
								padding: '8px 10px',
								borderRadius: 6,
								backgroundColor: 'rgba(245, 158, 11, 0.14)',
								color: '#d97706',
								fontSize: 13,
							}}>
							{t('job.exportBlockedIncomplete', {
								lang: resolvedActiveLang,
								details: formatIncompleteDetails(activeLangStatus),
							})}
						</p>
					)}
					<div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 10 }}>
						{(['srt', 'vtt', 'ass', 'txt', 'json', 'md'] as ExportFormat[]).map((fmt) => {
							const exportBlocked = subtitleMode !== 'source' && Boolean(!activeLangStatus || !activeLangStatus.export_ready)
								|| Boolean(previewBilingual && localizationLang && ['srt', 'vtt', 'ass'].includes(fmt) && !quality?.ready)
							return canEdit ? (
								<button
									key={fmt}
									type="button"
									disabled={busy || exportBlocked}
									onClick={() => void handleExport(fmt)}
									style={btnStyle(fmt === 'srt', busy || exportBlocked)}>
									{t('job.downloadFmt', { fmt: fmt.toUpperCase() })}
								</button>
							) : exportBlocked ? (
								<button key={fmt} type="button" disabled style={btnStyle(false, true)}>
									{fmt.toUpperCase()}
								</button>
							) : (
								<a
									key={fmt}
									href={jobExportUrl(job.id, fmt, includeSpeakersInSubs, false, {
										lang: subtitleMode === 'source' ? undefined : previewLang,
										bilingual: previewBilingual,
										subtitleVersion: previewBilingual && ['srt', 'vtt', 'ass'].includes(fmt) ? quality?.version : undefined,
									})}
									download
									style={btnStyle()}>
									{fmt.toUpperCase()}
								</a>
							)
						})}
					</div>

					{exportsList.length > 0 && (
						<details style={{ marginTop: 10 }}>
							<summary style={{ cursor: 'pointer', fontSize: 13, color: colors.secondaryText }}>
								{t('job.exportHistory', { count: exportsList.length })}
							</summary>
							<div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
								{exportsList.map((item) => (
									<div
										key={item.id}
										style={{
											display: 'flex',
											flexWrap: 'wrap',
											justifyContent: 'space-between',
											alignItems: 'center',
											gap: 8,
											padding: '6px 10px',
											borderRadius: 6,
											backgroundColor: colors.backgroundSecondary,
											fontSize: 13,
										}}>
										<span style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
											<strong>{item.filename}</strong>
											{item.revision_version != null && (
												<span
													style={{
														fontSize: 11,
														padding: '1px 6px',
														borderRadius: 999,
														backgroundColor: item.is_historical ? 'rgba(245, 158, 11, 0.16)' : colors.background,
														color: item.is_historical ? '#d97706' : colors.secondaryText,
														border: `1px solid ${colors.border}`,
													}}>
													{item.is_historical
														? t('job.exportHistoricalBadge', { version: item.revision_version })
														: t('job.exportVersionBadge', { version: item.revision_version })}
												</span>
											)}
											<span>· {formatBytes(item.size_bytes)} · {t('job.expiresOn', { date: new Date(item.expires_at).toLocaleDateString(locale) })}</span>
										</span>
										<a href={exportDownloadUrl(item.id)} download={item.filename} style={{ color: colors.button.primary, textDecoration: 'none', fontWeight: 500 }}>
											{t('job.downloadAgain')}
										</a>
									</div>
								))}
							</div>
						</details>
					)}
				</div>
			)}

			{/* Segment Editor & Version Controls */}
			<div id="job-transcript" style={cardStyle}>
				<div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 10, marginBottom: 12 }}>
					<h2 style={{ margin: 0, fontSize: 16 }}>{t('job.editorTitle')}</h2>
					<div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
						<button type="button" disabled={!canUndo || !editable || busy} onClick={handleUndo} style={btnStyle(false, !canUndo || !editable || busy)}>
							{t('job.undoShortcut')}
						</button>
						{selectedIds.length >= 2 && (
							<button
								type="button"
								disabled={!selectionConsecutive || !editable || busy}
								onClick={handleMergeSelected}
								style={btnStyle(true, !selectionConsecutive || !editable || busy)}>
								{t('job.mergeSelected', { count: selectedIds.length })}
							</button>
						)}
						{overflowCount > 0 && (
							<button type="button" onClick={() => setOverflowOnly((v) => !v)} style={btnStyle(overflowOnly)}>
								{overflowOnly ? t('job.showAll') : t('job.overflowOnly', { count: overflowCount })}
							</button>
						)}
						<button type="button" onClick={() => setShowVersions((v) => !v)} style={btnStyle()}>
							{t('job.versionsBtn', { count: revisions.length })}
						</button>
					</div>
				</div>

				{/* Save Version Bar */}
				{editable && segments.length > 0 && (
					<div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 12 }}>
						<input
							type="text"
							placeholder={t('job.versionNotePlaceholder')}
							value={versionNote}
							onChange={(e) => setVersionNote(e.target.value)}
							style={{
								flex: 1,
								minWidth: 220,
								padding: '6px 10px',
								borderRadius: 6,
								border: `1px solid ${colors.input.border}`,
								backgroundColor: colors.input.background,
								color: colors.input.text,
								fontSize: 13,
							}}
						/>
						<button type="button" disabled={busy} onClick={handleSaveVersion} style={btnStyle(true, busy)}>
							{t('job.saveVersion')}
						</button>
					</div>
				)}

				{/* Version History List */}
				{showVersions && revisions.length > 0 && (
					<div style={{ marginBottom: 14, padding: 10, borderRadius: 8, backgroundColor: colors.backgroundSecondary, border: `1px solid ${colors.border}` }}>
						<strong style={{ fontSize: 13 }}>{t('job.versionHistory')}</strong>
						<div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 220, overflowY: 'auto' }}>
							{revisions.map((rev) => (
								<div key={rev.version} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, fontSize: 13 }}>
									<span>
										<strong>v{rev.version}</strong> · {rev.source}
										{rev.note ? ` — ${rev.note}` : ''} {t('job.versionSegments', { count: rev.segment_count, time: new Date(rev.created_at).toLocaleTimeString(locale) })}
									</span>
									{editable && rev.version !== currentVersion && (
										<button type="button" disabled={busy} onClick={() => handleRestoreVersion(rev.version)} style={btnStyle(false, busy)}>
											{t('job.restore')}
										</button>
									)}
								</div>
							))}
						</div>
					</div>
				)}

				{/* Segments List */}
				{displayedSegments.length === 0 ? (
					<p style={{ color: colors.secondaryText, fontSize: 14 }}>
						{segments.length === 0 ? t('job.noSegmentsYet') : t('job.noFilteredSegments')}
					</p>
				) : (
					<div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
						{displayedSegments.map((seg, idx) => {
							const isEditingThis = editingId === seg.id
							const isSplittingThis = splittingSeg?.id === seg.id
							const isActive = activeCue?.id === seg.id
							const nextSeg = displayedSegments[idx + 1]
							const canMergeNext = nextSeg && nextSeg.position === seg.position + 1
							return (
								<div
									key={seg.id}
									id={`segment-${seg.id}`}
									className={seg.id === citedSegmentId ? 'knowledge-cited-row' : undefined}
									style={{
										padding: '10px 12px',
										borderRadius: 8,
										border: `1px solid ${isActive ? colors.button.primary : colors.border}`,
										backgroundColor: isActive ? 'rgba(34, 197, 94, 0.05)' : colors.backgroundSecondary,
									}}>
									<div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
										<div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
											{editable && (
												<input
													type="checkbox"
													aria-label={t('job.selectSegmentAria', { pos: seg.position + 1 })}
													checked={selectedIds.includes(seg.id)}
													onChange={(e) => {
														setSelectedIds((prev) =>
															e.target.checked ? [...prev, seg.id] : prev.filter((id) => id !== seg.id),
														)
													}}
												/>
											)}
											<button
												type="button"
												onClick={() => seekTo(seg)}
												title={t('job.seekPreviewTitle')}
												style={{
													background: 'none',
													border: 'none',
													padding: 0,
													color: colors.button.primary,
													cursor: 'pointer',
													fontSize: 12,
													fontFamily: 'monospace',
													fontWeight: 600,
												}}>
												#{seg.position + 1} · {formatTimestampMs(seg.start_ms)} – {formatTimestampMs(seg.end_ms)} ({((seg.end_ms - seg.start_ms) / 1000).toFixed(2)}s)
											</button>
											{seg.speaker_label && (
												<span style={{ fontSize: 12, padding: '2px 7px', borderRadius: 999, border: `1px solid ${colors.border}`, backgroundColor: colors.background }}>
													{seg.speaker_label}
												</span>
											)}
											{seg.timing_overflow && (
												<span style={{ fontSize: 11, padding: '2px 6px', borderRadius: 999, backgroundColor: 'rgba(245, 158, 11, 0.16)', color: '#d97706', fontWeight: 600 }}>
													{t('job.overflowBadge')}
												</span>
											)}
										</div>
										{editable && !isEditingThis && !isSplittingThis && (
											<div style={{ display: 'flex', gap: 6 }}>
												<button type="button" disabled={busy} onClick={() => startEdit(seg)} style={btnStyle(false, busy)}>
													{t('job.edit')}
												</button>
												<button type="button" disabled={busy || seg.text.trim().length < 2} onClick={() => startSplit(seg)} style={btnStyle(false, busy)}>
													{t('job.split')}
												</button>
												{canMergeNext && (
													<button type="button" disabled={busy} onClick={() => handleMergePair(seg.id, nextSeg.id)} style={btnStyle(false, busy)}>
														{t('job.mergeNext')}
													</button>
												)}
											</div>
										)}
									</div>

									{isEditingThis ? (
										<div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
											<textarea
												aria-label={t('job.editSegmentAria')}
												value={editText}
												onChange={(e) => setEditText(e.target.value)}
												rows={2}
												style={{
													width: '100%',
													padding: '8px 10px',
													borderRadius: 6,
													border: `1px solid ${colors.input.border}`,
													backgroundColor: colors.input.background,
													color: colors.input.text,
													fontSize: 14,
													fontFamily: 'inherit',
													boxSizing: 'border-box',
												}}
											/>
											{editMetrics && (
												<div style={{ fontSize: 12, color: editMetrics.durationOverflow || editMetrics.widthOverflow ? '#d97706' : colors.secondaryText }}>
													{t('job.editMetrics', { duration: editMetrics.durationMs, width: editMetrics.widthUnits, cjk: editMetrics.cjkApprox })}
												</div>
											)}
											<div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'center' }}>
												<label style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 4 }}>
													{t('job.startMs')}
													<button type="button" onClick={() => setEditStartMs((v) => Math.max(0, v - 100))} style={btnStyle()}>-100</button>
													<input
														type="number"
														value={editStartMs}
														onChange={(e) => setEditStartMs(Number(e.target.value))}
														style={{ width: 90, padding: '4px 6px', borderRadius: 4, border: `1px solid ${colors.input.border}`, backgroundColor: colors.input.background, color: colors.input.text }}
													/>
													<button type="button" onClick={() => setEditStartMs((v) => Math.min(editEndMs - 1, v + 100))} style={btnStyle()}>+100</button>
												</label>
												<label style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 4 }}>
													{t('job.endMs')}
													<button type="button" onClick={() => setEditEndMs((v) => Math.max(editStartMs + 1, v - 100))} style={btnStyle()}>-100</button>
													<input
														type="number"
														value={editEndMs}
														onChange={(e) => setEditEndMs(Number(e.target.value))}
														style={{ width: 90, padding: '4px 6px', borderRadius: 4, border: `1px solid ${colors.input.border}`, backgroundColor: colors.input.background, color: colors.input.text }}
													/>
													<button type="button" onClick={() => setEditEndMs((v) => v + 100)} style={btnStyle()}>+100</button>
												</label>
												<label style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 4 }}>
													{t('job.speakerLabel')}
													<input
														type="text"
														placeholder={t('job.speakerPlaceholder')}
														value={editSpeaker}
														onChange={(e) => setEditSpeaker(e.target.value)}
														list={`speakers-list-${job.id}`}
														style={{ width: 130, padding: '4px 6px', borderRadius: 4, border: `1px solid ${colors.input.border}`, backgroundColor: colors.input.background, color: colors.input.text }}
													/>
													<datalist id={`speakers-list-${job.id}`}>
														{speakers.map((sp) => <option key={sp.id} value={sp.label} />)}
													</datalist>
												</label>
											</div>
											<div style={{ display: 'flex', gap: 8 }}>
												<button type="button" disabled={busy} onClick={saveEdit} style={btnStyle(true, busy)}>
													{t('job.saveSegment')}
												</button>
												<button type="button" onClick={() => setEditingId(null)} style={btnStyle()}>
													{t('common.cancel')}
												</button>
											</div>
										</div>
									) : isSplittingThis ? (
										<div style={{ marginTop: 10, padding: 10, borderRadius: 6, backgroundColor: colors.background, border: `1px solid ${colors.border}` }}>
											<div style={{ fontSize: 13, marginBottom: 6 }}>
												{t('job.splitAtChar', { offset: splitCharOffset, total: seg.text.trim().length })}
											</div>
											<input
												type="range"
												min={1}
												max={Math.max(1, seg.text.trim().length - 1)}
												value={splitCharOffset}
												onChange={(e) => setSplitCharOffset(Number(e.target.value))}
												style={{ width: '100%' }}
											/>
											<div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginTop: 6, fontSize: 13 }}>
												<div style={{ padding: 6, borderRadius: 4, backgroundColor: colors.backgroundSecondary }}>
													<strong>{t('job.part1')}</strong> {seg.text.trim().slice(0, splitCharOffset)}
												</div>
												<div style={{ padding: 6, borderRadius: 4, backgroundColor: colors.backgroundSecondary }}>
													<strong>{t('job.part2')}</strong> {seg.text.trim().slice(splitCharOffset)}
												</div>
											</div>
											<div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
												<button type="button" disabled={busy} onClick={confirmSplit} style={btnStyle(true, busy)}>
													{t('job.confirmSplit')}
												</button>
												<button type="button" onClick={() => setSplittingSeg(null)} style={btnStyle()}>
													{t('common.cancel')}
												</button>
											</div>
										</div>
									) : (
										<>
											<div style={{ marginTop: 6, fontSize: 15, lineHeight: 1.5 }}>{seg.text}</div>
											{seg.lines && seg.lines.length > 1 && (
												<div style={{ marginTop: 4, fontSize: 12, color: colors.secondaryText }}>
													{t('job.cueLines', { lines: seg.lines.join(' / ') })}
												</div>
											)}
											{(() => {
												const tr = translationsBySegmentId.get(seg.id)
												const opRunning = Boolean(liveTransOp && !jobTerminal(liveTransOp))
												if (!tr) {
													if (!resolvedActiveLang) return null
													return (
														<div
															style={{
																marginTop: 6,
																padding: '6px 8px',
																borderRadius: 6,
																backgroundColor: colors.background,
																border: `1px dashed ${colors.border}`,
																display: 'flex',
																justifyContent: 'space-between',
																alignItems: 'center',
																gap: 8,
															}}>
															<span style={{ fontSize: 13, color: colors.button.danger }}>
																<strong style={{ fontSize: 11, marginRight: 6 }}>[{resolvedActiveLang}]</strong>
																{t('job.statusMissingBadge')}
															</span>
															{editable && (
																<button
																	type="button"
																	disabled={busy || opRunning}
																	onClick={() => void submitRetranslate({ lang: resolvedActiveLang, segmentIds: [seg.id] })}
																	style={{ ...btnStyle(true, busy || opRunning), padding: '2px 8px', fontSize: 11 }}>
																	{t('job.translateSeg')}
																</button>
															)}
														</div>
													)
												}
												if (editingTranslationId === tr.id) {
													return (
														<div style={{ marginTop: 6, display: 'flex', gap: 6, alignItems: 'center' }}>
															<input
																type="text"
																value={editTranslationText}
																onChange={(e) => setEditTranslationText(e.target.value)}
																style={{
																	flex: 1,
																	padding: '5px 8px',
																	borderRadius: 6,
																	border: `1px solid ${colors.input.border}`,
																	backgroundColor: colors.input.background,
																	color: colors.input.text,
																	fontSize: 13,
																}}
															/>
															<button type="button" disabled={busy} onClick={() => void handleSaveTranslationEdit()} style={btnStyle(true, busy)}>{t('common.save')}</button>
															<button
																type="button"
																onClick={() => {
																	setEditingTranslationId(null)
																	setEditingTranslationVer(null)
																}}
																style={btnStyle()}>
																{t('common.cancel')}
															</button>
														</div>
													)
												}
												const isStale = tr.status === 'STALE'
												const isUnverified = tr.status === 'UNVERIFIED'
												const isFailed = tr.status === 'FAILED'
												const textColor =
													tr.status === 'DONE'
														? colors.button.primary
														: isStale || isUnverified
															? '#d97706'
															: colors.button.danger
												return (
													<div style={{ marginTop: 6, padding: '6px 8px', borderRadius: 6, backgroundColor: colors.background, border: `1px solid ${colors.border}`, display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
														<div style={{ fontSize: 14, color: textColor }}>
															<span style={{ fontSize: 11, fontWeight: 600, marginRight: 6 }}>[{tr.target_lang}]</span>
															{isStale && (
																<span style={{ marginRight: 6, fontSize: 11, padding: '1px 6px', borderRadius: 999, backgroundColor: 'rgba(245, 158, 11, 0.16)', fontWeight: 600 }}>
																	{t('job.statusStaleBadge')}
																</span>
															)}
															{isUnverified && (
																<span style={{ marginRight: 6, fontSize: 11, padding: '1px 6px', borderRadius: 999, backgroundColor: 'rgba(245, 158, 11, 0.16)', fontWeight: 600 }}>
																	{t('job.statusUnverifiedBadge')}
																</span>
															)}
															{isFailed ? (tr.error_message || t('job.translationFailedStatus')) : tr.translated_text}
															{tr.violation_count > 0 && (
																<span style={{ marginLeft: 8, fontSize: 11, color: '#d97706' }}>
																	{t('job.violationCount', { count: tr.violation_count })}
																</span>
															)}
														</div>
														{editable && (
															<div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
																{(isStale || isUnverified) && tr.translated_text.trim() && (
																	<button
																		type="button"
																		disabled={busy}
																		onClick={() => void handleSaveTranslationEdit(tr.id, tr.translated_text, tr.version ?? null)}
																		style={{ ...btnStyle(false, busy), padding: '2px 8px', fontSize: 11 }}>
																		{t('job.confirmTranslation')}
																	</button>
																)}
																{!isFailed && (
																	<button
																		type="button"
																		disabled={busy}
																		onClick={() => {
																			setEditingTranslationId(tr.id)
																			setEditingTranslationVer(tr.version ?? null)
																			setEditTranslationText(tr.translated_text)
																		}}
																		style={{ ...btnStyle(false, busy), padding: '2px 8px', fontSize: 11 }}>
																		{t('job.editTranslation')}
																	</button>
																)}
																<button
																	type="button"
																	disabled={busy || opRunning}
																	onClick={() =>
																		void submitRetranslate({
																			lang: tr.target_lang,
																			segmentIds: [seg.id],
																			force: tr.status === 'DONE' ? true : forceRetranslate,
																		})
																	}
																	style={{ ...btnStyle(isStale || isFailed, busy || opRunning), padding: '2px 8px', fontSize: 11 }}>
																	{t('job.retranslateSeg')}
																</button>
															</div>
														)}
													</div>
												)
											})()}
											{seg.words.length > 0 && (
												<details style={{ marginTop: 6 }}>
													<summary style={{ cursor: 'pointer', fontSize: 12, color: colors.secondaryText }}>
														{t('job.wordTimestamps', { count: seg.words.length })}
													</summary>
													<div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 6 }}>
														{seg.words.map((w, wi) => (
															<span
																key={wi}
																style={{
																	fontSize: 11,
																	padding: '2px 6px',
																	borderRadius: 4,
																	backgroundColor: colors.background,
																	border: `1px solid ${colors.border}`,
																}}>
																{w.text.trim()} <small style={{ color: colors.secondaryText }}>{formatTimestampMs(w.start_ms)}</small>
															</span>
														))}
													</div>
												</details>
											)}
										</>
									)}
								</div>
							)
						})}
					</div>
				)}
			</div>

			<LegalFooter theme={colors} />
		</div>
	)
}
