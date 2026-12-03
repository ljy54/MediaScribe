import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { translate } from './LocaleContext'
import { workspaceApi, type Account, type Team } from '../api/workspaces'
import { getApiAccount, setApiAccount, setApiWorkspace } from '../utils/api'
import { terminateSummaryWorker } from '../ondevice/summary/worker'

interface WorkspaceState {
	account: Account | null
	team: Team | null
	loading: boolean
	error: string
	canEdit: boolean
	canManage: boolean
	mediaBusy: boolean
	setMediaBusy: (busy: boolean) => void
	loadAccount: () => Promise<void>
	updateSession: (account: Account | null) => void
	selectTeam: (team: Team) => void
}
const WorkspaceContext = createContext<WorkspaceState | null>(null)
const STORAGE_KEY = 'mediascribe.active_workspace'
const SESSION_CHANGE_KEY = 'mediascribe.session_change'

export function WorkspaceProvider({ children }: { children: ReactNode }) {
	const [account, setAccount] = useState<Account | null>(null)
	const [team, setTeam] = useState<Team | null>(null)
	const [loading, setLoading] = useState(true)
	const [mediaBusy, setMediaBusy] = useState(false)
	const [error, setError] = useState('')
	const accountLoad = useRef(0)

	function selectTeam(next: Team) {
		sessionStorage.setItem(STORAGE_KEY, next.id)
		setApiWorkspace(next.id)
		setTeam(next)
	}

	function applyAccount(next: Account | null) {
		const nextId = next?.id ?? null
		if (getApiAccount() !== nextId) {
			terminateSummaryWorker()
			setApiAccount(nextId)
		}
		setAccount(next)
		const saved = sessionStorage.getItem(STORAGE_KEY)
		const selected = next?.teams.find(item => item.id === saved) ?? next?.teams[0]
		if (selected) selectTeam(selected)
		else {
			setApiWorkspace(null)
			setTeam(null)
		}
	}

	async function loadAccount() {
		const sequence = ++accountLoad.current
		setError('')
		try {
			const profile = await workspaceApi<Account>('/auth/me')
			if (sequence === accountLoad.current) applyAccount(profile)
		} catch (failure) {
			if (sequence === accountLoad.current && (!(failure instanceof Error) || !/sign in|session/i.test(failure.message))) {
				setError(failure instanceof Error ? failure.message : translate('nav.contactWorkspaceFailed'))
			}
		} finally {
			if (sequence === accountLoad.current) setLoading(false)
		}
	}

	function updateSession(next: Account | null) {
		accountLoad.current += 1
		applyAccount(next)
		setLoading(false)
		setError('')
		try {
			// Session cookies are shared by tabs. Recheck before showing the
			// previous account's local data under a new session.
			localStorage.setItem(SESSION_CHANGE_KEY, crypto.randomUUID())
		} catch {
			// Storage can be unavailable in a restricted browser context.
		}
	}

	useEffect(() => {
		const expire = () => applyAccount(null)
		const sessionChanged = (event: StorageEvent) => {
			if (event.key !== SESSION_CHANGE_KEY) return
			setLoading(true)
			applyAccount(null)
			void loadAccount()
		}
		window.addEventListener('mediascribe-session-expired', expire)
		window.addEventListener('storage', sessionChanged)
		void loadAccount()
		return () => {
			accountLoad.current += 1
			window.removeEventListener('mediascribe-session-expired', expire)
			window.removeEventListener('storage', sessionChanged)
		}
		// The account endpoint establishes the initial session for this tab.
	}, [])

	const canManage = team?.role === 'OWNER' || team?.role === 'ADMIN'
	const canEdit = canManage || team?.role === 'EDITOR'
	return <WorkspaceContext.Provider value={{ account, team, loading, error, canEdit, canManage, mediaBusy, setMediaBusy, loadAccount, updateSession, selectTeam }}>
		{children}
	</WorkspaceContext.Provider>
}

export function useWorkspace() {
	const context = useContext(WorkspaceContext)
	if (!context) throw new Error('WorkspaceProvider is required.')
	return context
}

export function useActiveWorkspace() {
	const workspace = useWorkspace()
	const { account, team } = workspace
	if (!account || !team) throw new Error('An active workspace is required.')
	return { ...workspace, account, team }
}
