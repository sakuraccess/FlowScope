import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { FitAddon } from '@xterm/addon-fit'
import { Terminal } from '@xterm/xterm'
import { LockKey } from '@phosphor-icons/react'
import '@xterm/xterm/css/xterm.css'

import { api } from '@/lib/api'
import { repositoryLabel } from '@/lib/metrics'
import type { SessionState } from '@/types'

type Props = {
  session: SessionState
  inputLocked?: boolean
  lockTitle?: string
  lockDetail?: string
  lockKind?: string
  partStarted?: boolean
  onFocusGate?: () => void
  // F6 moves focus out of the terminal, which otherwise keeps Tab for itself.
  onLeaveTerminal?: () => void
  // Present only while the lock is the end-of-part lock: undoes a mistaken
  // Complete Part and hands the terminal back.
  onEndUndo?: () => void
  // Each new value moves keyboard focus into the terminal (after Revise).
  focusSignal?: number
  // A short instruction shown above the terminal while it expects input.
  hint?: string
}

const LOCK_ACCENTS: Record<string, string> = {
  c1: '#45bede',
  c2: '#ff4f9e',
  c3: '#e3c33c',
  c4: '#e4e1dd',
}

function decodeBase64(value: string) {
  const binary = window.atob(value)
  return Uint8Array.from(binary, (character) => character.charCodeAt(0))
}

// Claude Code runs as a full-screen application: it holds the alternate screen
// buffer and enables mouse tracking (DEC modes 1000/1002/1003/1006). xterm.js
// therefore keeps no scrollback for this session and forwards drags to the
// application instead of starting a local selection. Holding the platform's
// force-selection modifier bypasses mouse reporting so text can still be
// copied. Both behaviours are properties of the TUI, not of a gate lock.
const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent)
const SELECT_MODIFIER = IS_MAC ? 'Option' : 'Shift'
// xterm.js keeps Tab, Shift+Tab and Escape for the program, and in Claude Code
// Shift+Tab switches the permission mode. F6, the usual "next region" key, is
// free in Claude Code, so it is the way out of the terminal (WCAG 2.1.2).
const LEAVE_KEY_LABEL = IS_MAC ? 'fn F6' : 'F6'

