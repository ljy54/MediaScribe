import React from 'react'
import { Link } from 'react-router-dom'
import { useLocale } from '../contexts/LocaleContext'
import { AppTheme } from '../styles/theme'
import IcpNotice, { ICP_BEIAN } from './IcpNotice'

/**
 * The one line every page ends with. Small, grey, out of the way — but on
 * every page, because the person who most needs the privacy notice is the
 * one who landed on a shared summary and has never seen the record screen.
 */
const LegalFooter: React.FC<{ theme: AppTheme; style?: React.CSSProperties }> = ({ theme, style }) => {
	const { t } = useLocale()
	const link: React.CSSProperties = { color: theme.secondaryText, textDecoration: 'none' }
	return (
		<footer
			style={{
				marginTop: '40px',
				paddingBottom: '16px',
				textAlign: 'center',
				fontSize: '12px',
				color: theme.secondaryText,
				...style,
			}}>
			<Link to="/legal#privacy" style={link}>
				{t('legal.privacy')}
			</Link>
			<span style={{ margin: '0 8px' }}>·</span>
			<Link to="/legal#terms" style={link}>
				{t('legal.terms')}
			</Link>
			{ICP_BEIAN && (
				<>
					<span style={{ margin: '0 8px' }}>·</span>
					<IcpNotice />
				</>
			)}
		</footer>
	)
}

export default LegalFooter
