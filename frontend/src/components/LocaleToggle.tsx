import React from 'react'
import { useLocale } from '../contexts/LocaleContext'
import { useTheme } from '../contexts/ThemeContext'
import { darkTheme, lightTheme } from '../styles/theme'

interface LocaleToggleProps {
	style?: React.CSSProperties
	/** Use 'workspace' inside `.workspace-bar` so it inherits workspace.css button styling. */
	variant?: 'themed' | 'workspace'
}

const LocaleToggle: React.FC<LocaleToggleProps> = ({ style, variant = 'themed' }) => {
	const { locale, toggleLocale, t } = useLocale()
	const { theme } = useTheme()
	const colors = theme === 'light' ? lightTheme : darkTheme

	if (variant === 'workspace') {
		return (
			<button
				type="button"
				className="workspace-plain"
				onClick={toggleLocale}
				title={t('common.switchLanguage')}
				aria-label={t('common.switchLanguage')}
				style={{ fontSize: '13px', fontWeight: 500, whiteSpace: 'nowrap', ...style }}>
				{locale === 'zh-CN' ? 'EN / 中' : '中 / EN'}
			</button>
		)
	}

	return (
		<button
			type="button"
			onClick={toggleLocale}
			title={t('common.switchLanguage')}
			aria-label={t('common.switchLanguage')}
			style={{
				padding: '6px 9px',
				border: `1px solid ${colors.border}`,
				borderRadius: '6px',
				backgroundColor: colors.backgroundSecondary,
				color: colors.secondaryText,
				cursor: 'pointer',
				display: 'inline-flex',
				alignItems: 'center',
				justifyContent: 'center',
				fontSize: '12px',
				fontWeight: 600,
				fontFamily: 'inherit',
				lineHeight: 1.2,
				transition: 'background-color 0.2s ease',
				whiteSpace: 'nowrap',
				...style,
			}}
			onMouseEnter={(e) => (e.currentTarget.style.backgroundColor = colors.background)}
			onMouseLeave={(e) => (e.currentTarget.style.backgroundColor = colors.backgroundSecondary)}>
			{locale === 'zh-CN' ? 'EN' : '中文'}
		</button>
	)
}

export default LocaleToggle
