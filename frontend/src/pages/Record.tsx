import { useRef, useState, useEffect, useCallback } from 'react'
import { translateJobStatus, useLocale } from '../contexts/LocaleContext'
import { useActiveWorkspace } from '../contexts/WorkspaceContext'
import { serverDateMs } from '../utils/datetime'
import { useNavigate } from 'react-router-dom'
import { getHistory, MeetingMeta, saveMeeting, removeMeeting, storageOf } from '../utils/history'
import { apiFetch, apiUrl } from '../utils/api'
import {
	createMediaJob,
	fetchGlossaries,
	fetchJobs,
	type GlossaryItem,
	type JobSummaryItem,
	uploadMediaAsset,
} from '../api/jobs'
import ThemeToggle from '../components/ThemeToggle'
import { useTheme } from '../contexts/ThemeContext'
import { AppTheme, lightTheme, darkTheme } from '../styles/theme'
import SummaryLengthSelector from '../components/SummaryLengthSelector'
import { useSummaryLength, SummaryLength } from '../contexts/SummaryLengthContext'
import { useRecording } from '../hooks/useRecording'
import { jobTerminal } from '../hooks/useJobProgress'
import AudioSourceSelector from '../components/AudioSourceSelector'
import FileUpload from '../components/FileUpload'
import RecordingStatus from '../components/RecordingStatus'
import HistoryList from '../components/HistoryList'
import InfoPanel, { InfoButton, hasUnseenGuide } from '../components/InfoPanel'
import LanguageSelector from '../components/LanguageSelector'
import { useSummaryLanguage, SummaryLanguageState } from '../contexts/SummaryLanguageContext'
import { useOnDevice } from '../ondevice/useOnDevice'
import { deleteLocalMeeting, patchLocalMeeting } from '../local/store'
import { syncSharedCopy, unpublishMeeting } from '../local/publish'
import LocalModeToggle from '../components/LocalModeToggle'
import LocalActivityBadge from '../components/LocalActivityBadge'
import LegalFooter from '../components/LegalFooter'

