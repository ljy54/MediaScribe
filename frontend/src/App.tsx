import { Routes, Route, Navigate, Outlet } from 'react-router-dom'
import Record from './pages/Record'
import Summary from './pages/Summary'
import JobDetail from './pages/JobDetail'
import Glossaries from './pages/Glossaries'
import Dashboard from './pages/Dashboard'
import Legal from './pages/Legal'
import WorkspaceShell from './components/WorkspaceShell'
import WorkspaceSettings from './pages/WorkspaceSettings'
import SignIn from './pages/SignIn'
import Knowledge from './pages/Knowledge'
import SharedMedia from './pages/SharedMedia'
import { WorkspaceProvider } from './contexts/WorkspaceContext'
import './styles/workspace.css'
import './styles/knowledge.css'

function WorkspaceRoutes() {
	return <WorkspaceProvider><Outlet /></WorkspaceProvider>
}

export default function App() {
	return (
		<Routes>
			<Route path="/" element={<Navigate to="/record" replace />} />
			<Route element={<WorkspaceRoutes />}>
				<Route path="/login" element={<SignIn />} />
				<Route element={<WorkspaceShell />}>
					<Route path="/record" element={<Record />} />
					<Route path="/summary/:mid" element={<Summary />} />
					<Route path="/jobs/:jobId" element={<JobDetail />} />
					<Route path="/glossaries" element={<Glossaries />} />
					<Route path="/dashboard" element={<Dashboard />} />
					<Route path="/knowledge" element={<Knowledge />} />
					<Route path="/workspace" element={<WorkspaceSettings />} />
				</Route>
			</Route>
			<Route path="/share" element={<SharedMedia />} />
			<Route path="/legal" element={<Legal />} />
		</Routes>
	)
}
