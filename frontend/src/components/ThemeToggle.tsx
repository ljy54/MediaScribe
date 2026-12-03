import React from 'react'
import { useLocale } from '../contexts/LocaleContext'
import { useTheme } from '../contexts/ThemeContext'
import { lightTheme, darkTheme } from '../styles/theme'
import { SunIcon, MoonIcon } from './Icons'

interface ThemeToggleProps {
	style?: React.CSSProperties
}

const ThemeToggle: React.FC<ThemeToggleProps> = ({ style }) => {
	const { theme, toggleTheme } = useTheme()
	const { t } = useLocale()
	const colors = theme === 'light' ? lightTheme : darkTheme

	return (
		<button
			onClick={toggleTheme}
			title={theme === 'light' ? t('theme.switchToDark') : t('theme.switchToLight')}
			style={{
				padding: '7px 9px',
				border: `1px solid ${colors.border}`,
				borderRadius: '6px',
				backgroundColor: colors.backgroundSecondary,
				color: colors.secondaryText,
				cursor: 'pointer',
				display: 'flex',
				alignItems: 'center',
				justifyContent: 'center',
				lineHeight: 1,
				transition: 'background-color 0.2s ease',
				...style,
			}}
			onMouseEnter={(e) => (e.currentTarget.style.backgroundColor = colors.background)}
			onMouseLeave={(e) => (e.currentTarget.style.backgroundColor = colors.backgroundSecondary)}>
			{theme === 'light' ? <MoonIcon /> : <SunIcon />}
		</button>
	)
}

export default ThemeToggle
