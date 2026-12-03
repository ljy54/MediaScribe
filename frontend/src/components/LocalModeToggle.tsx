import React, { useCallback, useEffect, useRef, useState } from 'react'
import { translateLanguageName, useLocale } from '../contexts/LocaleContext'
import { AppTheme } from '../styles/theme'
import { useLocalMode } from '../local/mode'
import { NOTABLE_MISSING, PARAKEET_LANGUAGES, SUPPORTED_COUNT } from '../local/languages'
import { ESTIMATED_PLAN_BYTES, measurePlanBytes } from '../ondevice/hub'
import { clearModelCaches, measureCachedModels, type CachedModels } from '../ondevice/cache'
import { detectCapabilities, resolvePlan, type DeviceCapabilities } from '../ondevice/capabilities'
import { SUMMARY_MODELS } from '../ondevice/summary/models'
import { formatBytes } from '../utils/formatBytes'
import { LockIcon, AlertIcon, CheckIcon, LaptopIcon, CloudIcon } from './Icons'
import SegmentedToggle from './SegmentedToggle'

/**
 * Where new meetings go, in the record page's top bar.
 *
 * The switch is a segmented pair rather than one button that outlines itself
 * when local mode is on: a lone outlined button reads as a stray focus ring
 * to anyone who did not watch it change.
 *
 * Only the cloud side flips on click. Choosing "On device" opens the panel
 * first, because it commits the user to a multi-gigabyte download and that
 * must never happen from a stray click on the way to the theme toggle.
 * Choosing "Cloud" costs nothing, so it just happens.
 */

const DIARIZATION_BYTES = 30_000_000 // campplus + pyannote segmentation, from /api/models

interface Props {
	theme: AppTheme
	/** Recording in progress: the switch must not move under a live meeting. */
	locked?: boolean
}