export default function Record() {
	const { t } = useLocale()
	const navigate = useNavigate()
	const { account, canEdit, setMediaBusy } = useActiveWorkspace()
	const accountId = account.id
	const { theme } = useTheme()
	const currentThemeColors: AppTheme = theme === 'light' ? lightTheme : darkTheme
	const { summaryLength, setSummaryLength } = useSummaryLength()
	const { languageState, setLanguageState } = useSummaryLanguage()
	const [context, setContext] = useState('')
	const onDevice = useOnDevice()

	const {
		isRecording,
		isProcessing,
		localChunksCount,
		uploadedChunks,
		expectedTotalChunks,
		recordingTime,
		liveTranscript,
		transcribedChunks,
		audioSource,
		setAudioSource,
		includeMic,
		setIncludeMic,
		selectedFile,
		setSelectedFile,
		startLiveRecording,
		stopRecording,
		isPaused,
		pauseRecording,
		resumeRecording,
		startFileProcessing,
		fileJob,
		fileJobAction,
		transcriptionSpeedLabel,
		processingStage,
		processingTotal,
		analyserRef,
		animationFrameRef,
		updateContext,
		updateMeetingConfig,
		wakeLockStatus,
	} = useRecording(accountId, summaryLength, languageState, onDevice)

	const [history, setHistory] = useState<MeetingMeta[]>([])
	const [meetingOffset, setMeetingOffset] = useState(0)
	const [hasOlderMeetings, setHasOlderMeetings] = useState(false)
	const [historyError, setHistoryError] = useState('')
	const [loadingHistory, setLoadingHistory] = useState(false)
	const [recentJobs, setRecentJobs] = useState<JobSummaryItem[]>([])
	const [infoOpen, setInfoOpen] = useState(false)
	const [jobActionError, setJobActionError] = useState<string | null>(null)
	const [jobActionBusy, setJobActionBusy] = useState(false)
	const [fileWorkflow, setFileWorkflow] = useState<'meeting' | 'localize'>('meeting')
	const [localizeSourceLang, setLocalizeSourceLang] = useState('')
	const [localizeTargetLang, setLocalizeTargetLang] = useState('en')
	const [localizeGlossaryId, setLocalizeGlossaryId] = useState('')
	const [localizeTerminologyReview, setLocalizeTerminologyReview] = useState(true)
	const [availableGlossaries, setAvailableGlossaries] = useState<GlossaryItem[]>([])
	const [localizeSubmitting, setLocalizeSubmitting] = useState(false)
	const [localizeError, setLocalizeError] = useState<string | null>(null)

	async function changeJob(action: 'cancel' | 'retry') {
		setJobActionError(null)
		setJobActionBusy(true)
		try {
			await fileJobAction(action)
		} catch (error) {
			setJobActionError(error instanceof Error ? error.message : t('record.jobUpdateFailed'))
		} finally {
			setJobActionBusy(false)
		}
	}
	const [isSystemAudioSupported, setIsSystemAudioSupported] = useState(true)
	const canvasRef = useRef<HTMLCanvasElement | null>(null)
	const isUiLocked = isRecording || isProcessing || localizeSubmitting
	useEffect(() => {
		setMediaBusy(isUiLocked)
		return () => setMediaBusy(false)
	}, [isUiLocked, setMediaBusy])

	useEffect(() => {
		if (audioSource !== 'file' || fileWorkflow !== 'localize') return
		void fetchGlossaries()
			.then(setAvailableGlossaries)
			.catch(() => setAvailableGlossaries([]))
	}, [audioSource, fileWorkflow, accountId])

	const startDisabled =
		isUiLocked ||
		(audioSource === 'file' &&
			(!selectedFile || (fileWorkflow === 'localize' && !localizeTargetLang.trim())))
	const debounceTimeoutRef = useRef<NodeJS.Timeout | null>(null)

	const handleContextChange = (newContext: string) => {
		setContext(newContext)
		if (!isRecording) return // Only send updates while recording

		if (debounceTimeoutRef.current) {
			clearTimeout(debounceTimeoutRef.current)
		}
		debounceTimeoutRef.current = setTimeout(() => {
			updateContext(newContext)
		}, 500) // 500ms debounce delay
	}

	const handleLengthChange = (newLength: SummaryLength) => {
		setSummaryLength(newLength)
		if (isRecording) {
			updateMeetingConfig({ summaryLength: newLength })
		}
	}

	const handleLanguageChange = (update: Partial<SummaryLanguageState>) => {
		const newState = { ...languageState, ...update }
		setLanguageState(newState)
		if (isRecording) {
			updateMeetingConfig(newState)
		}
	}

	useEffect(() => {
		const fetchAndSyncHistory = async () => {
			const local = getHistory(accountId).filter(item => storageOf(item) === 'local')
			try {
				const response = await apiFetch(apiUrl('/api/meetings'))
				if (!response.ok) throw new Error(t('record.loadMeetingsError'))
				const page = await response.json() as MeetingMeta[]
				const cloud = page.filter(item => !local.some(copy => copy.id === item.id))
				setMeetingOffset(page.length)
				setHasOlderMeetings(page.length === 50)
				setHistoryError('')
				setHistory([...local, ...cloud].sort((a, b) => serverDateMs(b.started_at) - serverDateMs(a.started_at)))
			} catch {
				setHistory(local)
				setHasOlderMeetings(false)
				setHistoryError(t('record.loadMeetingsError'))
			}
			try {
				setRecentJobs(await fetchJobs(10))
			} catch {
				// Jobs endpoint may be unavailable during initial startup.
			}
		}
		fetchAndSyncHistory()
	}, [accountId, isProcessing])

	useEffect(() => {
		setIsSystemAudioSupported(typeof navigator.mediaDevices?.getDisplayMedia === 'function' && !/iPad|iPhone|iPod/.test(navigator.userAgent))
	}, [])

	useEffect(() => {
		if (hasUnseenGuide()) setInfoOpen(true)
	}, [])

	const drawWaveform = useCallback(() => {
		if (!analyserRef.current || !canvasRef.current) return
		const canvas = canvasRef.current
		const ctx = canvas.getContext('2d')
		const analyser = analyserRef.current
		if (!ctx) return

		const bufferLength = analyser.fftSize
		const dataArray = new Uint8Array(bufferLength)
		analyser.getByteTimeDomainData(dataArray)

		ctx.clearRect(0, 0, canvas.width, canvas.height)
		ctx.lineWidth = 2
		ctx.strokeStyle = theme === 'light' ? 'rgba(239,68,68,0.3)' : 'rgba(255, 100, 100, 0.4)'
		ctx.beginPath()

		const sliceWidth = canvas.width / bufferLength
		let x = 0
		const centerY = canvas.height / 2

		for (let i = 0; i < bufferLength; i++) {
			const v = dataArray[i] / 128.0
			const y = v * (canvas.height / 2)
			if (i === 0) ctx.moveTo(x, y)
			else ctx.lineTo(x, y)
			x += sliceWidth
		}
		ctx.lineTo(canvas.width, centerY)
		ctx.stroke()

		animationFrameRef.current = requestAnimationFrame(drawWaveform)
	}, [theme, analyserRef, animationFrameRef])

	useEffect(() => {
		if (isPaused) {
			if (animationFrameRef.current) cancelAnimationFrame(animationFrameRef.current)
			animationFrameRef.current = null
			if (canvasRef.current) {
				const canvas = canvasRef.current
				const ctx = canvas.getContext('2d')
				if (ctx) {
					ctx.clearRect(0, 0, canvas.width, canvas.height)
					const centerY = canvas.height / 2
					ctx.lineWidth = 1.5
					ctx.strokeStyle = 'rgba(245, 158, 11, 0.35)'
					ctx.setLineDash([6, 5])
					ctx.beginPath()
					ctx.moveTo(0, centerY)
					ctx.lineTo(canvas.width, centerY)
					ctx.stroke()
					ctx.setLineDash([])
				}
			}
		} else if (isRecording) {
			drawWaveform()
		}
	}, [isPaused, isRecording, drawWaveform, animationFrameRef])

	// Once recording stops the analyser is torn down, so the canvas would keep
	// showing the last red frame frozen in place. Clear it instead.
	useEffect(() => {
		if (isRecording) return
		if (animationFrameRef.current) cancelAnimationFrame(animationFrameRef.current)
		animationFrameRef.current = null

		const canvas = canvasRef.current
		const ctx = canvas?.getContext('2d')
		if (canvas && ctx) ctx.clearRect(0, 0, canvas.width, canvas.height)
	}, [isRecording, animationFrameRef])

	const handleStart = async () => {
		if (audioSource === 'file') {
			if (fileWorkflow === 'localize') {
				if (!selectedFile) return
				setLocalizeError(null)
				setLocalizeSubmitting(true)
				try {
					const asset = await uploadMediaAsset(selectedFile)
					const cleanSrc = localizeSourceLang.trim().toLowerCase()
					const cleanTgt = localizeTargetLang.trim().toLowerCase() || 'en'
					const createdJob = await createMediaJob({
						asset_id: asset.id,
						type: 'LOCALIZE',
						language: cleanSrc || null,
						target_langs: [cleanTgt],
						glossary_id: localizeGlossaryId || null,
						terminology_review: localizeTerminologyReview,
					})
					navigate(`/jobs/${createdJob.id}`)
				} catch (err) {
					setLocalizeError(err instanceof Error ? err.message : t('record.fileProcessFailed'))
				} finally {
					setLocalizeSubmitting(false)
				}
				return
			}
			startFileProcessing(context)
		} else {
			startLiveRecording(audioSource, drawWaveform, context)
		}
	}

	const handleStop = () => stopRecording(true)

	async function loadOlderMeetings() {
		setLoadingHistory(true)
		setHistoryError('')
		try {
			const response = await apiFetch(apiUrl(`/api/meetings?offset=${meetingOffset}`))
			if (!response.ok) throw new Error(t('record.loadOlderError'))
			const page = await response.json() as MeetingMeta[]
			setHistory(previous => [...previous, ...page.filter(item => !previous.some(known => known.id === item.id))]
				.sort((a, b) => serverDateMs(b.started_at) - serverDateMs(a.started_at)))
			setMeetingOffset(meetingOffset + page.length)
			setHasOlderMeetings(page.length === 50)
		} catch {
			setHistoryError(t('record.loadOlderError'))
		} finally {
			setLoadingHistory(false)
		}
	}

	const handleTitleUpdate = async (id: string, newTitle: string) => {
		const original = history.find((m) => m.id === id)
		const originalTitle = original?.title
		if (!original || !originalTitle || newTitle === originalTitle) return

		setHistory((prev) => prev.map((m) => (m.id === id ? { ...m, title: newTitle } : m)))
		try {
			if (storageOf(original) === 'local') {
				const updated = await patchLocalMeeting(accountId, id, { title: newTitle })
				if (!updated) throw new Error('Could not find the local meeting.')
				saveMeeting(accountId, { ...original, title: newTitle })
				void syncSharedCopy(accountId, updated)
				return
			}
			const response = await apiFetch(apiUrl(`/api/meetings/${id}/title`), {
				method: 'PUT',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ title: newTitle }),
			})
			if (!response.ok) throw new Error('Failed to update title on server')
			const updatedMeeting = await response.json()
			saveMeeting(accountId, { id: updatedMeeting.id, title: updatedMeeting.title, started_at: updatedMeeting.started_at, status: 'complete' })
		} catch (error) {
			console.error(error)
			setHistory((prev) => prev.map((m) => (m.id === id ? { ...m, title: originalTitle } : m))) // Revert on error
		}
	}

	const handleMeetingDelete = async (id: string) => {
		const removed = history.find(item => item.id === id)
		if (!removed) return
		const wasLocal = storageOf(removed) === 'local'
		// Optimistically remove from UI
		setHistory((prev) => prev.filter((m) => m.id !== id))
		try {
			if (wasLocal) {
				await unpublishMeeting(accountId, id)
				await deleteLocalMeeting(accountId, id)
			} else {
				const response = await apiFetch(apiUrl(`/api/meetings/${id}`), { method: 'DELETE' })
				if (!response.ok) throw new Error('Failed to delete meeting on server.')
			}
			removeMeeting(accountId, id)
		} catch (error) {
			console.error(error)
			alert(t('record.deleteFailedAlert'))
			// Revert optimistic removal
			setHistory(previous => [...previous, removed].sort((a, b) => serverDateMs(b.started_at) - serverDateMs(a.started_at)))
		}
	}

	return (
		<div className="page-container" style={{ padding: '12px 24px', maxWidth: 800, margin: '0 auto' }}>
			<InfoPanel theme={currentThemeColors} open={infoOpen} setOpen={setInfoOpen} />
			{/* Wraps rather than overflows; see `.app-header` for what happens
			    to the title when it does. */}
			<div className="app-header" style={{ marginBottom: '8px' }}>
				<div className="app-header-info">
					<InfoButton theme={currentThemeColors} onClick={() => setInfoOpen(true)} />
				</div>
				<h1 className="app-header-title" style={{ margin: 0, color: currentThemeColors.text, fontFamily: "'Jost Variable', Jost, sans-serif" }}>
					🎙️ MediaScribe
				</h1>
				<div className="app-header-actions">
					{/* Renders nothing at all while the device is idle. */}
					<LocalActivityBadge theme={currentThemeColors} />
					{canEdit && <LocalModeToggle theme={currentThemeColors} locked={isUiLocked} />}
					<ThemeToggle />
				</div>
			</div>

			{canEdit && !isUiLocked && (
				<>
					<AudioSourceSelector
						audioSource={audioSource}
						setAudioSource={(s) => {
							setAudioSource(s)
							setSelectedFile(null)
						}}
						includeMic={includeMic}
						setIncludeMic={setIncludeMic}
						isSystemAudioSupported={isSystemAudioSupported}
						disabled={isUiLocked}
						theme={currentThemeColors}
					/>
					{audioSource === 'file' && (
						<div style={{ marginBottom: '12px' }}>
							<FileUpload selectedFile={selectedFile} onFileSelect={setSelectedFile} disabled={isUiLocked} theme={currentThemeColors} />
							<div
								style={{
									marginTop: 10,
									padding: '10px 12px',
									borderRadius: 8,
									border: `1px solid ${currentThemeColors.border}`,
									backgroundColor: currentThemeColors.backgroundSecondary,
									display: 'flex',
									flexDirection: 'column',
									gap: 10,
									fontSize: 13,
								}}>
								<div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
									<span style={{ color: currentThemeColors.secondaryText }}>{t('record.fileWorkflowLabel')}</span>
									{(['meeting', 'localize'] as const).map((mode) => (
										<button
											key={mode}
											type="button"
											onClick={() => {
												setFileWorkflow(mode)
												setLocalizeError(null)
											}}
											style={{
												padding: '5px 10px',
												borderRadius: 6,
												border: fileWorkflow === mode ? 'none' : `1px solid ${currentThemeColors.border}`,
												backgroundColor:
													fileWorkflow === mode ? currentThemeColors.button.primary : currentThemeColors.background,
												color:
													fileWorkflow === mode ? currentThemeColors.button.primaryText : currentThemeColors.text,
												cursor: 'pointer',
												fontFamily: 'inherit',
												fontSize: 12,
												fontWeight: 600,
											}}>
											{mode === 'meeting' ? t('record.workflowMeeting') : t('record.workflowLocalize')}
										</button>
									))}
								</div>
								{fileWorkflow === 'localize' && (
									<>
										<div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'center' }}>
											<label style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
												{t('record.localizeSourceLang')}
												<input
													type="text"
													value={localizeSourceLang}
													onChange={(e) => setLocalizeSourceLang(e.target.value)}
													placeholder="zh"
													maxLength={3}
													style={{
														width: 56,
														padding: '4px 7px',
														borderRadius: 6,
														border: `1px solid ${currentThemeColors.input.border}`,
														backgroundColor: currentThemeColors.input.background,
														color: currentThemeColors.input.text,
														fontSize: 12,
													}}
												/>
											</label>
											<label style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
												{t('record.localizeTargetLang')}
												<input
													type="text"
													value={localizeTargetLang}
													onChange={(e) => setLocalizeTargetLang(e.target.value)}
													placeholder="en"
													maxLength={8}
													style={{
														width: 56,
														padding: '4px 7px',
														borderRadius: 6,
														border: `1px solid ${currentThemeColors.input.border}`,
														backgroundColor: currentThemeColors.input.background,
														color: currentThemeColors.input.text,
														fontSize: 12,
													}}
												/>
											</label>
											<label style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
												{t('record.localizeGlossary')}
												<select
													value={localizeGlossaryId}
													onChange={(e) => setLocalizeGlossaryId(e.target.value)}
													style={{
														padding: '4px 8px',
														borderRadius: 6,
														border: `1px solid ${currentThemeColors.input.border}`,
														backgroundColor: currentThemeColors.input.background,
														color: currentThemeColors.input.text,
														fontSize: 12,
													}}>
													<option value="">{t('record.localizeNoGlossary')}</option>
													{availableGlossaries.map((g) => (
														<option key={g.id} value={g.id}>
															{g.name} ({g.source_lang}→{g.target_lang})
														</option>
													))}
												</select>
											</label>
										</div>
										<label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
											<input
												type="checkbox"
												checked={localizeTerminologyReview}
												onChange={(e) => setLocalizeTerminologyReview(e.target.checked)}
											/>
											<span>{t('record.localizeTerminologyReview')}</span>
										</label>
									</>
								)}
							</div>
							{localizeError && (
								<p role="alert" style={{ marginTop: 8, color: currentThemeColors.button.danger, fontSize: 13 }}>
									{localizeError}
								</p>
							)}
						</div>
					)}
				</>
			)}

			{isRecording && (
				<div style={{ display: 'flex', flexDirection: 'column', gap: '10px', marginBottom: '10px' }}>
					<div style={{ display: 'flex', flexDirection: 'row', gap: '10px', justifyContent: 'space-between', fontFamily: "'Jost Variable', Jost, sans-serif" }}>
						<SummaryLengthSelector value={summaryLength} onSelect={handleLengthChange} disabled={false} />
						<LanguageSelector onSelectionChange={handleLanguageChange} disabled={false} />
					</div>
					<textarea
						value={context}
						onChange={(e) => handleContextChange(e.target.value)}
						placeholder={t('record.liveContextPlaceholder')}
						style={{
							width: '100%',
							padding: '5px 8px',
							borderRadius: '8px',
							border: `1px solid ${currentThemeColors.input.border}`,
							backgroundColor: currentThemeColors.input.background,
							color: currentThemeColors.input.text,
							fontFamily: 'inherit',
							fontSize: '13px',
							resize: 'vertical',
							minHeight: '32px',
							boxSizing: 'border-box',
						}}
						rows={2}
					/>
				</div>
			)}

			{canEdit && !fileJob && <RecordingStatus
				theme={currentThemeColors}
				isRecording={isRecording}
				isProcessing={isProcessing}
				recordingTime={recordingTime}
				localChunksCount={localChunksCount}
				uploadedChunks={uploadedChunks}
				expectedTotalChunks={expectedTotalChunks}
				transcribedChunks={transcribedChunks}
				transcriptionSpeedLabel={transcriptionSpeedLabel}
				processingStage={processingStage}
				processingTotal={processingTotal}
				liveTranscript={liveTranscript}
				canvasRef={canvasRef}
				audioSource={audioSource}
				wakeLockStatus={wakeLockStatus}
				isPaused={isPaused}
			/>}
			{fileJob && (
				<div style={{ textAlign: 'center', margin: '16px 0' }}>
					<p role="status">{translateJobStatus(fileJob.status)} · {fileJob.progress}%</p>
					<progress aria-label={t('record.mediaJobProgress')} value={fileJob.progress} max={100} />
					{(fileJob.error_message || jobActionError) && (
						<p role="alert">{jobActionError || fileJob.error_message}</p>
					)}
					<div style={{ marginTop: 10, display: 'flex', gap: 10, justifyContent: 'center' }}>
						{jobTerminal(fileJob) && fileJob.status !== 'DONE' ? (
							<button type="button" disabled={jobActionBusy} onClick={() => void changeJob('retry')}>{t('record.retryProcessing')}</button>
						) : !jobTerminal(fileJob) && (
							<button type="button" disabled={jobActionBusy} onClick={() => void changeJob('cancel')}>{t('record.cancelProcessing')}</button>
						)}
						<button type="button" onClick={() => navigate(`/jobs/${fileJob.id}`)}>{t('record.openJobDetail')}</button>
					</div>
				</div>
			)}

			{canEdit && <div style={{ textAlign: 'center', marginTop: isRecording ? '24px' : '0' }}>
				{/* Nothing to offer while the backend is working — the status box
				    above already says what is happening. */}
				{isProcessing ? null : !isRecording ? (
					<button
						onClick={() => void handleStart()}
						disabled={startDisabled}
						style={{
							padding: '16px 32px',
							fontSize: '18px',
							fontWeight: 'bold',
							borderRadius: '8px',
							// A dimmed green still reads as "press me"; a disabled
							// control should look inert rather than faded.
							cursor: startDisabled ? 'not-allowed' : 'pointer',
							backgroundColor: startDisabled ? currentThemeColors.backgroundSecondary : currentThemeColors.button.primary,
							color: startDisabled ? currentThemeColors.secondaryText : currentThemeColors.button.primaryText,
							border: startDisabled ? `1px solid ${currentThemeColors.border}` : '1px solid transparent',
							transition: 'background-color 0.2s, color 0.2s',
						}}>
						{audioSource === 'file'
							? fileWorkflow === 'localize'
								? t('record.startLocalization')
								: t('record.startTranscription')
							: t('record.startRecording')}
					</button>
				) : (
					<div style={{ display: 'flex', gap: '12px', justifyContent: 'center' }}>
						{isRecording && audioSource !== 'file' && (
							<button
								onClick={isPaused ? resumeRecording : pauseRecording}
								style={{
									padding: '16px 24px',
									fontSize: '18px',
									fontWeight: 'bold',
									border: isPaused ? '2px solid transparent' : `2px solid ${currentThemeColors.border}`,
									borderRadius: '8px',
									cursor: 'pointer',
									backgroundColor: isPaused ? '#f59e0b' : 'transparent',
									color: isPaused ? '#ffffff' : currentThemeColors.text,
									transition: 'background-color 0.2s, color 0.2s, border-color 0.2s',
								}}>
								{isPaused ? t('record.resume') : t('record.pause')}
							</button>
						)}
						<button
							onClick={handleStop}
							style={{
								padding: '16px 32px',
								fontSize: '18px',
								fontWeight: 'bold',
								border: 'none',
								borderRadius: '8px',
								cursor: 'pointer',
								backgroundColor: currentThemeColors.button.danger,
								color: currentThemeColors.button.dangerText,
							}}>
							{t('record.stopAndSummarize')}
						</button>
					</div>
				)}
			</div>}

			{canEdit && !isUiLocked && audioSource !== 'file' && (
				<p style={{ margin: '10px 0 0', textAlign: 'center', fontSize: '12px', color: currentThemeColors.secondaryText }}>
					{t('record.consentNotice')}
				</p>
			)}

			{!isUiLocked && <HistoryList history={history} onTitleUpdate={handleTitleUpdate} onDelete={handleMeetingDelete} canEdit={canEdit} />}
			{historyError && <p role="alert">{historyError}</p>}
			{!isUiLocked && hasOlderMeetings && <button type="button" disabled={loadingHistory} onClick={() => void loadOlderMeetings()}>
				{t('record.loadOlderMeetings')}
			</button>}
			{!isUiLocked && recentJobs.length > 0 && (
				<div style={{ marginTop: 24, marginBottom: 16 }}>
					<h2 style={{ margin: '0 0 10px', fontSize: 15, textAlign: 'center', color: currentThemeColors.secondaryText }}>
						{t('record.recentJobsHeading')}
					</h2>
					<div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
						{recentJobs.map((j) => (
							<button
								key={j.id}
								type="button"
								onClick={() => navigate(`/jobs/${j.id}`)}
								style={{
									display: 'flex',
									justifyContent: 'space-between',
									alignItems: 'center',
									padding: '8px 12px',
									borderRadius: 8,
									border: `1px solid ${currentThemeColors.border}`,
									backgroundColor: currentThemeColors.background,
									color: currentThemeColors.text,
									cursor: 'pointer',
									fontFamily: 'inherit',
									fontSize: 13,
									textAlign: 'left',
								}}>
								<span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', marginRight: 10 }}>
									{j.title || j.filename || j.id}
								</span>
								<span style={{ color: currentThemeColors.secondaryText, flexShrink: 0 }}>
									{t('record.jobCuesCount', { status: translateJobStatus(j.status), count: j.segment_count })}
								</span>
							</button>
						))}
					</div>
				</div>
			)}
			{!isUiLocked && (
				<div style={{ display: 'flex', justifyContent: 'center', gap: 10, marginTop: 18, flexWrap: 'wrap' }}>
					<button
						type="button"
						onClick={() => navigate('/glossaries')}
						style={{
							padding: '6px 12px',
							borderRadius: 6,
							border: `1px solid ${currentThemeColors.border}`,
							backgroundColor: currentThemeColors.backgroundSecondary,
							color: currentThemeColors.text,
							cursor: 'pointer',
							fontFamily: 'inherit',
							fontSize: 13,
						}}>
						{t('nav.glossaries')}
					</button>
					<button
						type="button"
						onClick={() => navigate('/dashboard')}
						style={{
							padding: '6px 12px',
							borderRadius: 6,
							border: `1px solid ${currentThemeColors.border}`,
							backgroundColor: currentThemeColors.backgroundSecondary,
							color: currentThemeColors.text,
							cursor: 'pointer',
							fontFamily: 'inherit',
							fontSize: 13,
						}}>
						{t('nav.dashboard')}
					</button>
				</div>
			)}
			<LegalFooter theme={currentThemeColors} />
		</div>
	)
}
