import './i18n'
import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import './styles/index.css'
import { adoptStandaloneScene } from './utils/standaloneScene'

// Before the router reads the address: a tab opened for one scene takes note of it.
adoptStandaloneScene()

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
