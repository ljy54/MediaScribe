import React, { useEffect, useRef } from 'react'
import { Link } from 'react-router-dom'
import { useLocale } from '../contexts/LocaleContext'
import { AppTheme } from '../styles/theme'
import { InfoIcon, CloseIcon } from './Icons'
import './InfoPanel.css'

const SEEN_KEY = 'mediascribe_guide_seen'
const SECTIONS = ['record', 'upload', 'results', 'localize', 'share', 'knowledge', 'onDevice'] as const

export function hasUnseenGuide(): boolean {
	try {
		return localStorage.getItem(SEEN_KEY) !== '1'
	} catch {
		return false
	}
}

export const InfoButton: React.FC<{ theme: AppTheme; onClick: () => void }> = ({ theme, onClick }) => {
	const { t } = useLocale()
	return (
		<button
			type="button"
			onClick={onClick}
			title={t('info.title')}
			aria-label={t('info.title')}
			aria-haspopup="dialog"
			style={{
				padding: '7px 9px',
				border: `1px solid ${theme.border}`,
				borderRadius: '6px',
				backgroundColor: theme.backgroundSecondary,
				color: theme.secondaryText,
				cursor: 'pointer',
				display: 'flex',
				alignItems: 'center',
				justifyContent: 'center',
				lineHeight: 1,
				transition: 'background-color 0.2s ease',
			}}
			onMouseEnter={(e) => (e.currentTarget.style.backgroundColor = theme.background)}
			onMouseLeave={(e) => (e.currentTarget.style.backgroundColor = theme.backgroundSecondary)}>
			<InfoIcon />
		</button>
	)
}

interface InfoPanelProps {
	theme: AppTheme
	open: boolean
	setOpen: (open: boolean) => void
}

const InfoPanel: React.FC<InfoPanelProps> = ({ theme, open, setOpen }) => {
	const { t } = useLocale()
	const dialogRef = useRef<HTMLDialogElement>(null)

	useEffect(() => {
		const dialog = dialogRef.current
		if (!open || !dialog) return
		dialog.showModal()
		const previousOverflow = document.body.style.overflow
		document.body.style.overflow = 'hidden'
		return () => {
			dialog.close()
			document.body.style.overflow = previousOverflow
		}
	}, [open])

	function close() {
		try {
			localStorage.setItem(SEEN_KEY, '1')
		} catch {
			/* The guide can still be opened manually. */
		}
		setOpen(false)
	}

	const colors = {
		'--guide-surface': theme.body,
		'--guide-highlight': theme.background,
		'--guide-text': theme.text,
		'--guide-muted': theme.secondaryText,
		'--guide-border': theme.border,
		'--guide-accent': theme.button.primary,
	} as React.CSSProperties

	return (
		<dialog
			ref={dialogRef}
			className="info-guide"
			style={colors}
			aria-labelledby="info-guide-title"
			onCancel={(event) => {
				event.preventDefault()
				close()
			}}
			onClick={(event) => {
				if (event.target === event.currentTarget) close()
			}}>
			<div className="info-guide-layout">
				<header className="info-guide-header">
					<h2 id="info-guide-title">{t('info.title')}</h2>
					<button type="button" className="info-guide-close" onClick={close} aria-label={t('common.close')}>
						<CloseIcon size={18} />
					</button>
				</header>
				<div className="info-guide-content">
					<p className="info-guide-intro">{t('info.intro')}</p>
					{SECTIONS.map((section) => (
						<details className="info-guide-section" key={section} open={section === 'record'}>
							<summary>{t(`info.${section}Title`)}</summary>
							<p>{t(`info.${section}Body`)}</p>
						</details>
					))}
				</div>
				<footer className="info-guide-footer">
					<Link to="/legal" onClick={close}>{t('info.footerLegal')}</Link>
				</footer>
			</div>
		</dialog>
	)
}

export default InfoPanel
