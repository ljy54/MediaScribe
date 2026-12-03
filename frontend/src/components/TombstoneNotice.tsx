import React from 'react'
import { useLocale, type AppLocale } from '../contexts/LocaleContext'
import { AppTheme } from '../styles/theme'

/**
 * What someone sees when they open a meeting that is no longer on the server.
 *
 * A bare 404 is indistinguishable from a typo. Someone who read this meeting
 * last week and finds it missing today deserves to know which of the two
 * happened — and, when their browser still has the copy it cached while they
 * were reading, that the copy is now theirs.
 *
 * The wording turns on `reason`, because a share window closing on schedule is
 * a very different event from an owner revoking access.
 */

export interface Tombstone {
	id: string
	title: string
	removed_at: string
	reason: 'made_private' | 'expired' | 'retention' | 'deleted' | string
}

const when = (iso: string, locale: AppLocale) =>
	new Date(iso.endsWith('Z') || iso.includes('+') ? iso : `${iso}Z`).toLocaleDateString(locale, { day: 'numeric', month: 'short' })

interface Props {
	theme: AppTheme
	tombstone: Tombstone
	/** True when a copy was found in this browser and promoted to a local meeting. */
	recovered: boolean
	onBack: () => void
	onOpenCopy: () => void
}

const TombstoneNotice: React.FC<Props> = ({ theme, tombstone, recovered, onBack, onOpenCopy }) => {
	const { locale, t } = useLocale()
	const removed = when(tombstone.removed_at, locale)

	const headline =
		tombstone.reason === 'expired'
			? t('tombstone.expiredTitle')
			: tombstone.reason === 'made_private'
				? t('tombstone.privateTitle')
				: tombstone.reason === 'retention'
					? t('tombstone.retentionTitle')
					: t('tombstone.deletedTitle')

	const body =
		tombstone.reason === 'expired'
			? t('tombstone.expiredBody', { title: tombstone.title, date: removed })
			: tombstone.reason === 'made_private'
				? t('tombstone.privateBody', { title: tombstone.title, date: removed })
				: tombstone.reason === 'retention'
					? t('tombstone.retentionBody', { title: tombstone.title, date: removed })
					: t('tombstone.deletedBody', { title: tombstone.title, date: removed })

	return (
		<div
			style={{
				margin: '24px 0',
				padding: '20px 22px',
				borderRadius: '8px',
				border: `1px solid ${theme.border}`,
				backgroundColor: theme.background,
				color: theme.text,
			}}>
			<h2 style={{ margin: '0 0 8px', fontSize: '18px' }}>{headline}</h2>
			<p style={{ margin: '0 0 14px', color: theme.secondaryText, lineHeight: 1.55 }}>
				{body}{' '}
				{recovered
					? t('tombstone.recovered')
					: t('tombstone.notRecovered')}
			</p>
			<div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
				{recovered ? (
					<button
						type="button"
						onClick={onOpenCopy}
						style={{
							padding: '7px 14px',
							borderRadius: '6px',
							border: '1px solid transparent',
							backgroundColor: theme.button.primary,
							color: theme.button.primaryText,
							font: 'inherit',
							cursor: 'pointer',
						}}>
						{t('tombstone.gotIt')}
					</button>
				) : null}
				<button
					type="button"
					onClick={onBack}
					style={{
						padding: '7px 14px',
						borderRadius: '6px',
						border: `1px solid ${theme.border}`,
						backgroundColor: theme.backgroundSecondary,
						color: theme.text,
						font: 'inherit',
						cursor: 'pointer',
					}}>
					{t('tombstone.back')}
				</button>
			</div>
		</div>
	)
}

export default TombstoneNotice
