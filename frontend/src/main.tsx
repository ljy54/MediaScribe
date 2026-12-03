import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import App from './App'
import { ThemeProvider } from './contexts/ThemeContext'
import { LocaleProvider } from './contexts/LocaleContext'
import { SummaryLengthProvider } from './contexts/SummaryLengthContext'
import { SummaryLanguageProvider } from './contexts/SummaryLanguageContext'
import { startErrorReporting } from './utils/reportErrors'
import './index.css'

startErrorReporting()

ReactDOM.createRoot(document.getElementById('root')!).render(
	<React.StrictMode>
		<BrowserRouter>
			<LocaleProvider>
				<ThemeProvider>
					<SummaryLengthProvider>
						<SummaryLanguageProvider>
							<App />
						</SummaryLanguageProvider>
					</SummaryLengthProvider>
				</ThemeProvider>
			</LocaleProvider>
		</BrowserRouter>
	</React.StrictMode>,
)
