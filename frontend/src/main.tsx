import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import AppWithTheme from './AppWithTheme'
import { PWAProvider } from './context/PWAContext'
import { SettingsProvider } from './context/SettingsContext'
import './i18n'
import './style.css'
import './styles/pwa.css'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <BrowserRouter>
      <PWAProvider>
        <SettingsProvider>
          <AppWithTheme />
        </SettingsProvider>
      </PWAProvider>
    </BrowserRouter>
  </React.StrictMode>,
)
