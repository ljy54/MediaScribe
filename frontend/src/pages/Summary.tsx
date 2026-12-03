import React, { useState, useCallback, useEffect, useRef } from 'react'
import { Link, useLocation, useParams, useNavigate } from 'react-router-dom'
import { useLocale } from '../contexts/LocaleContext'
import { apiFetch, apiUrl } from '../utils/api'
import TurndownService from 'turndown'
import ThemeToggle from '../components/ThemeToggle'
import Spinner from '../components/Spinner'
import { stageText } from '../utils/processingStage'
import { formatMeetingDateTime } from '../utils/datetime'
import { useTheme } from '../contexts/ThemeContext'
import { lightTheme, darkTheme, AppTheme } from '../styles/theme'
import FeedbackComponent from '../components/FeedbackComponent'
import { CopyTextIcon, CopyMarkdownIcon, EditIcon, TrashIcon, SpeakersIcon, CloseIcon, DownloadIcon } from '../components/Icons'
import { removeMeeting } from '../utils/history'
import FavoriteButton from '../components/FavoriteButton'
import TagsManager from '../components/TagsManager'
import { isFavorite as checkFavorite, toggleFavorite, getMeetingTagIds, toggleMeetingTag } from '../utils/tags'
import SummaryLengthSelector from '../components/SummaryLengthSelector'
import LanguageSelector from '../components/LanguageSelector'
import { useMeetingSummary } from '../hooks/useMeetingSummary'
import TimedTranscript from '../components/TimedTranscript'
import OnDeviceStats from '../components/OnDeviceStats'
import { MarkdownView, renderMarkdown } from '../components/MarkdownView'
import StorageBadge from '../components/StorageBadge'
import LocalActivityBadge from '../components/LocalActivityBadge'
import LocalSummaryProgress from '../components/LocalSummaryProgress'
import { useLocalSummary } from '../ondevice/summary/useLocalSummary'
import { useSummaryResume } from '../ondevice/summary/useSummaryResume'
import { isLocalMode } from '../local/mode'
import { storageOf, getHistory } from '../utils/history'
import { localSummaryView } from '../utils/localSummaryView'
import { downloadMeetingMarkdown } from '../local/export'
import WorkspaceShares from '../components/WorkspaceShares'
import { useActiveWorkspace } from '../contexts/WorkspaceContext'
import KeepLocalPopover from '../components/KeepLocalPopover'
import TombstoneNotice from '../components/TombstoneNotice'
import LegalFooter from '../components/LegalFooter'
import { publishMeeting, unpublishMeeting } from '../local/publish'
import { getLocalMeeting, type LocalMeeting } from '../local/store'
import { useSummaryLanguage, SummaryLanguageState } from '../contexts/SummaryLanguageContext'
import { SummaryLength } from '../contexts/SummaryLengthContext'

const turndown = new TurndownService({ headingStyle: 'atx', hr: '---', bulletListMarker: '-' })
// Strip span tags (browsers add them while editing) but keep their text content
turndown.addRule('spans', { filter: 'span', replacement: (content) => content })