const LocalModeToggle: React.FC<Props> = ({ theme, locked = false }) => {
	const { locale, t } = useLocale()
	const { enabled, enable, disable } = useLocalMode()
	const [open, setOpen] = useState(false)
	const [caps, setCaps] = useState<DeviceCapabilities | null>(null)
	const [speechBytes, setSpeechBytes] = useState<number | null>(null)
	const [cached, setCached] = useState<CachedModels | null>(null)
	const [showLanguages, setShowLanguages] = useState(false)
	// The small print, folded away. See the note where it is rendered.
	const [showDetail, setShowDetail] = useState(false)
	// Not a blocker: local mode turns on either way, and this explains what the
	// browser would not promise.
	const [storageWarning, setStorageWarning] = useState<string | null>(null)
	const [busy, setBusy] = useState(false)
	const [clearing, setClearing] = useState(false)
	const wrapRef = useRef<HTMLDivElement>(null)
	/**
	 * Hover opens the panel; a click pins it open.
	 *
	 * Both delays exist to keep it out of the way. Opening waits, so crossing
	 * the switch on the way to the theme toggle does not throw a panel up;
	 * closing waits, so the 4px gap between the button and the panel does not
	 * count as leaving. A click sets `pinned`, and a pinned panel ignores the
	 * pointer entirely — someone who asked for it should not lose it by
	 * moving the mouse.
	 */
	const pinnedRef = useRef(false)
	const openTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
	const closeTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

	const refreshCached = useCallback(() => {
		measureCachedModels().then(setCached)
	}, [])

	const clearTimers = useCallback(() => {
		if (openTimer.current) clearTimeout(openTimer.current)
		if (closeTimer.current) clearTimeout(closeTimer.current)
		openTimer.current = null
		closeTimer.current = null
	}, [])

	useEffect(() => clearTimers, [clearTimers])

	const hoverOpen = useCallback(() => {
		if (locked || open) return
		if (closeTimer.current) clearTimeout(closeTimer.current)
		openTimer.current = setTimeout(() => {
			pinnedRef.current = false
			setOpen(true)
		}, 320)
	}, [locked, open])

	const pointerEnter = useCallback(() => {
		if (closeTimer.current) clearTimeout(closeTimer.current)
	}, [])

	const pointerLeave = useCallback(() => {
		if (openTimer.current) clearTimeout(openTimer.current)
		if (pinnedRef.current) return
		closeTimer.current = setTimeout(() => setOpen(false), 220)
	}, [])

	/**
	 * What this machine can do. Needed whenever local mode is on, not only
	 * while the panel is open, because the caution marker on the switch is
	 * drawn from it and a machine with no WebGPU should say so before anyone
	 * opens anything. Costs no network: it asks the browser for a GPU adapter
	 * and reads the user agent.
	 */
	useEffect(() => {
		if (!open && !enabled) return
		let live = true
		detectCapabilities().then((c) => live && setCaps(c))
		return () => {
			live = false
		}
	}, [open, enabled])

	/**
	 * How big the download is. Only while the panel is on screen, because
	 * this one *does* touch the network — a HEAD and a ranged GET per file,
	 * against whichever host is configured.
	 *
	 * It used to run alongside the capability check, which put nine requests
	 * (one of them a 404) on the record page every time it was opened, purely
	 * to have a number ready in a panel nobody had asked for. The record page
	 * now fetches nothing at all until a meeting starts, and that has to mean
	 * nothing.
	 */
	useEffect(() => {
		if (!open || !caps) return
		let live = true
		// Ask the host rather than hardcoding: a self-hosted model base can
		// serve files nothing like the upstream sizes.
		measurePlanBytes(resolvePlan('auto', caps)).then((b) => live && b !== null && setSpeechBytes(b))
		return () => {
			live = false
		}
	}, [open, caps])

	// Only while the panel is on screen: it is a disk read per cached file.
	useEffect(() => {
		if (open) refreshCached()
	}, [open, refreshCached])

	// Click-outside and Escape, the two ways every popover should close.
	useEffect(() => {
		if (!open) return
		const onDown = (e: MouseEvent) => {
			if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false)
		}
		const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false)
		document.addEventListener('mousedown', onDown)
		document.addEventListener('keydown', onKey)
		return () => {
			document.removeEventListener('mousedown', onDown)
			document.removeEventListener('keydown', onKey)
		}
	}, [open])

	const summaryBytes = SUMMARY_MODELS[0]?.bytes ?? 0
	// A measured figure when the host will give one, the upstream size when it
	// will not. Never nothing: "how much will this cost me" is the whole
	// question, and an ellipsis in its place reads as a broken panel.
	const measuredSpeech = speechBytes ?? (caps ? ESTIMATED_PLAN_BYTES[resolvePlan('auto', caps)] : null)
	const speechExact = speechBytes !== null
	/**
	 * The two models that are actually kept, and what they weigh.
	 *
	 * Speaker labelling is not among them: it comes from our own backend and
	 * rides the browser's ordinary HTTP cache, so it is a per-run cost rather
	 * than something stored here that could be removed. Counting it made the
	 * figures visibly disagree — three rows adding to 3.77 GB above a button
	 * offering to remove 4.43 GB.
	 *
	 * The other half of that disagreement: a row showed the *quoted* size
	 * while the button measured the disk. They are not the same number. A
	 * model repo carries a tokenizer and a config beside its weights, and the
	 * quoted figure is the weights. So a component that is fully here now
	 * reports what it actually occupies, and the total is the sum of the rows.
	 */
	const cacheableTotal = (measuredSpeech ?? 0) + summaryBytes
	const onDisk = cached?.total ?? 0
	const remaining = Math.max(0, cacheableTotal - onDisk)
	const speechSize = cached?.speech ? cached.speech : measuredSpeech
	const summarySize = cached?.summary ? cached.summary : summaryBytes
	const noWebgpu = caps !== null && !caps.webgpu
	const mobile = caps?.isMobile ?? false

	const handleEnable = async () => {
		setBusy(true)
		setStorageWarning(null)
		const result = await enable()
		setBusy(false)
		// Enabling always succeeds. A warning keeps the panel open so it is
		// actually read; without one there is nothing left to say.
		if (result.warning) setStorageWarning(result.warning.message)
		else setOpen(false)
	}

	const handleClear = async () => {
		setClearing(true)
		await clearModelCaches()
		refreshCached()
		setClearing(false)
	}

	/** The app's inline text button, as used by "Full list →". */
	const linkButton = (label: string, onClick: () => void, waiting = false): React.ReactElement => (
		<button
			type="button"
			disabled={waiting}
			onClick={onClick}
			style={{
				border: 'none',
				background: 'none',
				padding: 0,
				color: theme.text,
				cursor: waiting ? 'wait' : 'pointer',
				font: 'inherit',
				textDecoration: 'underline',
			}}>
			{label}
		</button>
	)

	/**
	 * One model, its size, and how much of it is already here.
	 *
	 * Two columns, because three would need a table and this is a footnote:
	 * the size and its state share the right-hand cell, and a tick is the
	 * whole message once the file is complete.
	 */
	const modelRow = (label: string, size: number | null, stored: number | null, opts: { approx?: boolean; note?: string } = {}): React.ReactElement => {
		// Never exactly equal: a re-quantized mirror is a few bytes off the
		// figure we quote, and a repo carries more than its weights.
		const complete = size !== null && stored !== null && stored >= size * 0.97
		const partial = !complete && stored !== null && stored > 1_000_000
		return (
			<div key={label} style={{ display: 'flex', justifyContent: 'space-between', gap: '12px', color: theme.secondaryText }}>
				<span>{label}</span>
				<span style={{ fontVariantNumeric: 'tabular-nums', display: 'inline-flex', alignItems: 'center', gap: '5px', flexShrink: 0 }}>
					{size === null ? '…' : `${opts.approx ? '~' : ''}${formatBytes(size)}`}
					{opts.note ? (
						<span>· {opts.note}</span>
					) : complete ? (
						<span title={t('local.alreadyOnDisk')} style={{ display: 'flex', color: theme.text }}>
							<CheckIcon size={12} />
						</span>
					) : partial ? (
						<span style={{ color: theme.text }}>{t('local.partialHere', { size: formatBytes(stored as number) })}</span>
					) : null}
				</span>
			</div>
		)
	}

	const warn = (children: React.ReactNode, tone: 'warn' | 'stop' = 'warn'): React.ReactElement => (
		<li style={{ display: 'flex', gap: '7px', color: tone === 'stop' ? '#d97706' : theme.secondaryText, lineHeight: 1.45 }}>
			<span style={{ display: 'flex', flexShrink: 0, marginTop: '1px', color: tone === 'stop' ? '#d97706' : theme.secondaryText }}>
				<AlertIcon size={12} />
			</span>
			<span>{children}</span>
		</li>
	)

	return (
		// The handlers sit on the wrapper, which contains the panel as well as
		// the switch, so moving the pointer from one into the other is not a
		// departure.
		<div ref={wrapRef} style={{ position: 'relative' }} onMouseEnter={pointerEnter} onMouseLeave={pointerLeave}>
			<SegmentedToggle
				theme={theme}
				ariaLabel={t('local.whereNewMeetingsGo')}
				value={enabled ? 'local' : 'cloud'}
				disabled={locked}
				options={[
					{
						value: 'local',
						label: t('local.onDevice'),
						icon: LaptopIcon,
						warning: noWebgpu || mobile,
						onHover: hoverOpen,
						title: enabled ? t('local.onDeviceTitleEnabled') : t('local.onDeviceTitleDisabled'),
					},
					{
						value: 'cloud',
						label: t('local.cloud'),
						icon: CloudIcon,
						title: enabled ? t('local.cloudTitleEnabled') : t('local.cloudTitleDisabled'),
					},
				]}
				onSelect={(side) => {
					if (locked) return
					clearTimers()
					// Turning off is free and instant. Everything else opens the
					// panel, which is where the download and its caveats live.
					if (side === 'cloud' && enabled) {
						pinnedRef.current = false
						setOpen(false)
						disable()
						return
					}
					// Asked for deliberately, so the pointer no longer governs it.
					pinnedRef.current = !open
					setOpen((v) => !v)
				}}
			/>

			{open && (
				<div
					role="dialog"
					aria-label={t('local.dialogAria')}
					onClick={(e) => e.stopPropagation()}
					className="anchored-menu"
					style={{
						padding: '12px',
						borderRadius: '8px',
						border: `1px solid ${theme.border}`,
						backgroundColor: theme.background,
						boxShadow: '0 4px 12px rgba(0,0,0,0.15)',
						fontSize: '13px',
						color: theme.text,
						textAlign: 'left',
					}}>
					<div style={{ display: 'flex', alignItems: 'center', gap: '7px', marginBottom: '8px' }}>
						<LockIcon size={13} />
						<strong style={{ fontSize: '13px' }}>{t('local.title')}</strong>
						<span
							style={{
								fontSize: '10px',
								letterSpacing: '0.08em',
								color: theme.secondaryText,
								border: `1px solid ${theme.border}`,
								borderRadius: 4,
								padding: '1px 5px',
							}}>
							{t('local.experimental')}
						</span>
					</div>

					<p style={{ margin: '0 0 10px', lineHeight: 1.5, color: theme.secondaryText }}>
						{t('local.description')}
					</p>

					{/* The models, and how much of them is already here. Shown
					    whether local mode is on or off: beforehand it is the
					    price, afterwards it is the only place that says what is
					    on the disk and offers to give the space back. */}
					<div
						style={{
							padding: '9px 11px',
							borderRadius: '6px',
							backgroundColor: theme.backgroundSecondary,
							marginBottom: '10px',
							display: 'flex',
							flexDirection: 'column',
							gap: '3px',
						}}>
						<div style={{ display: 'flex', justifyContent: 'space-between', gap: '12px', fontWeight: 600, marginBottom: '3px' }}>
							<span>{remaining > 5_000_000 ? t('local.whatYouDownload') : t('local.storedHere')}</span>
							<span style={{ fontVariantNumeric: 'tabular-nums', flexShrink: 0 }}>
								{remaining > 5_000_000 ? t('local.remaining', { size: formatBytes(remaining) }) : formatBytes(onDisk)}
							</span>
						</div>
						{modelRow(t('local.speechRecognition'), speechSize, cached?.speech ?? null, { approx: !speechExact && !cached?.speech })}
						{modelRow(t('local.summaryModel'), summarySize, cached?.summary ?? null)}
						{modelRow(t('local.speakerLabelling'), DIARIZATION_BYTES, null, { approx: true, note: t('local.eachRun') })}
						<div style={{ color: theme.secondaryText, marginTop: '4px' }}>
							{onDisk > 5_000_000
								? linkButton(clearing ? t('local.removing') : t('local.removeSize', { size: formatBytes(onDisk) }), handleClear, clearing)
								: t('local.cachedOnceNote')}
						</div>
					</div>

					{/* Only what would stop it working here, and only when it
					    would. Everything else is one line below. */}
					{noWebgpu && (
						<p style={{ margin: '0 0 10px', lineHeight: 1.45, color: '#d97706' }}>
							<strong>{t('local.noWebgpuBold')}</strong>{t('local.noWebgpuRest')}
						</p>
					)}
					{mobile && (
						<p style={{ margin: '0 0 10px', lineHeight: 1.45, color: '#d97706' }}>
							<strong>{t('local.mobileBold')}</strong> {t('local.mobileRest')}
						</p>
					)}

					{/* One sentence, because four bullets of small print is a wall
					    nobody reads — and the things in it are exactly what
					    somebody deciding needs to know, so they cannot simply be
					    dropped either. The full version is a click away. */}
					<p style={{ margin: '0 0 12px', lineHeight: 1.5, color: theme.secondaryText }}>
						{t('local.caveatLead', { count: SUPPORTED_COUNT })}{' '}
						{linkButton(showDetail ? t('local.less') : t('local.whatThatMeans'), () => setShowDetail((v) => !v))}
					</p>

					{showDetail && (
						<ul style={{ margin: '-4px 0 12px', padding: 0, listStyle: 'none', display: 'flex', flexDirection: 'column', gap: '7px' }}>
							{warn(<>{t('local.detail1')}</>)}
							{warn(
								<>
									{t('local.detail2Missing', { languages: NOTABLE_MISSING.map((l) => translateLanguageName(l, locale)).join(locale === 'zh-CN' ? '、' : ', ') })}{' '}
									{linkButton(showLanguages ? t('local.hideList') : t('local.fullList'), () => setShowLanguages((v) => !v))}
									{showLanguages && (
										<span style={{ display: 'block', marginTop: '5px', color: theme.secondaryText }}>
											{PARAKEET_LANGUAGES.map((l) => translateLanguageName(l, locale)).join(' · ')}
										</span>
									)}
								</>,
							)}
							{warn(<>{t('local.detail3')}</>)}
							{warn(<>{t('local.detail4')}</>)}
						</ul>
					)}

					{storageWarning && (
						<p
							style={{
								margin: '0 0 10px',
								padding: '9px 11px',
								borderRadius: '6px',
								lineHeight: 1.5,
								color: '#b45309',
								backgroundColor: '#f59e0b1f',
								border: '1px solid #f59e0b55',
								display: 'flex',
								gap: '7px',
							}}>
							<span style={{ display: 'flex', flexShrink: 0, marginTop: '1px' }}>
								<AlertIcon size={12} />
							</span>
							<span>
								<strong>{t('local.isOn')}</strong> {storageWarning}
							</span>
						</p>
					)}

					<div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px' }}>
						<button
							type="button"
							onClick={() => setOpen(false)}
							style={{
								padding: '7px 11px',
								borderRadius: '6px',
								border: `1px solid ${theme.border}`,
								backgroundColor: theme.backgroundSecondary,
								color: theme.text,
								font: 'inherit',
								fontSize: '12px',
								cursor: 'pointer',
							}}>
							{t('common.cancel')}
						</button>
						{enabled ? (
							<button
								type="button"
								onClick={() => {
									disable()
									setOpen(false)
								}}
								style={{
									padding: '7px 11px',
									borderRadius: '6px',
									fontSize: '12px',
									border: `1px solid ${theme.border}`,
									backgroundColor: theme.backgroundSecondary,
									color: theme.text,
									font: 'inherit',
									cursor: 'pointer',
								}}>
								{t('local.turnOff')}
							</button>
						) : (
							<button
								type="button"
								disabled={busy}
								onClick={handleEnable}
								style={{
									padding: '7px 11px',
									borderRadius: '6px',
									fontSize: '12px',
									border: '1px solid transparent',
									backgroundColor: theme.button.primary,
									color: theme.button.primaryText,
									font: 'inherit',
									cursor: busy ? 'wait' : 'pointer',
									opacity: busy ? 0.7 : 1,
								}}>
								{busy ? t('local.checking') : mobile ? t('local.turnOnAnyway') : t('local.turnOn')}
							</button>
						)}
					</div>

					{enabled && (
						<p style={{ margin: '10px 0 0', color: theme.secondaryText, lineHeight: 1.45 }}>
							{t('local.turnOffNoticePre')}<em>{t('local.turnOffNoticeEm')}</em>{t('local.turnOffNoticePost')}
						</p>
					)}
				</div>
			)}
		</div>
	)
}

export default LocalModeToggle
