import { StrictMode } from 'react'
import { IconContext } from '@phosphor-icons/react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { ErrorBoundary } from './components/ErrorBoundary'
import { reportClientError } from './lib/clientErrors'
import { installTranslationMonitor } from './lib/translationMonitor'

installTranslationMonitor()

window.addEventListener('error', (event) => reportClientError('uncaught', event.error ?? event.message))
window.addEventListener('unhandledrejection', (event) => reportClientError('unhandled_rejection', event.reason))

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {/* Icons are decorative; every control carries its own text or label (WCAG 1.1.1).
        The value replaces Phosphor's defaults rather than merging with them, so
        size and colour are restated: without a size, an icon with no `size`
        prop fills its container (the oversized loading icons in Review). */}
    <IconContext.Provider value={{ weight: 'duotone', size: '1em', color: 'currentColor', mirrored: false, 'aria-hidden': true }}>
      <ErrorBoundary>
        <App />
      </ErrorBoundary>
    </IconContext.Provider>
  </StrictMode>,
)
