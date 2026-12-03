import { useWorkspace } from '../contexts/WorkspaceContext'
import React, { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useLocale } from '../contexts/LocaleContext'
import ThemeToggle from '../components/ThemeToggle'
import LegalFooter from '../components/LegalFooter'
import Spinner from '../components/Spinner'
import { useTheme } from '../contexts/ThemeContext'
import { AppTheme, darkTheme, lightTheme } from '../styles/theme'
import {
	createGlossary,
	deleteGlossary,
	deleteGlossaryTerm,
	fetchGlossaries,
	fetchGlossary,
	type GlossaryDetail,
	type GlossaryItem,
	glossaryExportUrl,
	importGlossaryTerms,
	upsertGlossaryTerm,
} from '../api/jobs'

export default function Glossaries() {
	const { t } = useLocale()
	const navigate = useNavigate()
	const { canEdit } = useWorkspace()
	const { theme } = useTheme()
	const colors: AppTheme = theme === 'light' ? lightTheme : darkTheme

	const [glossaries, setGlossaries] = useState<GlossaryItem[]>([])
	const [selectedId, setSelectedId] = useState<string | null>(null)
	const [selected, setSelected] = useState<GlossaryDetail | null>(null)
	const [loading, setLoading] = useState(true)
	const [busy, setBusy] = useState(false)
	const [error, setError] = useState<string | null>(null)
	const [notice, setNotice] = useState<string | null>(null)

	// New glossary form
	const [name, setName] = useState('')
	const [sourceLang, setSourceLang] = useState('zh')
	const [targetLang, setTargetLang] = useState('en')
	const [description, setDescription] = useState('')

	// New/upsert term form
	const [termSource, setTermSource] = useState('')
	const [termTarget, setTermTarget] = useState('')
	const [termPriority, setTermPriority] = useState(100)
	const [termCaseSensitive, setTermCaseSensitive] = useState(false)
	const [termNotes, setTermNotes] = useState('')

	const loadList = useCallback(async (preferId?: string | null) => {
		try {
			const items = await fetchGlossaries()
			setGlossaries(items)
			const targetId = items.find(item => item.id === (preferId ?? selectedId))?.id ?? items[0]?.id ?? null
			setSelectedId(targetId)
			if (targetId) {
				setSelected(await fetchGlossary(targetId))
			} else {
				setSelected(null)
			}
			setError(null)
		} catch (err) {
			setError(err instanceof Error ? err.message : t('glossary.loadListError'))
		} finally {
			setLoading(false)
		}
	}, [selectedId, t])

	useEffect(() => {
		void loadList()
	}, [])

	const selectGlossary = async (id: string) => {
		setSelectedId(id)
		setBusy(true)
		setError(null)
		try {
			setSelected(await fetchGlossary(id))
		} catch (err) {
			setError(err instanceof Error ? err.message : t('glossary.loadOneError'))
		} finally {
			setBusy(false)
		}
	}

	const handleCreateGlossary = async (e: React.FormEvent) => {
		e.preventDefault()
		if (!name.trim()) return
		setBusy(true)
		setError(null)
		setNotice(null)
		try {
			const created = await createGlossary({
				name: name.trim(),
				source_lang: sourceLang.trim() || 'auto',
				target_lang: targetLang.trim() || 'en',
				description: description.trim() || undefined,
			})
			setName('')
			setDescription('')
			await loadList(created.id)
			setNotice(t('glossary.created', { name: created.name }))
		} catch (err) {
			setError(err instanceof Error ? err.message : t('glossary.createError'))
		} finally {
			setBusy(false)
		}
	}

	const handleDeleteGlossary = async (id: string) => {
		if (!window.confirm(t('glossary.deleteConfirm'))) return
		setBusy(true)
		setError(null)
		try {
			await deleteGlossary(id)
			await loadList(null)
			setNotice(t('glossary.deleted'))
		} catch (err) {
			setError(err instanceof Error ? err.message : t('glossary.deleteError'))
		} finally {
			setBusy(false)
		}
	}

	const handleUpsertTerm = async (e: React.FormEvent) => {
		e.preventDefault()
		if (!selected || !termSource.trim() || !termTarget.trim()) return
		setBusy(true)
		setError(null)
		setNotice(null)
		try {
			await upsertGlossaryTerm(selected.id, {
				source_term: termSource.trim(),
				target_term: termTarget.trim(),
				priority: termPriority,
				case_sensitive: termCaseSensitive,
				notes: termNotes.trim() || undefined,
			})
			setTermSource('')
			setTermTarget('')
			setTermNotes('')
			await loadList(selected.id)
			setNotice(t('glossary.termSaved'))
		} catch (err) {
			setError(err instanceof Error ? err.message : t('glossary.termSaveError'))
		} finally {
			setBusy(false)
		}
	}

	const handleDeleteTerm = async (termId: number) => {
		if (!selected) return
		setBusy(true)
		setError(null)
		try {
			await deleteGlossaryTerm(selected.id, termId)
			await loadList(selected.id)
		} catch (err) {
			setError(err instanceof Error ? err.message : t('glossary.termDeleteError'))
		} finally {
			setBusy(false)
		}
	}

	const handleImportFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
		const file = e.target.files?.[0]
		e.target.value = ''
		if (!file || !selected) return
		setBusy(true)
		setError(null)
		setNotice(null)
		try {
			const res = await importGlossaryTerms(selected.id, file)
			await loadList(selected.id)
			setNotice(t('glossary.imported', { imported: res.imported, created: res.created, updated: res.updated, skipped: res.skipped, version: res.version }))
		} catch (err) {
			setError(err instanceof Error ? err.message : t('glossary.importError'))
		} finally {
			setBusy(false)
		}
	}

	const cardStyle: React.CSSProperties = {
		backgroundColor: colors.background,
		border: `1px solid ${colors.border}`,
		borderRadius: 12,
		padding: '14px 16px',
		marginBottom: 14,
	}

	const inputStyle: React.CSSProperties = {
		padding: '6px 10px',
		borderRadius: 6,
		border: `1px solid ${colors.input.border}`,
		backgroundColor: colors.input.background,
		color: colors.input.text,
		fontSize: 13,
		fontFamily: 'inherit',
	}

	const btnStyle = (primary = false, disabled = false): React.CSSProperties => ({
		padding: '6px 12px',
		borderRadius: 6,
		border: primary ? 'none' : `1px solid ${colors.border}`,
		backgroundColor: primary ? colors.button.primary : colors.backgroundSecondary,
		color: primary ? colors.button.primaryText : colors.text,
		fontSize: 13,
		fontWeight: 500,
		fontFamily: 'inherit',
		cursor: disabled ? 'not-allowed' : 'pointer',
		opacity: disabled ? 0.5 : 1,
	})

	return (
		<div className="page-container" style={{ maxWidth: 960, margin: '0 auto', padding: '14px 20px 32px', color: colors.text }}>
			<div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
				<div style={{ display: 'flex', gap: 10 }}>
					<button type="button" onClick={() => navigate('/record')} style={btnStyle()}>{t('glossary.recordBtn')}</button>
					<button type="button" onClick={() => navigate('/dashboard')} style={btnStyle()}>{t('glossary.dashboardBtn')}</button>
				</div>
				<ThemeToggle />
			</div>

			<h1 style={{ margin: '0 0 12px', fontSize: 24, fontFamily: "'Jost Variable', Jost, sans-serif" }}>
				{t('glossary.title')}
			</h1>

			{error && <p role="alert" style={{ color: colors.button.danger }}>{error}</p>}
			{notice && <p role="status" style={{ color: colors.button.primary }}>{notice}</p>}

			{canEdit && <div style={cardStyle}>
				<h2 style={{ margin: '0 0 10px', fontSize: 16 }}>{t('glossary.createTitle')}</h2>
				<form onSubmit={handleCreateGlossary} style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
					<input
						type="text"
						placeholder={t('glossary.namePlaceholder')}
						value={name}
						onChange={(e) => setName(e.target.value)}
						style={{ ...inputStyle, flex: 2, minWidth: 180 }}
					/>
					<input
						type="text"
						placeholder={t('glossary.sourcePlaceholder')}
						value={sourceLang}
						onChange={(e) => setSourceLang(e.target.value)}
						style={{ ...inputStyle, width: 80 }}
					/>
					<input
						type="text"
						placeholder={t('glossary.targetPlaceholder')}
						value={targetLang}
						onChange={(e) => setTargetLang(e.target.value)}
						style={{ ...inputStyle, width: 80 }}
					/>
					<input
						type="text"
						placeholder={t('glossary.descPlaceholder')}
						value={description}
						onChange={(e) => setDescription(e.target.value)}
						style={{ ...inputStyle, flex: 2, minWidth: 160 }}
					/>
					<button type="submit" disabled={busy || !name.trim()} style={btnStyle(true, busy || !name.trim())}>
						{t('glossary.createBtn')}
					</button>
				</form>
			</div>}

			{loading ? (
				<p style={{ display: 'flex', alignItems: 'center', gap: 8 }}><Spinner label={t('glossary.loadingAria')} /> {t('common.loading')}</p>
			) : (
				<div style={{ display: 'grid', gridTemplateColumns: 'minmax(220px, 280px) 1fr', gap: 14, alignItems: 'start' }}>
					<div style={cardStyle}>
						<h2 style={{ margin: '0 0 10px', fontSize: 15 }}>{t('glossary.listTitle', { count: glossaries.length })}</h2>
						{glossaries.length === 0 ? (
							<p style={{ color: colors.secondaryText, fontSize: 13 }}>{t('glossary.emptyList')}</p>
						) : (
							<div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
								{glossaries.map((g) => (
									<div
										key={g.id}
										style={{
											display: 'flex',
											justifyContent: 'space-between',
											alignItems: 'center',
											padding: '8px 10px',
											borderRadius: 8,
											border: `1px solid ${selected?.id === g.id ? colors.button.primary : colors.border}`,
											backgroundColor: selected?.id === g.id ? 'rgba(34, 197, 94, 0.08)' : colors.backgroundSecondary,
										}}>
										<button
											type="button"
											onClick={() => void selectGlossary(g.id)}
											style={{ background: 'none', border: 'none', padding: 0, textAlign: 'left', color: colors.text, cursor: 'pointer', flex: 1, fontFamily: 'inherit' }}>
											<div style={{ fontWeight: 600, fontSize: 13 }}>{g.name}</div>
											<div style={{ fontSize: 11, color: colors.secondaryText }}>
												{g.source_lang} → {g.target_lang} · {t('glossary.termCount', { count: g.term_count })} · v{g.version}
											</div>
										</button>
										{canEdit && <button type="button" disabled={busy} onClick={() => void handleDeleteGlossary(g.id)} title={t('glossary.deleteTitle')} style={{ ...btnStyle(false, busy), padding: '3px 7px', fontSize: 11 }}>
											✕
										</button>}
									</div>
								))}
							</div>
						)}
					</div>

					<div style={cardStyle}>
						{!selected ? (
							<p style={{ color: colors.secondaryText, fontSize: 14 }}>{t('glossary.selectPrompt')}</p>
						) : (
							<>
								<div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 10, marginBottom: 12 }}>
									<div>
										<h2 style={{ margin: 0, fontSize: 17 }}>{selected.name} (v{selected.version})</h2>
										<div style={{ fontSize: 12, color: colors.secondaryText }}>
											{selected.source_lang} → {selected.target_lang}
											{selected.description ? ` · ${selected.description}` : ''}
										</div>
									</div>
									<div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
										{canEdit && <label style={{ ...btnStyle(false, busy), display: 'inline-block' }}>
											{t('glossary.importBtn')}
											<input type="file" accept=".csv,.xlsx" onChange={handleImportFile} style={{ display: 'none' }} />
										</label>}
										<a href={glossaryExportUrl(selected.id, 'csv')} download style={{ ...btnStyle(), textDecoration: 'none' }}>{t('glossary.exportCsv')}</a>
										<a href={glossaryExportUrl(selected.id, 'xlsx')} download style={{ ...btnStyle(), textDecoration: 'none' }}>{t('glossary.exportXlsx')}</a>
									</div>
								</div>

								{canEdit && <form onSubmit={handleUpsertTerm} style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 12, alignItems: 'center' }}>
									<input
										type="text"
										placeholder={t('glossary.sourceTermPlaceholder')}
										value={termSource}
										onChange={(e) => setTermSource(e.target.value)}
										style={{ ...inputStyle, flex: 1, minWidth: 130 }}
									/>
									<input
										type="text"
										placeholder={t('glossary.targetTermPlaceholder')}
										value={termTarget}
										onChange={(e) => setTermTarget(e.target.value)}
										style={{ ...inputStyle, flex: 1, minWidth: 150 }}
									/>
									<input
										type="number"
										title={t('glossary.priorityTitle')}
										value={termPriority}
										onChange={(e) => setTermPriority(Number(e.target.value))}
										style={{ ...inputStyle, width: 70 }}
									/>
									<label style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 12 }}>
										<input type="checkbox" checked={termCaseSensitive} onChange={(e) => setTermCaseSensitive(e.target.checked)} />
										{t('glossary.caseSensitive')}
									</label>
									<input
										type="text"
										placeholder={t('glossary.notesPlaceholder')}
										value={termNotes}
										onChange={(e) => setTermNotes(e.target.value)}
										style={{ ...inputStyle, width: 120 }}
									/>
									<button type="submit" disabled={busy || !termSource.trim() || !termTarget.trim()} style={btnStyle(true, busy || !termSource.trim() || !termTarget.trim())}>
										{t('glossary.addUpdateBtn')}
									</button>
								</form>}

								{selected.terms.length === 0 ? (
									<p style={{ color: colors.secondaryText, fontSize: 13 }}>{t('glossary.emptyTerms')}</p>
								) : (
									<div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
										{selected.terms.map((term) => (
											<div
												key={term.id}
												style={{
													display: 'flex',
													justifyContent: 'space-between',
													alignItems: 'center',
													gap: 10,
													padding: '8px 10px',
													borderRadius: 6,
													backgroundColor: colors.backgroundSecondary,
													fontSize: 13,
												}}>
												<div>
													<strong>{term.source_term}</strong> → <strong style={{ color: colors.button.primary }}>{term.target_term}</strong>
													<span style={{ marginLeft: 8, fontSize: 11, color: colors.secondaryText }}>
														{t('glossary.termMeta', { priority: term.priority })}<code>{term.normalized_source}</code>
														{term.case_sensitive ? ` · ${t('glossary.exactCase')}` : ''}
														{term.notes ? ` · ${term.notes}` : ''}
													</span>
												</div>
												<button type="button" disabled={busy} onClick={() => void handleDeleteTerm(term.id)} style={{ ...btnStyle(false, busy), padding: '3px 8px', fontSize: 11 }}>
													{t('common.remove')}
												</button>
											</div>
										))}
									</div>
								)}
							</>
						)}
					</div>
				</div>
			)}

			<LegalFooter theme={colors} />
		</div>
	)
}