export default function Summary() {
	const { locale, t } = useLocale()
	const { mid } = useParams<{ mid: string }>()
	const navigate = useNavigate()
	const { hash } = useLocation()
	const { account, team, canEdit } = useActiveWorkspace()
	const accountId = account.id
	const { theme } = useTheme()
	const currentThemeColors: AppTheme = theme === 'light' ? lightTheme : darkTheme
	const isDark = theme !== 'light'
	const { languageState, setLanguageState } = useSummaryLanguage()

	const meeting = useMeetingSummary({ accountId, teamId: team.id, mid, languageState, setLanguageState })
	const {
		transcript,
		jobId,
		summaryMarkdown,
		isLoading,
		isProcessing,
		error,
		meetingTitle,
		meetingStartedAt,
		context,
		currentMeetingLength,
		submittedFeedback,
		isRegenerating,
		canRediarize,
		diarizationAttempted,
		speakerCount,
		clientStats,
		processingStage,
		processingTotal,
		handleRediarize,
		handleTranslate,
		handleFeedbackToggle,
		handleSuggestionSubmit,
		handleRegenerate,
		handleSummaryUpdate,
		handleTitleUpdate,
	} = meeting

	// For a local meeting this *is* the summary; there is no other one.
	//
	// `onSaved` is what puts it on screen. The run writes to IndexedDB, and
	// the hook that reads IndexedDB had no reason to read it again — so a
	// finished run left the page saying "No summary is available for this
	// meeting" until it was reloaded.
	const localSummary = useLocalSummary(accountId, mid, { onSaved: meeting.applyLocalMeeting })

	const [editedContext, setEditedContext] = useState<string | null>(null)
	const [isTranscriptVisible, setIsTranscriptVisible] = useState(false)
	const [copyStatus, setCopyStatus] = useState<'idle' | 'copied' | 'copied_md'>('idle')
	const copyTimeoutRef = useRef<NodeJS.Timeout | null>(null)
	const [transcriptCopied, setTranscriptCopied] = useState(false)
	// Component state only: dismissing hides the hint for this visit and it
	// reappears next time the meeting is opened, as requested.
	const [speakerHintDismissed, setSpeakerHintDismissed] = useState(false)
	const transcriptCopyTimerRef = useRef<NodeJS.Timeout | null>(null)
	const [, setFavTagTick] = useState(0)
	const refreshFavTags = useCallback(() => setFavTagTick((t) => t + 1), [])

	// Rich-text inline editor state
	const titleRef = useRef<HTMLHeadingElement>(null)
	const editorRef = useRef<HTMLDivElement>(null)
	const [isEditing, setIsEditing] = useState(false)
	const isEditingRef = useRef(false) // sync ref for effects/callbacks
	const cancelClickedRef = useRef(false)

	useEffect(() => {
		if (context !== null && editedContext === null) setEditedContext(context)
	}, [context, editedContext])

	useEffect(() => {
		return () => {
			if (copyTimeoutRef.current) clearTimeout(copyTimeoutRef.current)
		}
	}, [])

	// Set editor innerHTML and strip the first element's top margin so it aligns with the buttons
	const setEditorHtml = useCallback((md: string) => {
		if (!editorRef.current) return
		editorRef.current.innerHTML = renderMarkdown(md || '')
		const first = editorRef.current.firstElementChild as HTMLElement | null
		if (first) first.style.marginTop = '0'
	}, [])

	// Sync markdown → HTML into the editor div whenever it changes, but never while the user is editing.
	// version is on screen: coming back to the Claude tab remounts an empty div,
	// and without a re-run the summary would simply not be there.
	useEffect(() => {
		if (!editorRef.current || isEditingRef.current) return
		setEditorHtml(summaryMarkdown || '')
	}, [summaryMarkdown, setEditorHtml])

	// Sync title text into the h1 whenever meetingTitle changes, but never while editing
	useEffect(() => {
		if (!titleRef.current || isEditingRef.current) return
		titleRef.current.innerText = meetingTitle || ''
	}, [meetingTitle])

	const enterEditMode = useCallback((e?: React.MouseEvent) => {
		if (isEditingRef.current) return

		// Capture exact click coordinates before React re-renders (double-click selects a word — we don't want that)
		const clickX = e?.clientX
		const clickY = e?.clientY

		isEditingRef.current = true
		setIsEditing(true)

		setTimeout(() => {
			if (!editorRef.current) return
			editorRef.current.focus({ preventScroll: true })

			// Place cursor at the exact pixel position of the click, not at a word boundary
			const sel = window.getSelection()
			sel?.removeAllRanges()
			if (clickX !== undefined && clickY !== undefined) {
				let range: Range | null = null
				if (document.caretRangeFromPoint) {
					range = document.caretRangeFromPoint(clickX, clickY)
				} else if ('caretPositionFromPoint' in document) {
					// Firefox-only API not yet in TypeScript's DOM types
					type DocWithCaret = Document & { caretPositionFromPoint(x: number, y: number): { offsetNode: Node; offset: number } | null }
					const pos = (document as DocWithCaret).caretPositionFromPoint(clickX, clickY)
					if (pos) {
						range = document.createRange()
						range.setStart(pos.offsetNode, pos.offset)
						range.collapse(true)
					}
				}
				if (range) sel?.addRange(range)
			}
		}, 0)
	}, [])

	const doSave = useCallback(async () => {
		if (!editorRef.current) return
		isEditingRef.current = false
		cancelClickedRef.current = false
		setIsEditing(false)

		const html = editorRef.current.innerHTML
		const md = turndown.turndown(html).trim()
		if (md !== (summaryMarkdown || '').trim()) {
			await handleSummaryUpdate(md)
		}

		const newTitle = titleRef.current?.innerText?.trim() || ''
		if (newTitle && newTitle !== meetingTitle) {
			await handleTitleUpdate(newTitle)
		}
	}, [summaryMarkdown, handleSummaryUpdate, meetingTitle, handleTitleUpdate])

	const doCancel = useCallback(() => {
		if (!editorRef.current) return
		isEditingRef.current = false
		cancelClickedRef.current = false
		setIsEditing(false)
		setEditorHtml(summaryMarkdown || '')
		editorRef.current.blur()
		if (titleRef.current) titleRef.current.innerText = meetingTitle || ''
	}, [summaryMarkdown, setEditorHtml, meetingTitle])

	// Save when focus leaves the entire editable area (title + body)
	const handleContainerBlur = useCallback(
		(e: React.FocusEvent) => {
			if (cancelClickedRef.current) return
			if (e.currentTarget.contains(e.relatedTarget as Node)) return
			doSave()
		},
		[doSave],
	)

	/**
	 * Summarize this meeting again with something changed.
	 *
	 * Length, language and context are one operation, not three: each is a
	 * field on the record the prompt is built from, so writing the new value
	 * and running the summariser again is all any of them is. `buildSummaryPrompt`
	 * reads the language straight off the stored meeting, which is why
	 * translating is nothing more than this.
	 *
	 * It exists because a local meeting has no server row: `/regenerate` and
	 * `/translate` both need one, so the length selector silently 404'd on a
	 * local meeting and the language selector was replaced by the words
	 * "Translation is cloud-only" — which was only ever true of the *route*,
	 * never of the model, and the model is sitting in this tab.
	 */
	const rerunLocally = useCallback(
		async (patch: Partial<LocalMeeting>, nextLength?: SummaryLength) => {
			if (!mid) return
			await meeting.updateLocalMeeting(patch)
			// Asked for, so it starts the attempt count over: a meeting that
			// had used up its automatic retries must still re-run when the
			// reader changes the length or the context.
			localSummary.generate(nextLength ?? currentMeetingLength, { manual: true })
		},
		[mid, meeting, localSummary, currentMeetingLength],
	)

	const handleContextUpdateConfirm = () => {
		if (editedContext === context) return
		if (isLocal) {
			void rerunLocally({ context: editedContext ?? null })
			return
		}
		handleRegenerate({ newContext: editedContext })
	}

	const handleCopy = async (format: 'text' | 'markdown') => {
		if (!meetingTitle || !summaryMarkdown) return
		const formattedDate = formatMeetingDateTime(meetingStartedAt) || ''
		let textToCopy = ''
		if (format === 'markdown') {
			textToCopy = `# ${meetingTitle}\n\n*${formattedDate}*\n\n---\n\n${summaryMarkdown}`
		} else {
			const plain = summaryMarkdown
				.replace(/^---\s*$/gm, '')
				.replace(/#{1,6}\s/g, '')
				.replace(/\*\*(.*?)\*\*/g, '$1')
				.replace(/_(.*?)_/g, '$1')
				.replace(/-\s/g, '• ')
				.replace(/\[(.*?)\]\(.*?\)/g, '$1')
				.trim()
			textToCopy = `${meetingTitle}\n${formattedDate}\n\n${plain}`
		}
		try {
			await navigator.clipboard.writeText(textToCopy)
			setCopyStatus(format === 'markdown' ? 'copied_md' : 'copied')
			if (copyTimeoutRef.current) clearTimeout(copyTimeoutRef.current)
			copyTimeoutRef.current = setTimeout(() => setCopyStatus('idle'), 5000)
		} catch {
			alert(t('summary.copyClipboardError'))
		}
	}

	const handleLanguageChange = async (update: Partial<SummaryLanguageState>) => {
		if (!mid) return
		const newState = { ...languageState, ...update }
		setLanguageState(newState)
		if (isLocal) {
			// Not a translation of the summary but a fresh one written in the
			// target language — which is also exactly what the server does.
			await rerunLocally({
				summary_language_mode: newState.mode,
				summary_custom_language: newState.mode === 'custom' ? newState.lastCustomLanguage : null,
			})
			return
		}
		// Only 'custom' names a language; 'auto' and 'english' are modes the
		// server resolves ('auto' from the transcript's own language).
		await handleTranslate(newState.mode, newState.mode === 'custom' ? newState.lastCustomLanguage : null)
	}

	const handleDelete = async () => {
		if (!mid) return
		if (!window.confirm(t('summary.deleteConfirm'))) return
		try {
			if (meeting.isLocal) {
				await unpublishMeeting(accountId, mid)
				await meeting.removeLocalMeeting()
			} else {
				const response = await apiFetch(apiUrl(`/api/meetings/${mid}`, team.id), {
					method: 'DELETE',
					headers: { 'X-Expected-Account-ID': accountId },
				})
				if (!response.ok) throw new Error(t('summary.deleteWorkspaceError'))
			}
			removeMeeting(accountId, mid)
			navigate('/record')
		} catch (failure) {
			alert(failure instanceof Error ? failure.message : t('summary.deleteError'))
		}
	}

	const formattedDate = formatMeetingDateTime(meetingStartedAt, locale)
	const contextHasChanged = editedContext !== null && context !== null && editedContext !== context
	const hasSummary = !!summaryMarkdown
	useEffect(() => {
		if (isLoading || !['#meeting-summary', '#meeting-transcript'].includes(hash)) return
		if (hash === '#meeting-transcript' && transcript && !isTranscriptVisible) {
			setIsTranscriptVisible(true)
			return
		}
		const frame = requestAnimationFrame(() => document.getElementById(hash.slice(1))?.scrollIntoView({ block: 'start' }))
		return () => cancelAnimationFrame(frame)
	}, [hash, hasSummary, isLoading, isTranscriptVisible, transcript])
	const displayLoading = isLoading
	// `isRegenerating` only covers the request itself; the work continues while
	// `isProcessing` polls, so the indicator has to key off both.
	/**
	 * A local re-run is a regeneration; it just happens on the GPU in this tab
	 * instead of on the server. Folded in here so the stale summary dims, the
	 * selectors lock, and the banner appears exactly as they do for a cloud
	 * meeting — rather than the only sign being the dial in the top bar.
	 */
	const regenerating = isRegenerating || (meeting.isLocal && localSummary.busy)
	const busy = isProcessing || regenerating

	// Which progress surfaces are on screen. Four flags with non-obvious
	// interactions, so they live in one tested function; see the file.
	const {
		showPanel: showLocalPanel,
		showStreaming,
		dimStale: dimStaleSummary,
		showRegeneratingBanner,
		showProcessingMessage,
	} = localSummaryView({
		isLocal: meeting.isLocal,
		hasTranscript: !!transcript,
		hasSummary: !!summaryMarkdown,
		phase: localSummary.state.phase,
		streamingLength: localSummary.state.streaming.length,
		localBusy: localSummary.busy,
		serverBusy: isProcessing || isRegenerating,
	})
	// Whether this meeting already carries speaker labels.
	const isDiarized = /^Speaker \d+:/m.test(transcript || '')
	// Offer the re-run only for meetings that predate the feature. Inferring
	// this from "the transcript has no Speaker labels" was wrong: a silent
	// recording has an empty transcript and no labels either, so brand-new
	// meetings were being offered a pointless re-run.
	const offerSpeakerHint = canRediarize && !diarizationAttempted && !isDiarized
	// Names the stage and its position, e.g. "Step 2 of 3 · Identifying speakers".
	// On the device there are no server stages to count; the summariser's own
	// status line is both more specific and more current.
	const stageLabel = meeting.isLocal
		? (localSummary.state.statusText ?? t('summary.summarizingOnDevice'))
		: stageText(processingStage, processingTotal, t('summary.processingSummary'), locale)

	// Where this meeting is stored, for the badge and for the actions that
	// only make sense on one side (translate, find speakers, feedback).
	const isLocal = meeting.isLocal
	const editable = canEdit || isLocal
	const storage = isLocal ? 'local' : storageOf(getHistory(accountId).find((m) => m.id === mid) ?? {})
	// Cloud badges stay quiet until the user has met Local mode at all.
	const badgeLoud = isLocalMode() || isLocal

	// A local meeting that has a transcript but no summary is waiting for the
	// model. Run it without being asked: the user already chose Local mode,
	// and a page that just sits there looks broken.
	//
	// The question "is a summary still owed" is asked of the stored record,
	// not of this page's state, which is what makes it survive the tab being
	// closed mid-run — see `useSummaryResume`.
	const startLocalSummary = useCallback(() => localSummary.generate(currentMeetingLength), [localSummary, currentMeetingLength])
	/** Waiting on the one graphics card — this meeting's, or another's. */
	const summariserBusyElsewhere = localSummary.runningElsewhere || !!localSummary.state.blockedBy
	useSummaryResume({
		accountId,
		meetingId: mid,
		record: meeting.localMeeting ?? null,
		busy: localSummary.busy,
		// Only this tab's own "busy with another meeting", not the
		// graphics card being busy generally: waiting for the card is
		// exactly the case this hook is meant to keep re-checking, and
		// `generate` refuses harmlessly until it is free.
		blocked: localSummary.runningElsewhere,
		failed: localSummary.state.phase === 'error',
		start: startLocalSummary,
		onRecord: meeting.applyLocalMeeting,
	})

	/**
	 * The last attempt's error, as the *record* remembers it.
	 *
	 * `localSummary.state.error` only covers a run this page watched. A run
	 * that failed in a tab since closed left the meeting summary-less with no
	 * word of why, and after the attempt cap nothing would try again either —
	 * an idle card offering "Generate summary" as if nothing had happened.
	 */
	const storedSummaryError =
		isLocal && !summaryMarkdown && !localSummary.busy && localSummary.state.phase !== 'error'
			? (meeting.localMeeting?.summary_run?.status === 'failed' ? meeting.localMeeting.summary_run.error : null)
			: null

	// ── Sharing ──────────────────────────────────────────────────────────
	const [showLocalStorage, setShowLocalStorage] = useState(false)
	const [shareRevision, setShareRevision] = useState(0)
	const sharingTeam = meeting.localMeeting?.published_team_id
		? account.teams.find(item => item.id === meeting.localMeeting?.published_team_id)
		: team
	const canShare = sharingTeam && ['OWNER', 'ADMIN', 'EDITOR'].includes(sharingTeam.role)

	/** The meeting as a portable record, for saving or exporting. */
	const asRecord = useCallback(
		(): LocalMeeting => ({
			id: mid ?? 'meeting',
			title: meetingTitle ?? 'Meeting',
			started_at: meetingStartedAt || new Date().toISOString(),
			transcript: transcript ?? '',
			segments: [],
			summary_markdown: summaryMarkdown,
			context: context ?? null,
			summary_length: currentMeetingLength,
			summary_language_mode: 'auto',
			summary_custom_language: null,
			timezone: null,
			duration_seconds: null,
			word_count: null,
			speaker_count: speakerCount,
			client_stats: clientStats,
			updated_at: new Date().toISOString(),
			unfinished: false,
		}),
		[mid, meetingTitle, meetingStartedAt, transcript, summaryMarkdown, context, currentMeetingLength, speakerCount, clientStats],
	)

	/**
	 * Save the meeting as a file. Offered for cloud meetings too — the fact
	 * that the server has a copy is not a reason to make someone copy-paste
	 * their own notes into a document.
	 */
	const handleDownload = useCallback(() => {
		downloadMeetingMarkdown(meeting.localMeeting ?? asRecord())
	}, [meeting.localMeeting, asRecord])

	const handleKeepLocal = useCallback(async () => {
		if (!mid) return
		if (isLocal) {
			const updated = await unpublishMeeting(accountId, mid)
			if (updated) meeting.applyLocalMeeting(updated)
			setShareRevision(revision => revision + 1)
			return
		}
		await meeting.makePrivate()
	}, [accountId, mid, isLocal, meeting])


	const copyButtonStyle: React.CSSProperties = {
		padding: '7px 9px',
		border: 'none',
		backgroundColor: 'transparent',
		color: currentThemeColors.secondaryText,
		cursor: 'pointer',
		lineHeight: 1,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		transition: 'background-color 0.2s ease',
	}

	// 800px is a comfortable reading column for one summary, but two of them
	// side by side do not fit in it — the comparison grid would silently
	// collapse back to a single column, making that view indistinguishable
	// from the single-run one. So the page widens for that view alone, and
	// only as far as the viewport allows.
	return (
		<div
			className="page-container"
			style={{
				maxWidth: 800,
				margin: '0 auto',
				padding: '12px 24px 24px',
				color: currentThemeColors.text,
				transition: 'max-width 0.2s ease',
			}}>
			{/* Top nav. Six button groups at their widest, so it wraps: Back
			    keeps the first line and the toolbar drops beneath it, rather
			    than the row sliding off the side of a phone. */}
			<div
				style={{
					display: 'flex',
					flexWrap: 'wrap',
					justifyContent: 'space-between',
					alignItems: 'center',
					columnGap: '10px',
					rowGap: '8px',
					marginBottom: '12px',
				}}>
				<div style={{ display: 'flex', alignItems: 'center', gap: '10px', minWidth: 0 }}>
					<button
						onClick={() => navigate('/record')}
						style={{
							background: 'none',
							border: 'none',
							cursor: 'pointer',
							color: currentThemeColors.secondaryText,
							fontSize: '15px',
							fontFamily: 'inherit',
							padding: 0,
						}}>
						{t('common.back')}
					</button>
					{/* Removed meetings retain their storage marker. Sharing *is*
					*/}
					{meeting.tombstone && <StorageBadge storage={storage} theme={currentThemeColors} loud={badgeLoud} gone />}
				</div>
				<div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', alignItems: 'center', justifyContent: 'flex-end' }}>
					<LocalActivityBadge theme={currentThemeColors} />
					{/* Copy, edit, delete, tags and favourites all act on the real
					    summary, so they only belong on the Claude tab — offering
					    "edit" while an on-device run is on screen would imply the
					    run is editable, and "copy" would quietly copy the other one. */}
					{hasSummary && !isProcessing && (
						<>
							{(isLocal ? meeting.publishedLocally : canEdit) && (
								<div style={{ position: 'relative' }}>
									<button type="button" onClick={() => setShowLocalStorage(open => !open)} style={copyButtonStyle}>{t('summary.keepLocal')}</button>
									{showLocalStorage && <KeepLocalPopover
										theme={currentThemeColors}
										isLocal={isLocal}
										isShared={meeting.publishedLocally || !isLocal}
										onKeepLocal={handleKeepLocal}
										onClose={() => setShowLocalStorage(false)}
									/>}
								</div>
							)}

							{copyStatus !== 'idle' && <span style={{ color: currentThemeColors.secondaryText, fontSize: '13px', opacity: 0.7 }}>{t('common.copied')}</span>}
							<div
								style={{
									display: 'flex',
									borderRadius: '6px',
									overflow: 'hidden',
									border: `1px solid ${currentThemeColors.border}`,
									backgroundColor: currentThemeColors.backgroundSecondary,
								}}>
								<button
									onClick={() => handleCopy('text')}
									style={copyButtonStyle}
									title={t('summary.copyTextTitle')}
									onMouseEnter={(e) => (e.currentTarget.style.backgroundColor = currentThemeColors.background)}
									onMouseLeave={(e) => (e.currentTarget.style.backgroundColor = 'transparent')}>
									<CopyTextIcon />
								</button>
								<div style={{ width: '1px', backgroundColor: currentThemeColors.border }} />
								<button
									onClick={() => handleCopy('markdown')}
									style={copyButtonStyle}
									title={t('summary.copyMdTitle')}
									onMouseEnter={(e) => (e.currentTarget.style.backgroundColor = currentThemeColors.background)}
									onMouseLeave={(e) => (e.currentTarget.style.backgroundColor = 'transparent')}>
									<CopyMarkdownIcon />
								</button>
								<div style={{ width: '1px', backgroundColor: currentThemeColors.border }} />
								<button
									onClick={handleDownload}
									style={copyButtonStyle}
									title={t('summary.downloadMdTitle')}
									onMouseEnter={(e) => (e.currentTarget.style.backgroundColor = currentThemeColors.background)}
									onMouseLeave={(e) => (e.currentTarget.style.backgroundColor = 'transparent')}>
									<DownloadIcon />
								</button>
							</div>
							{editable && <div
								style={{
									display: 'flex',
									borderRadius: '6px',
									overflow: 'hidden',
									border: `1px solid ${currentThemeColors.border}`,
									backgroundColor: currentThemeColors.backgroundSecondary,
								}}>
								<button
									onClick={() => enterEditMode()}
									title={t('summary.editTitle')}
									style={copyButtonStyle}
									onMouseEnter={(e) => (e.currentTarget.style.backgroundColor = currentThemeColors.background)}
									onMouseLeave={(e) => (e.currentTarget.style.backgroundColor = 'transparent')}>
									<EditIcon />
								</button>
								<div style={{ width: '1px', backgroundColor: currentThemeColors.border }} />
								<button
									onClick={handleDelete}
									title={t('summary.deleteTitle')}
									style={copyButtonStyle}
									onMouseEnter={(e) => (e.currentTarget.style.backgroundColor = currentThemeColors.background)}
									onMouseLeave={(e) => (e.currentTarget.style.backgroundColor = 'transparent')}>
									<TrashIcon />
								</button>
							</div>}
							{mid && (
								<>
									<TagsManager
										selectedTagIds={getMeetingTagIds(mid)}
										onToggleTag={(tagId) => {
											toggleMeetingTag(mid, tagId)
											refreshFavTags()
										}}
										onTagsChanged={refreshFavTags}
										theme={currentThemeColors}
									/>
									<FavoriteButton
										isFavorite={checkFavorite(mid)}
										onToggle={() => {
											toggleFavorite(mid)
											refreshFavTags()
										}}
										theme={currentThemeColors}
									/>
								</>
							)}
						</>
					)}
					<ThemeToggle />
				</div>
			</div>

			{meeting.tombstone && (
				<TombstoneNotice
					theme={currentThemeColors}
					tombstone={meeting.tombstone}
					recovered={meeting.recoveredCopy}
					onBack={() => navigate('/record')}
					onOpenCopy={() => window.location.reload()}
				/>
			)}

			{mid && canEdit && !isLocal && !isProcessing && !meeting.tombstone && (hasSummary || transcript) &&
				<p><Link to={`/knowledge?view=actions&${jobId ? `job_id=${jobId}` : `meeting_id=${mid}`}`}>{t('summary.extractActions')}</Link></p>}
			{mid && canShare && sharingTeam && hasSummary && !isProcessing && !meeting.tombstone && (
				<WorkspaceShares
					key={`${sharingTeam.id}:${mid}:${shareRevision}`}
					id={mid}
					kind="meeting"
					teamId={sharingTeam.id}
					workspaceName={sharingTeam.name}
					prepare={isLocal ? async () => {
						await publishMeeting(accountId, sharingTeam.id, mid, null)
						const updated = await getLocalMeeting(accountId, mid)
						if (updated) meeting.applyLocalMeeting(updated)
					} : undefined}
				/>
			)}

			{/* Settings card */}
			{editable && !meeting.tombstone && (hasSummary || isProcessing) && (
				<div
					style={{
						padding: '10px 12px',
						borderRadius: '12px',
						border: `1px solid ${currentThemeColors.border}`,
						marginBottom: '12px',
					}}>
					<div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
						<div style={{ display: 'flex', flexDirection: 'row', gap: '10px', justifyContent: 'space-between', alignItems: 'center' }}>
							<SummaryLengthSelector
								value={currentMeetingLength}
								disabled={regenerating || isProcessing}
								onSelect={(l: SummaryLength) => (isLocal ? void rerunLocally({ summary_length: l }, l) : handleRegenerate({ newLength: l }))}
							/>
							<LanguageSelector disabled={regenerating || isProcessing} onSelectionChange={handleLanguageChange} />
						</div>
						<div>
							<textarea
								id="context-editor"
								value={editedContext ?? ''}
								onChange={(e) => setEditedContext(e.target.value)}
								placeholder={t('summary.contextPlaceholder')}
								disabled={regenerating || isProcessing}
								style={{
									width: '100%',
									minHeight: '36px',
									padding: '7px 10px',
									borderRadius: '6px',
									border: `1px solid ${currentThemeColors.input.border}`,
									backgroundColor: currentThemeColors.input.background,
									color: currentThemeColors.input.text,
									fontSize: '15px',
									fontFamily: 'inherit',
									resize: 'vertical',
									boxSizing: 'border-box',
									opacity: regenerating || isProcessing ? 0.7 : 1,
								}}
							/>
							{contextHasChanged && (
								<button
									onClick={handleContextUpdateConfirm}
									disabled={regenerating || isProcessing}
									style={{
										marginTop: '6px',
										padding: '8px 14px',
										border: 'none',
										borderRadius: '6px',
										backgroundColor: currentThemeColors.button.primary,
										color: currentThemeColors.button.primaryText,
										fontSize: '15px',
										fontWeight: '500',
										cursor: regenerating || isProcessing ? 'not-allowed' : 'pointer',
										opacity: regenerating || isProcessing ? 0.6 : 1,
										transition: 'all 0.2s ease',
									}}>
									{t('summary.applyRegenerate')}
								</button>
							)}
						</div>
					</div>
				</div>
			)}

			{/* Offer diarization only where it can actually run: audio still on
			    disk, and no speaker labels yet (i.e. recorded before the feature). */}
			{editable && offerSpeakerHint && !speakerHintDismissed && !busy && (
				<div
					style={{
						display: 'flex',
						alignItems: 'center',
						gap: '12px',
						margin: '0 0 12px',
						padding: '10px 12px',
						borderRadius: '10px',
						backgroundColor: isDark ? 'rgba(245, 158, 11, 0.10)' : '#fffbeb',
						border: `1px solid ${isDark ? 'rgba(245, 158, 11, 0.35)' : '#fde68a'}`,
						color: currentThemeColors.text,
						fontSize: '13px',
						lineHeight: 1.45,
					}}>
					<span aria-hidden style={{ display: 'flex', color: '#f59e0b', flexShrink: 0 }}>
						<SpeakersIcon size={18} />
					</span>
					<span style={{ flex: 1, minWidth: 0 }}>
						<strong>{t('summary.speakerHintNew')}</strong> {t('summary.speakerHintBody')}
					</span>
					<button
						onClick={handleRediarize}
						style={{
							display: 'flex',
							alignItems: 'center',
							gap: '5px',
							padding: '5px 10px',
							border: 'none',
							borderRadius: '6px',
							// Amber, matching the banner rather than the app's green primary.
							backgroundColor: '#f59e0b',
							color: '#ffffff',
							fontSize: '13px',
							fontWeight: '500',
							fontFamily: 'inherit',
							cursor: 'pointer',
							whiteSpace: 'nowrap',
							transition: 'all 0.2s ease',
						}}>
						<SpeakersIcon size={13} />
						{t('summary.findSpeakers')}
					</button>
					<button
						onClick={() => setSpeakerHintDismissed(true)}
						aria-label={t('summary.dismiss')}
						title={t('summary.dismiss')}
						style={{
							display: 'flex',
							alignItems: 'center',
							padding: '4px',
							border: 'none',
							backgroundColor: 'transparent',
							color: currentThemeColors.secondaryText,
							lineHeight: 1,
							cursor: 'pointer',
							fontFamily: 'inherit',
						}}>
						<CloseIcon size={15} />
					</button>
				</div>
			)}

			{showRegeneratingBanner && (
				<div
					style={{
						display: 'flex',
						alignItems: 'center',
						gap: '8px',
						margin: '0 0 10px',
						padding: '8px 12px',
						borderRadius: '8px',
						backgroundColor: currentThemeColors.backgroundSecondary,
						border: `1px solid ${currentThemeColors.border}`,
						color: currentThemeColors.secondaryText,
						fontSize: '14px',
					}}>
					<Spinner label={stageLabel} />
					{stageLabel}
				</div>
			)}

			{showLocalPanel && (
				<LocalSummaryProgress
					theme={currentThemeColors}
					state={localSummary.state}
					busy={localSummary.busy}
					webgpuAvailable={localSummary.webgpuAvailable}
					onGenerate={() => localSummary.generate(currentMeetingLength, { manual: true })}
					onCancel={localSummary.cancel}
					blocked={summariserBusyElsewhere}
					storedError={storedSummaryError}
				/>
			)}

			{showStreaming && (
				<div
					style={{
						marginBottom: '12px',
						padding: '16px 20px',
						borderRadius: '12px',
						border: `1px dashed ${currentThemeColors.border}`,
						backgroundColor: currentThemeColors.background,
					}}>
					<div style={{ margin: '0 0 10px', fontSize: '13px', fontWeight: 600, color: currentThemeColors.secondaryText, letterSpacing: '0.04em' }}>
						{t('summary.writingOnDevice')}
					</div>
					<MarkdownView markdown={localSummary.state.streaming} theme={currentThemeColors} />
				</div>
			)}

			{/* Summary */}
			{displayLoading ? (
				<p style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
					<Spinner label={t('summary.loadingAria')} />
					{t('summary.loading')}
				</p>
			) : error ? (
				<p style={{ color: currentThemeColors.button.danger }}>{t('common.errorPrefix', { message: error })}</p>
			) : hasSummary ? (
				<div id="meeting-summary"
					style={{
						backgroundColor: currentThemeColors.background,
						borderRadius: '12px',
						border: `1px solid ${currentThemeColors.border}`,
						boxShadow: isEditing ? `0 0 0 2px ${currentThemeColors.input.border}` : 'none',
						opacity: dimStaleSummary ? 0.5 : 1,
						transition: 'box-shadow 0.15s ease, opacity 0.2s ease',
					}}>
					{/* Editable area: title + body share onBlur so focus can move between them freely */}
					<div onBlur={handleContainerBlur}>
						{/* Title row */}
						<div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', padding: '20px 24px 0 24px' }}>
							<div style={{ flex: 1, marginRight: '12px' }}>
								<h1
									ref={titleRef}
									contentEditable={isEditing}
									suppressContentEditableWarning
									onDoubleClick={editable && !isEditing ? enterEditMode : undefined}
									onKeyDown={(e) => {
										if (e.key === 'Escape') {
											cancelClickedRef.current = true
											doCancel()
										}
									}}
									className="summary-title"
									style={{ margin: 0, outline: 'none', cursor: isEditing ? 'text' : 'default' }}>
									{meetingTitle || (isLoading ? '\u00a0' : t('summary.fallbackTitle', { mid: mid ?? '' }))}
								</h1>
								{formattedDate && (
									<p style={{ margin: '6px 0 0 0', fontSize: '15px', color: currentThemeColors.secondaryText, fontFamily: 'inherit' }}>{formattedDate}</p>
								)}
							</div>
							{/* Edit / Save+Cancel */}
							<div style={{ display: 'flex', gap: '6px', flexShrink: 0 }}>
								{isEditing ? (
									<>
										<button
											onMouseDown={(e) => e.preventDefault()}
											onClick={doSave}
											style={{
												padding: '8px 14px',
												border: 'none',
												borderRadius: '6px',
												backgroundColor: currentThemeColors.button.primary,
												color: currentThemeColors.button.primaryText,
												fontSize: '15px',
												fontWeight: 500,
												cursor: 'pointer',
												fontFamily: 'inherit',
											}}>
											{t('common.save')}
										</button>
										<button
											onMouseDown={() => {
												cancelClickedRef.current = true
											}}
											onClick={doCancel}
											style={{
												padding: '8px 14px',
												border: `1px solid ${currentThemeColors.border}`,
												borderRadius: '6px',
												backgroundColor: currentThemeColors.background,
												color: currentThemeColors.text,
												fontSize: '15px',
												cursor: 'pointer',
												fontFamily: 'inherit',
											}}>
											{t('common.cancel')}
										</button>
									</>
								) : null}
							</div>
						</div>

						{/*
						 * The actual editable content.
						 * innerHTML is controlled via ref (not React), so React's reconciliation
						 * never overwrites the user's edits. contentEditable is toggled on double-click.
						 */}
						<div
							ref={editorRef}
							onPaste={event => {
								if (!isEditing) return
								event.preventDefault()
								document.execCommand('insertText', false, event.clipboardData.getData('text/plain'))
							}}
							contentEditable={isEditing}
							suppressContentEditableWarning
							onDoubleClick={editable && !isEditing ? (e) => enterEditMode(e) : undefined}
							onKeyDown={(e) => {
								if (e.key === 'Escape') {
									cancelClickedRef.current = true
									doCancel()
								}
							}}
							style={{
								padding: '6px 24px 20px',
								lineHeight: '1.5',
								fontSize: '16px',
								outline: 'none',
								cursor: isEditing ? 'text' : 'default',
								minHeight: '100px',
							}}
							className="markdown-content"
						/>
					</div>
				</div>
			) : showProcessingMessage ? (
				<p style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
					<Spinner label={stageLabel} />
					{stageLabel}
				</p>
			) : (
				<p>{t('summary.unavailable')}</p>
			)}

			{/* Feedback is stored against a server meeting row, which a local
			    meeting has not got. */}
			{canEdit && hasSummary && !isLoading && !isLocal && (
				<FeedbackComponent
					submittedTypes={submittedFeedback}
					onFeedbackToggle={handleFeedbackToggle}
					onSuggestionSubmit={handleSuggestionSubmit}
					theme={theme}
				/>
			)}

			{transcript && (
				<div id="meeting-transcript"
					style={{
						marginTop: '12px',
						backgroundColor: currentThemeColors.background,
						padding: '10px 14px',
						borderRadius: '12px',
						border: `1px solid ${currentThemeColors.border}`,
					}}>
					<h5
						onClick={() => setIsTranscriptVisible(!isTranscriptVisible)}
						style={{ cursor: 'pointer', userSelect: 'none', margin: 0, display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
						<span style={{ display: 'flex', alignItems: 'center' }}>
							<span
								style={{
									display: 'inline-block',
									transform: isTranscriptVisible ? 'rotate(90deg)' : 'rotate(0deg)',
									transition: 'transform 0.2s',
									marginRight: '8px',
								}}>
								▶
							</span>{' '}
							{t('summary.transcriptHeading')}
							{speakerCount ? (
								<span style={{ marginLeft: '8px', fontWeight: 400, fontSize: '13px', color: currentThemeColors.secondaryText }}>
									{t(speakerCount === 1 ? 'summary.speakerSingular' : 'summary.speakerPlural', { count: speakerCount })}
								</span>
							) : null}
							{clientStats ? <span style={{ marginLeft: '8px', fontSize: '12px' }} title={t('summary.transcribedOnDevice')}>⚡</span> : null}
						</span>
						<button
							onClick={(e) => {
								e.stopPropagation()
								navigator.clipboard.writeText(transcript || '').then(() => {
									setTranscriptCopied(true)
									if (transcriptCopyTimerRef.current) clearTimeout(transcriptCopyTimerRef.current)
									transcriptCopyTimerRef.current = setTimeout(() => setTranscriptCopied(false), 3000)
								})
							}}
							title={t('summary.copyTranscriptTitle')}
							style={{
								padding: '5px 9px',
								border: `1px solid ${currentThemeColors.border}`,
								borderRadius: '6px',
								backgroundColor: currentThemeColors.backgroundSecondary,
								color: currentThemeColors.secondaryText,
								cursor: 'pointer',
								display: 'flex',
								alignItems: 'center',
								gap: '4px',
								fontSize: '13px',
								lineHeight: 1,
								fontFamily: 'inherit',
							}}>
							{transcriptCopied ? <span>{t('common.copied')}</span> : <CopyTextIcon size={13} />}
						</button>
					</h5>
					{clientStats && <OnDeviceStats stats={clientStats} theme={currentThemeColors} />}
					{jobId && !meeting.localMeeting && (
						<div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center', marginTop: '10px' }}>
							<button
								type="button"
								onClick={() => navigate(`/jobs/${jobId}`)}
								style={{
									padding: '6px 12px',
									borderRadius: '6px',
									border: 'none',
									backgroundColor: currentThemeColors.button.primary,
									color: currentThemeColors.button.primaryText,
									fontSize: '13px',
									fontWeight: 500,
									cursor: 'pointer',
									fontFamily: 'inherit',
								}}>
								{t('summary.openSubtitleEditor')}
							</button>
							{(['srt', 'vtt', 'ass'] as const).map((fmt) => (
								<a
									key={fmt}
									href={apiUrl(`/api/v1/jobs/${jobId}/exports/${fmt}`)}
									download
									style={{
										padding: '5px 10px',
										borderRadius: '6px',
										border: `1px solid ${currentThemeColors.border}`,
										backgroundColor: currentThemeColors.backgroundSecondary,
										color: currentThemeColors.text,
										fontSize: '12px',
										textDecoration: 'none',
									}}>
									.{fmt.toUpperCase()}
								</a>
							))}
						</div>
					)}
					{jobId && !meeting.localMeeting && <TimedTranscript key={jobId} jobId={jobId} />}
					{isTranscriptVisible && (
						<pre style={{ marginTop: '8px', whiteSpace: 'pre-wrap', color: currentThemeColors.text, fontSize: '15px', lineHeight: '1.6' }}>{transcript}</pre>
					)}
				</div>
			)}
			<LegalFooter theme={currentThemeColors} />
		</div>
	)
}
