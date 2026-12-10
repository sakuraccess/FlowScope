import { Component, type ErrorInfo, type ReactNode } from 'react'

import { reportClientError } from '@/lib/clientErrors'

type State = { error: Error | null }

// Keep failures visible. Recorded events survive a reload, but unsent form
// answers are browser state and must not be described as safely persisted.
export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    reportClientError('render', error, { componentStack: (info.componentStack || '').slice(0, 4000) })
  }

  render() {
    if (!this.state.error) return this.props.children
    return (
      <div className="splash-screen fs-surface" role="alert">
        <div className="wordmark large">FlowScope</div>
        <p>The display encountered an error. Please tell the researcher. Recorded responses remain saved; unsent answers may need to be entered again.</p>
        <button type="button" className="primary-button" onClick={() => window.location.reload()}>
          Reload the page
        </button>
      </div>
    )
  }
}
