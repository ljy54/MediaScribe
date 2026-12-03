import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { en, type TranslationDict, type TranslationKey } from '../locales/en'
import { zhCN } from '../locales/zh-CN'

export type AppLocale = 'zh-CN' | 'en'
export type TranslationParams = Record<string, string | number>

const STORAGE_KEY = 'app-locale'
const DEFAULT_LOCALE: AppLocale = 'zh-CN'

const DICTIONARIES: Record<AppLocale, TranslationDict> = {
	'zh-CN': zhCN,
	en,
}

function readStoredLocale(): AppLocale {
	try {
		const raw = localStorage.getItem(STORAGE_KEY)
		if (raw === 'zh-CN' || raw === 'en') return raw
	} catch {
		/* storage disabled in restricted browser context */
	}
	return DEFAULT_LOCALE
}

let currentLocale: AppLocale = readStoredLocale()

export function getLocale(): AppLocale {
	return currentLocale
}

export function formatMessage(template: string, params?: TranslationParams): string {
	if (!params) return template
	return template.replace(/\{(\w+)\}/g, (whole, key: string) => (key in params ? String(params[key]) : whole))
}

export function translate(key: TranslationKey, params?: TranslationParams, locale: AppLocale = currentLocale): string {
	const dict = DICTIONARIES[locale] ?? DICTIONARIES[DEFAULT_LOCALE]
	return formatMessage(dict[key] ?? en[key], params)
}

export function translateLanguageName(name: string, locale: AppLocale = currentLocale): string {
	const key = `lang.${name}` as TranslationKey
	const dict = DICTIONARIES[locale] ?? DICTIONARIES[DEFAULT_LOCALE]
	return key in dict ? dict[key] : name
}

export function translateJobStatus(status: string, locale: AppLocale = currentLocale): string {
	const normalized = status.toUpperCase()
	const key = `jobStatus.${normalized}` as TranslationKey
	const dict = DICTIONARIES[locale] ?? DICTIONARIES[DEFAULT_LOCALE]
	return key in dict ? dict[key] : status
}

interface LocaleContextType {
	locale: AppLocale
	setLocale: (locale: AppLocale) => void
	toggleLocale: () => void
	t: (key: TranslationKey, params?: TranslationParams) => string
}

export const LocaleContext = createContext<LocaleContextType | undefined>(undefined)

export const LocaleProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
	const [locale, setLocaleState] = useState<AppLocale>(() => {
		const initial = readStoredLocale()
		currentLocale = initial
		return initial
	})

	useEffect(() => {
		currentLocale = locale
		document.documentElement.lang = locale
		try {
			localStorage.setItem(STORAGE_KEY, locale)
		} catch {
			/* ignore storage errors */
		}
	}, [locale])

	useEffect(() => {
		const onStorage = (event: StorageEvent) => {
			if (event.key !== STORAGE_KEY) return
			if (event.newValue === 'zh-CN' || event.newValue === 'en') {
				currentLocale = event.newValue
				setLocaleState(event.newValue)
			}
		}
		window.addEventListener('storage', onStorage)
		return () => window.removeEventListener('storage', onStorage)
	}, [])

	const setLocale = useCallback((next: AppLocale) => {
		currentLocale = next
		setLocaleState(next)
	}, [])

	const toggleLocale = useCallback(() => {
		setLocaleState((prev) => {
			const next: AppLocale = prev === 'zh-CN' ? 'en' : 'zh-CN'
			currentLocale = next
			return next
		})
	}, [])

	const t = useCallback(
		(key: TranslationKey, params?: TranslationParams) => translate(key, params, locale),
		[locale],
	)

	const contextValue = useMemo(
		() => ({ locale, setLocale, toggleLocale, t }),
		[locale, setLocale, toggleLocale, t],
	)

	return <LocaleContext.Provider value={contextValue}>{children}</LocaleContext.Provider>
}

export const useLocale = (): LocaleContextType => {
	const context = useContext(LocaleContext)
	if (!context) {
		throw new Error('useLocale must be used within a LocaleProvider')
	}
	return context
}
