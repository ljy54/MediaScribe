import React, { useEffect, useRef } from 'react'
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import { AppTheme } from '../styles/theme'

/** Read-only rendered markdown, styled like the editor's output. */
export function renderMarkdown(markdown: string): string {
    return DOMPurify.sanitize(marked.parse(markdown, { async: false }), { USE_PROFILES: { html: true } })
}

export const MarkdownView: React.FC<{ markdown: string; theme: AppTheme }> = ({ markdown, theme }) => {
	const ref = useRef<HTMLDivElement>(null)
	useEffect(() => {
		if (!ref.current) return
		ref.current.innerHTML = renderMarkdown(markdown || '')
		const first = ref.current.firstElementChild as HTMLElement | null
		if (first) first.style.marginTop = '0'
	}, [markdown])
	return <div ref={ref} className="markdown-content" style={{ lineHeight: 1.5, fontSize: '16px', color: theme.text }} />
}

export default MarkdownView