export function TerminalPane({
  session,
  inputLocked = false,
  lockTitle = '',
  lockDetail = '',
  lockKind = '',
  partStarted = false,
  onFocusGate,
  onLeaveTerminal,
  onEndUndo,
  focusSignal = 0,
  hint = '',
}: Props) {
  const hostRef = useRef<HTMLDivElement>(null)
  const terminalRef = useRef<Terminal | null>(null)
  const cursorRef = useRef(0)
  const inputLockedRef = useRef(inputLocked)
  const leaveRef = useRef(onLeaveTerminal)
  useEffect(() => {
    leaveRef.current = onLeaveTerminal
  })
  const [streamError, setStreamError] = useState('')

  useEffect(() => {
    if (focusSignal) terminalRef.current?.focus()
  }, [focusSignal])

  useEffect(() => {
    inputLockedRef.current = inputLocked
    if (terminalRef.current) terminalRef.current.options.disableStdin = !session.running || inputLocked
    if (!inputLocked) setStreamError('')
  }, [inputLocked, session.running])

  useEffect(() => {
    if (!hostRef.current) return
    const terminal = new Terminal({
      allowProposedApi: false,
      convertEol: true,
      cursorBlink: Boolean(session.running),
      disableStdin: !session.running || inputLockedRef.current,
      fontFamily: '"Source Code Pro", SFMono-Regular, Menlo, Monaco, Consolas, monospace',
      fontSize: 14,
      lineHeight: 1.42,
      scrollback: 12_000,
      theme: {
        background: '#1c1a19',
        foreground: '#e9e6e2',
        cursor: '#45bede',
        cursorAccent: '#1c1a19',
        selectionBackground: '#0e4658',
        black: '#1c1a19',
        red: '#ff6aa9',
        green: '#7fc69d',
        yellow: '#e3c33c',
        blue: '#75bcd2',
        magenta: '#ff8ec0',
        cyan: '#6cc9e0',
        white: '#e9e6e2',
        brightBlack: '#8f8a83',
        brightWhite: '#ffffff',
      },
    })
    const fit = new FitAddon()
    terminal.loadAddon(fit)
    terminal.open(hostRef.current)
    terminalRef.current = terminal
    terminal.attachCustomKeyEventHandler((event) => {
      if (event.key !== 'F6') return true
      if (event.type === 'keydown' && leaveRef.current) {
        event.preventDefault()
        leaveRef.current()
      }
      return false
    })

    const input = terminal.onData((data) => {
      if (session.running && !inputLockedRef.current) {
        api.terminalInput(data).catch((error) => setStreamError(error.message))
      }
    })
    const resize = terminal.onResize(({ cols, rows }) => {
      if (session.sessionId) api.terminalResize(cols, rows).catch(() => undefined)
    })
    const observer = new ResizeObserver(() => {
      window.requestAnimationFrame(() => {
        try {
          fit.fit()
        } catch {
          // The host can disappear during a view transition.
        }
      })
    })
    observer.observe(hostRef.current)
    fit.fit()

    return () => {
      observer.disconnect()
      input.dispose()
      resize.dispose()
      terminal.dispose()
      terminalRef.current = null
      cursorRef.current = 0
    }
  }, [session.sessionId, session.running])

  // Server-Sent Events keep typing latency at the PTY's own pace instead of a
  // polling interval. The browser cannot resume with a cursor on its own, so
  // reconnects pass the last applied sequence number explicitly.
  useEffect(() => {
    if (!session.sessionId || !terminalRef.current) return
    let cancelled = false
    let ended = false
    let failures = 0
    let retryTimer = 0
    let source: EventSource | null = null

    const connect = () => {
      if (cancelled || ended) return
      source = new EventSource(`/api/terminal/stream?after=${cursorRef.current}`)
      source.onopen = () => {
        failures = 0
        setStreamError('')
      }
      source.onmessage = (message) => {
        if (!terminalRef.current) return
        terminalRef.current.write(decodeBase64(message.data))
        const seq = Number(message.lastEventId)
        if (Number.isFinite(seq) && seq > cursorRef.current) cursorRef.current = seq
      }
      source.addEventListener('reset', () => {
        terminalRef.current?.reset()
        cursorRef.current = 0
      })
      source.addEventListener('exit', () => {
        ended = true
        source?.close()
      })
      source.onerror = () => {
        source?.close()
        if (cancelled || ended) return
        failures += 1
        if (failures >= 4) setStreamError('Terminal stream unavailable — reconnecting…')
        retryTimer = window.setTimeout(connect, Math.min(4000, 500 * failures))
      }
    }
    connect()
    return () => {
      cancelled = true
      window.clearTimeout(retryTimer)
      source?.close()
    }
  }, [session.sessionId])

  const lockAccent = LOCK_ACCENTS[lockKind] || '#e4e1dd'

  return (
    <div className="terminal-shell">
      <div className="terminal-chrome">
        <div className="terminal-dots" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
        <span className="terminal-label"><strong>Claude Code</strong> · /testbed · {repositoryLabel(session.instance)}</span>
        <span className={`connection-pill ${session.running ? 'live' : ''}`}>
          {session.running ? 'Connected' : 'Ended'}
        </span>
      </div>
      {hint && !inputLocked && <div className="terminal-hint" role="status">{hint}</div>}
      <div ref={hostRef} className="terminal-host" />
      {inputLocked && (
        <div className="terminal-lock-status" role="status" style={{ '--lock-accent': lockAccent } as CSSProperties}>
          <LockKey size={19} />
          <div>
            <strong>{lockTitle || 'Terminal input is paused'}</strong>
            <span>{lockDetail || 'Use the active control card.'}</span>
            <span>Typing is paused until you decide in the panel; Review stays available. Hold {SELECT_MODIFIER} while dragging to select and copy.</span>
          </div>
          {onEndUndo ? (
            <button type="button" onClick={onEndUndo}>Undo — reopen the task</button>
          ) : onFocusGate && lockKind !== 'end' ? (
            <button type="button" onClick={onFocusGate}>Go to the pending decision</button>
          ) : null}
        </div>
      )}
      <footer className="terminal-footer">
        <span>
          {!session.running
            ? 'session ended'
            : !partStarted
              ? 'waiting to begin'
              : inputLocked
                ? 'typing paused'
                : 'input available'}
        </span>
        <span>{onLeaveTerminal ? `${LEAVE_KEY_LABEL} leaves the terminal · ` : ''}{SELECT_MODIFIER}-drag to copy</span>
      </footer>
      {streamError && <div className="terminal-error">{streamError}</div>}
    </div>
  )
}
