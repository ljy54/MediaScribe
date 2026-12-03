import React, { useEffect } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import LocaleToggle from '../components/LocaleToggle'
import ThemeToggle from '../components/ThemeToggle'
import { useLocale } from '../contexts/LocaleContext'
import { useTheme } from '../contexts/ThemeContext'
import { AppTheme, lightTheme, darkTheme } from '../styles/theme'
import { LEGAL_UPDATED, RETENTION_DAYS } from '../legal/operator'

/**
 * Privacy notice and terms on one page.
 *
 * Written to be read, not to impress: short sections, plain words, and the
 * facts of how this app actually works. Anything about the operator comes
 * from `legal/operator.ts`, so the text here never has to change for a new
 * deployment.
 */

const Section: React.FC<{ id: string; title: string; theme: AppTheme; children: React.ReactNode }> = ({ id, title, theme, children }) => (
	<section id={id} style={{ marginTop: '36px', scrollMarginTop: '24px' }}>
		<h2 style={{ fontSize: '20px', fontWeight: 600, margin: '0 0 12px', color: theme.text }}>{title}</h2>
		{children}
	</section>
)

const H3: React.FC<{ children: React.ReactNode }> = ({ children }) => <h3 style={{ fontSize: '15px', fontWeight: 600, margin: '18px 0 6px' }}>{children}</h3>

export default function Legal() {
	const { t: tr } = useLocale()
	const { theme } = useTheme()
	const t: AppTheme = theme === 'light' ? lightTheme : darkTheme
	const navigate = useNavigate()
	const { hash } = useLocation()

	useEffect(() => {
		document.body.style.backgroundColor = t.background
	}, [t.background])

	// Jump to the section named in the hash once the page has rendered.
	useEffect(() => {
		if (!hash) return
		document.getElementById(hash.slice(1))?.scrollIntoView()
	}, [hash])

	const p: React.CSSProperties = { margin: '0 0 10px', lineHeight: 1.6 }
	const ul: React.CSSProperties = { margin: '0 0 10px', paddingLeft: '20px', lineHeight: 1.6 }
	const muted: React.CSSProperties = { color: t.secondaryText }
	const link: React.CSSProperties = { color: t.button.primary }
	const nav: React.CSSProperties = { ...link, textDecoration: 'none', fontSize: '14px' }

	return (
		<div className="page-container" style={{ padding: '12px 24px 24px', maxWidth: 720, margin: '0 auto', color: t.text, fontSize: '15px' }}>
			<div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', margin: '12px 0 24px' }}>
				<button
					onClick={() => navigate(-1)}
					style={{
						background: 'none',
						border: 'none',
						cursor: 'pointer',
						color: t.secondaryText,
						fontSize: '15px',
						padding: 0,
						font: 'inherit',
					}}>
					{tr('common.back')}
				</button>
				<div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
					<LocaleToggle />
					<ThemeToggle />
				</div>
			</div>

			<h1 style={{ fontSize: '26px', fontWeight: 600, margin: '0 0 6px' }}>{tr('legal.pageTitle')}</h1>
			<p style={{ ...p, ...muted }}>{tr('legal.lastUpdated', { date: LEGAL_UPDATED })}</p>
			<p style={{ ...p, display: 'flex', gap: '16px', flexWrap: 'wrap' }}>
				<a href="#privacy" style={nav}>
					{tr('legal.navPrivacy')}
				</a>
				<a href="#terms" style={nav}>
					{tr('legal.navTerms')}
				</a>
			</p>

			{/* ───────────────────────────── PRIVACY ───────────────────────────── */}
			<Section id="privacy" title={tr('legal.navPrivacy')} theme={t}>
				<p style={p}>{tr('legal.privacyIntro')}</p>

				<H3>{tr('legal.h3Responsible')}</H3>
				<p style={p}>{tr('legal.pResponsible')}</p>

				<H3>{tr('legal.h3TwoWays')}</H3>
				<p style={p}>
					<strong>{tr('legal.localModeStrong')}</strong> {tr('legal.localModeDesc')}
				</p>
				<p style={p}>
					<strong>{tr('legal.cloudModeStrong')}</strong> {tr('legal.cloudModeDesc')}
				</p>

				<H3>{tr('legal.h3WhatWeProcess')}</H3>
				<ul style={ul}>
					<li>{tr('legal.processItem1')}</li>
					<li>{tr('legal.processItem2')}</li>
					<li>{tr('legal.processItem3')}</li>
					<li>{tr('legal.processItem4')}</li>
					<li>{tr('legal.processItem5')}</li>
				</ul>
				<p style={p}>{tr('legal.processAccounts')}</p>

				<H3>{tr('legal.h3WhoSees')}</H3>
				<ul style={ul}>
					<li>{tr('legal.whoItem1')}</li>
					<li>{tr('legal.whoItem2')}</li>
					<li>{tr('legal.whoItem3')}</li>
					<li>{tr('legal.whoItem4')}</li>
				</ul>

				<H3>{tr('legal.h3Retention')}</H3>
				<ul style={ul}>
					<li>
						{tr('legal.retentionItem1Pre')}
						<strong>{tr('legal.retentionItem1Strong')}</strong>
						{tr('legal.retentionItem1Post', { days: RETENTION_DAYS })}
					</li>
					<li>{tr('legal.retentionItem2')}</li>
					<li>{tr('legal.retentionItem3')}</li>
					<li>{tr('legal.retentionItem4')}</li>
				</ul>

				<H3>{tr('legal.h3LegalBasis')}</H3>
				<p style={p}>{tr('legal.pLegalBasis')}</p>

				<H3>{tr('legal.h3Cookies')}</H3>
				<p style={p}>{tr('legal.pCookies')}</p>

				<H3>{tr('legal.h3Rights')}</H3>
				<p style={p}>{tr('legal.pRights')}</p>

				<H3>{tr('legal.h3Age')}</H3>
				<p style={p}>{tr('legal.pAge')}</p>
			</Section>

			{/* ───────────────────────────── TERMS ───────────────────────────── */}
			<Section id="terms" title={tr('legal.navTerms')} theme={t}>
				<p style={p}>{tr('legal.termsIntro')}</p>
				<ul style={ul}>
					<li>
						<strong>{tr('legal.terms1Strong')}</strong> {tr('legal.terms1Rest')}
					</li>
					<li>
						<strong>{tr('legal.terms2Strong')}</strong> {tr('legal.terms2Rest')}
					</li>
					<li>
						<strong>{tr('legal.terms3Strong')}</strong> {tr('legal.terms3Rest')}
					</li>
					<li>
						<strong>{tr('legal.terms4Strong')}</strong> {tr('legal.terms4Rest')}
					</li>
					<li>
						<strong>{tr('legal.terms5Strong')}</strong> {tr('legal.terms5Rest')}
					</li>
					<li>
						<strong>{tr('legal.terms6Strong')}</strong> {tr('legal.terms6Rest')}
					</li>
					<li>{tr('legal.terms7')}</li>
				</ul>
			</Section>
		</div>
	)
}
