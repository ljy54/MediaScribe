import React, { useState, useMemo } from 'react'
import { useLocale } from '../contexts/LocaleContext'
import type { TranslationKey } from '../locales/en'
import { AppTheme, lightTheme, darkTheme } from '../styles/theme'

interface FeedbackComponentProps {
	submittedTypes: string[]
	onFeedbackToggle: (type: string, isSelected: boolean) => Promise<void>
	onSuggestionSubmit: (suggestionText: string) => Promise<void>
	theme: 'light' | 'dark'
}

type ChipColor = 'green' | 'yellow' | 'red'

interface FeedbackOption {
	type: string
	labelKey: TranslationKey
	color: ChipColor
}

const feedbackOptions: FeedbackOption[] = [
	{ type: 'accurate', labelKey: 'feedback.opt.accurate', color: 'green' },
	{ type: 'well_structured', labelKey: 'feedback.opt.well_structured', color: 'green' },
	{ type: 'too_short', labelKey: 'feedback.opt.too_short', color: 'yellow' },
	{ type: 'too_detailed', labelKey: 'feedback.opt.too_detailed', color: 'yellow' },
	{ type: 'missed_key_points', labelKey: 'feedback.opt.missed_key_points', color: 'yellow' },
	{ type: 'confusing', labelKey: 'feedback.opt.confusing', color: 'red' },
	{ type: 'inaccurate', labelKey: 'feedback.opt.inaccurate', color: 'red' },
	{ type: 'hallucinated', labelKey: 'feedback.opt.hallucinated', color: 'red' },
]

const FeedbackComponent: React.FC<FeedbackComponentProps> = ({ submittedTypes, onFeedbackToggle, onSuggestionSubmit, theme }) => {
	const { t } = useLocale()
	const [suggestion, setSuggestion] = useState('')
	const [isSuggestionSubmitted, setIsSuggestionSubmitted] = useState(false)
	const [isSubmittingSuggestion, setIsSubmittingSuggestion] = useState(false)
	const [showChipConfirmation, setShowChipConfirmation] = useState(false)

	const currentThemeColors: AppTheme = theme === 'light' ? lightTheme : darkTheme

	const chipColors: Record<ChipColor, { border: string; hoverBg: string; selectedBg: string }> = useMemo(
		() => ({
			green: {
				border: theme === 'light' ? '#22c55e' : '#4ade80',
				hoverBg: theme === 'light' ? '#f0fdf4' : '#143623',
				selectedBg: theme === 'light' ? '#dcfce7' : '#166534',
			},
			yellow: {
				border: theme === 'light' ? '#f59e0b' : '#facc15',
				hoverBg: theme === 'light' ? '#fefce8' : '#422006',
				selectedBg: theme === 'light' ? '#fef9c3' : '#b45309',
			},
			red: {
				border: theme === 'light' ? '#ef4444' : '#f87171',
				hoverBg: theme === 'light' ? '#fef2f2' : '#450a0a',
				selectedBg: theme === 'light' ? '#fee2e2' : '#b91c1c',
			},
		}),
		[theme],
	)

	const handleTypeToggle = async (type: string) => {
		const isCurrentlySelected = submittedTypes.includes(type)
		await onFeedbackToggle(type, !isCurrentlySelected)

		// Show confirmation only when ADDING feedback (not removing)
		if (!isCurrentlySelected) {
			setShowChipConfirmation(true)
			setTimeout(() => setShowChipConfirmation(false), 3000)
		}
	}

	const handleSuggestionSubmit = async (e: React.FormEvent) => {
		e.preventDefault()
		if (suggestion.trim() === '' || isSubmittingSuggestion) {
			return
		}
		setIsSubmittingSuggestion(true)
		await onSuggestionSubmit(suggestion.trim())
		setIsSubmittingSuggestion(false)
		setIsSuggestionSubmitted(true)
		setSuggestion('')
		setTimeout(() => setIsSuggestionSubmitted(false), 4000)
	}

	return (
		<div
			style={{
				padding: '10px 12px',
				margin: '12px 0',
				backgroundColor: 'transparent',
				border: `1px solid ${currentThemeColors.border}`,
				borderRadius: '8px',
			}}>
			<div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', minHeight: '20px' }}>
				<p style={{ margin: '0 0 12px 0', fontWeight: '500', fontSize: '13px', color: currentThemeColors.text }}>{t('feedback.prompt')}</p>
				{showChipConfirmation && <div style={{ color: currentThemeColors.text, fontWeight: 500, fontSize: '14px' }}>{t('feedback.thanks')}</div>}
			</div>

			<div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', marginBottom: '10px' }}>
				{feedbackOptions.map((opt) => {
					const colorSet = chipColors[opt.color]
					const isSelected = submittedTypes.includes(opt.type)
					return (
						<button
							key={opt.type}
							onClick={() => handleTypeToggle(opt.type)}
							style={{
								padding: '4px 10px',
								border: `1.5px solid ${colorSet.border}`,
								borderRadius: '16px',
								backgroundColor: isSelected ? colorSet.selectedBg : 'transparent',
								color: isSelected ? currentThemeColors.text : colorSet.border,
								fontWeight: '500',
								fontSize: '13px',
								cursor: 'pointer',
								transition: 'background-color 0.2s ease, color 0.2s ease',
							}}
							onMouseEnter={(e) => {
								if (!isSelected) e.currentTarget.style.backgroundColor = colorSet.hoverBg
							}}
							onMouseLeave={(e) => {
								if (!isSelected) e.currentTarget.style.backgroundColor = 'transparent'
							}}>
							{t(opt.labelKey)}
						</button>
					)
				})}
			</div>

			<form onSubmit={handleSuggestionSubmit} style={{ display: 'flex', alignItems: 'center', gap: '8px', marginTop: '8px' }}>
				<input
					type="text"
					value={suggestion}
					onChange={(e) => setSuggestion(e.target.value)}
					placeholder={t('feedback.placeholder')}
					style={{
						flexGrow: 1,
						padding: '5px 8px',
						border: `1px solid ${currentThemeColors.input.border}`,
						borderRadius: '8px',
						backgroundColor: currentThemeColors.input.background,
						color: currentThemeColors.text,
						fontSize: '13px',
					}}
				/>
				{isSuggestionSubmitted ? (
					<div style={{ color: currentThemeColors.text, fontWeight: 500, fontSize: '13px', flexShrink: 0 }}>{t('feedback.thanksSuggestion')}</div>
				) : (
					suggestion.trim() && (
						<button
							type="submit"
							style={{
								flexShrink: 0,
								padding: '5px 12px',
								border: 'none',
								borderRadius: '8px',
								backgroundColor: currentThemeColors.button.primary,
								color: currentThemeColors.button.primaryText,
								fontSize: '13px',
								fontWeight: '500',
								cursor: isSubmittingSuggestion ? 'not-allowed' : 'pointer',
								transition: 'background-color 0.2s, opacity 0.2s',
								opacity: isSubmittingSuggestion ? 0.6 : 1,
							}}
							disabled={isSubmittingSuggestion}>
							{isSubmittingSuggestion ? t('feedback.submitting') : t('feedback.submit')}
						</button>
					)
				)}
			</form>
		</div>
	)
}

export default FeedbackComponent
