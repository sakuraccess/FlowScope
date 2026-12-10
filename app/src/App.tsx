import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowCounterClockwise,
  ArrowClockwise,
  ArrowRight,
  Brain,
  Check,
  CheckCircle,
  CircleHalf,
  CircleNotch,
  ClipboardText,
  ClockCounterClockwise,
  Eye,
  FileCode,
  FileText,
  Files,
  Flask,
  GitCommit,
  CaretDown,
  CaretUp,
  SignOut,
  Info,
  LockKey,
  Moon,
  Play,
  PaperPlaneTilt,
  Pulse,
  Stamp,
  Sun,
  Warning,
  WarningCircle,
  X,
} from '@phosphor-icons/react'

import ReactMarkdown from 'react-markdown'

import { DiffViewer } from '@/components/DiffViewer'
import { ProbeDialog } from '@/components/ProbeDialog'
import { QuestionnaireDialog } from '@/components/QuestionnaireDialog'
import { RepositoryTree } from '@/components/RepositoryTree'
import { ScaleSelector } from '@/components/ScaleSelector'
import { TerminalPane } from '@/components/TerminalPane'
import { api } from '@/lib/api'
import { testSummary } from '@/lib/checks'
import { useModalFocus } from '@/lib/useModalFocus'
import {
  accountText,
  changedFilePaths,
  checkpointChangeSummaries,
  checkpointNumbers,
  formatClock,
  formatDuration,
  formatTimer,
  latestEvent,
  parseDiffStats,
  parsePlanBlocks,
  parseTaggedFields,
  pendingProbe,
  repositoryLabel,
} from '@/lib/metrics'
import type {
  BaselineInfo,
  CheckpointInfo,
  DimensionId,
  FlowEvent,
  GateState,
  PendingDecision,
  PlanViewMode,
  ReviewTab,
  SessionState,
  TaskSheet,
  ViewId,
} from '@/types'
import './App.css'
import './FlowScopeV2.css'

type ThemeChoice = 'auto' | 'light' | 'dark'

// Participants see plain names, never the study's dimension codes (C1–C4):
// naming the constructs would tell them what is being measured.
const GATE_NAMES: Record<string, string> = {
  c1: 'Plan',
  c2: 'Result review',
  c3: "Claude's account",
  c4: 'Command approval',
}

const GATE_STRIP_LABELS: Record<string, string> = {
  c1: 'Plan · your decision is needed',
  c2: 'Result review · your decision is needed',
  c3: "Claude's account · your review is needed",
  c4: 'Command approval · nothing has run yet',
}

const GATE_LOCK_COPY: Record<string, [string, string]> = {
  c1: ['Plan · approve or revise the next step', 'Claude continues after your decision. To revise, choose Revise in the panel and type the change here.'],
  c2: ['Result review · choose what happens next', 'Review the result, then choose in the panel.'],
  c3: ["Claude's account · review the updated model", 'Acknowledge it or return to the evidence.'],
  c4: ['Command approval · approve or cancel', 'Nothing has run. The command waits for your decision.'],
}

// The hook denies a held command on its own after this many seconds; warn shortly before.
const C4_WARNING_S = 30

// Render the light inline markup Claude emits in model/plan prose — `code`
// spans and **bold** — instead of leaving the raw markers in the text.
function renderInlineCode(text: string) {
  return text.split(/(`[^`]+`|\*\*[^*]+\*\*)/g).map((part, index) => {
    if (part.startsWith('`') && part.endsWith('`')) return <code key={index}>{part.slice(1, -1)}</code>
    if (part.startsWith('**') && part.endsWith('**')) return <strong key={index}>{part.slice(2, -2)}</strong>
    return part
  })
}

function checkpointNumber(tag: string) {
  const number = Number(tag.split('-').pop())
  return Number.isFinite(number) ? number : 0
}

function checkpointComparisonLabel(tag: string) {
  const number = checkpointNumber(tag)
  if (!number) return tag
  const start = number === 1 ? 'study baseline' : `checkpoint ${number - 1}`
  return `Checkpoint ${number} only · ${start} → checkpoint ${number}`
}

// Researcher-only setup gate. The check is server-side, so the PIN is never
// shipped to the participant client.
function ResearcherGate({ onUnlock }: { onUnlock: () => void }) {
  const [pin, setPin] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (submitEvent: FormEvent) => {
    submitEvent.preventDefault()
    if (!pin.trim() || busy) return
    setBusy(true)
    setError('')
    try {
      const response = await fetch('/api/researcher/unlock', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pin }),
      })
      if (response.ok) onUnlock()
      else setError('Incorrect PIN.')
    } catch {
      setError('Could not reach the bridge.')
    } finally {
      setBusy(false)
    }
  }
  return (
    <form className="researcher-gate" onSubmit={submit}>
      <label htmlFor="researcher-pin">Researcher access</label>
      <div className="researcher-gate-row">
        <input
          id="researcher-pin"
          type="password"
          value={pin}
          autoComplete="off"
          placeholder="PIN"
          onChange={(changeEvent) => setPin(changeEvent.target.value)}
        />
        <button type="submit" className="secondary-button" disabled={!pin.trim() || busy}>
          {busy ? 'Checking…' : 'Unlock'}
        </button>
      </div>
      {error && <span className="researcher-gate-error">{error}</span>}
    </form>
  )
}

// Must match STUDY_BASELINE_REF in app/server.py.
const STUDY_BASELINE_REF = 'study-start'

export default function App() {
  const [session, setSession] = useState<SessionState | null>(null)
  const [backendDown, setBackendDown] = useState(false)
  const [events, setEvents] = useState<FlowEvent[]>([])
  // Kept per browser tab, so a reload or an error recovery returns to the same
  // page instead of dropping the participant back on the task sheet.
  const [view, setView] = useState<ViewId>(() => {
    try {
      const saved = window.sessionStorage.getItem('flowscope-view')
      // Review loads its evidence when opened, so it resumes as the workspace.
      return saved === 'workspace' || saved === 'review' ? 'workspace' : 'task'
    } catch {
      return 'task'
    }
  })
  useEffect(() => {
    try {
      window.sessionStorage.setItem('flowscope-view', view)
    } catch {
      // Storage can be unavailable; the default view is then the task sheet.
    }
  }, [view])
  const [task, setTask] = useState<TaskSheet | null>(null)
  const [questionnaireOpen, setQuestionnaireOpen] = useState(false)
  const [questionnaireMinimized, setQuestionnaireMinimized] = useState(false)
  const [questionnaireDismissedAt, setQuestionnaireDismissedAt] = useState(0)
  const [testDetailOpen, setTestDetailOpen] = useState(false)
  const [withdrawConfirmOpen, setWithdrawConfirmOpen] = useState(false)
  const [withdrawFormOpen, setWithdrawFormOpen] = useState(false)
  const [withdrawConfidence, setWithdrawConfidence] = useState<number | null>(null)
  const [withdrawReason, setWithdrawReason] = useState('')
  const [completeConfirmOpen, setCompleteConfirmOpen] = useState(false)
  const handoffDialogRef = useRef<HTMLElement>(null)
  const rollbackDialogRef = useRef<HTMLElement>(null)
  const completeDialogRef = useRef<HTMLElement>(null)
  const withdrawDialogRef = useRef<HTMLElement>(null)
  const [setupUnlocked, setSetupUnlocked] = useState(false)
  const [handoffConfirmOpen, setHandoffConfirmOpen] = useState(false)
  const [diff, setDiff] = useState('')
  const [diffLoading, setDiffLoading] = useState(false)
  const [diffOpenedAt, setDiffOpenedAt] = useState(0)
  const [reviewNote, setReviewNote] = useState('')
  // The [CHECK-OPTIONS] suggestion the note was filled from, if any (gate 1:
  // own words vs. Claude's suggestion is recorded with the request).
  const [noteOrigin, setNoteOrigin] = useState<string | null>(null)
  // Which Review option the participant is composing a request for.
  const [reviewMode, setReviewMode] = useState<'check' | 'change' | null>(null)
  // Incremented to move keyboard focus into the terminal (after Revise).
  const [terminalFocus, setTerminalFocus] = useState(0)
  const [treeCollapsed, setTreeCollapsed] = useState(() => window.innerWidth < 1440)
  const [rerunBusy, setRerunBusy] = useState<number | null>(null)
  const decisionRailRef = useRef<HTMLElement>(null)
  const [stepDiffNote, setStepDiffNote] = useState('')
  const [reviewDecision, setReviewDecision] = useState<'accepted' | 'revision' | null>(null)
  const [rollbackOpen, setRollbackOpen] = useState(false)
  const [rollbackCheckpoint, setRollbackCheckpoint] = useState('')
  const [rollbackConfirmed, setRollbackConfirmed] = useState(false)
  const [toast, setToast] = useState<{ message: string; tone: 'info' | 'error' } | null>(null)
  const toastTimer = useRef<number | undefined>(undefined)
  const [pulseSubmittedAt, setPulseSubmittedAt] = useState(0)
  const [probeMinimized, setProbeMinimized] = useState(false)
  const [pendingDecision, setPendingDecision] = useState<PendingDecision | null>(null)
  const [decisionBusy, setDecisionBusy] = useState(false)
  useModalFocus(handoffDialogRef, handoffConfirmOpen, () => setHandoffConfirmOpen(false))
  useModalFocus(rollbackDialogRef, rollbackOpen, () => setRollbackOpen(false))
  useModalFocus(completeDialogRef, completeConfirmOpen, () => setCompleteConfirmOpen(false))
  useModalFocus(withdrawDialogRef, withdrawConfirmOpen, () => setWithdrawConfirmOpen(false))
  const [gate, setGate] = useState<GateState>({ locked: false, active: null, pending: [], capturedAt: 0 })
  const [planViewMode, setPlanViewMode] = useState<PlanViewMode>('plain')
  const [reviewTab, setReviewTab] = useState<ReviewTab>('diff')
  const [fileList, setFileList] = useState<string[]>([])
  const [filesLoading, setFilesLoading] = useState(false)
  const [activeFile, setActiveFile] = useState<{ path: string; content: string; truncated: boolean } | null>(null)
  const [fileLoading, setFileLoading] = useState(false)
  const [checkpointList, setCheckpointList] = useState<CheckpointInfo[]>([])
  const [baseline, setBaseline] = useState<BaselineInfo | null>(null)
  const [rollbackClean, setRollbackClean] = useState(false)
  const [checkpointDiff, setCheckpointDiff] = useState<{ checkpoint: string; diff: string } | null>(null)
  const [checkpointLoading, setCheckpointLoading] = useState(false)
  const [selectedCheckpoint, setSelectedCheckpoint] = useState('')
  const [themeChoice, setThemeChoice] = useState<ThemeChoice>(() => {
    const saved = window.localStorage.getItem('flowscope-theme')
    return saved === 'light' || saved === 'dark' ? saved : 'auto'
  })
  const [systemDark, setSystemDark] = useState(() => window.matchMedia('(prefers-color-scheme: dark)').matches)
  const clientReadyRecorded = useRef(false)
  const initialTaskOpenRecorded = useRef(false)

  const configured = Boolean(session?.configured)
  const theme = themeChoice === 'auto' ? (systemDark ? 'dark' : 'light') : themeChoice

  useEffect(() => {
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const update = (event: MediaQueryListEvent) => setSystemDark(event.matches)
    setSystemDark(media.matches)
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])

  useEffect(() => {
    window.localStorage.setItem('flowscope-theme', themeChoice)
  }, [themeChoice])

  const cycleTheme = () => {
    const order: ThemeChoice[] = ['auto', 'light', 'dark']
    setThemeChoice(order[(order.indexOf(themeChoice) + 1) % order.length])
  }

  // Information fades after a few seconds; an error stays until dismissed or
  // replaced, so nobody misses why an action was refused (WCAG 3.3.1).
  const showToast = useCallback((message: string, tone: 'info' | 'error' = 'info') => {
    window.clearTimeout(toastTimer.current)
    setToast({ message, tone })
    if (tone === 'info') toastTimer.current = window.setTimeout(() => setToast(null), 4000)
  }, [])

  const record = useCallback(
    async (event: string, fields: Record<string, unknown> = {}) => {
      const value = await api.measurement(event, fields)
      setEvents((current) => [...current.filter((item) => !(item.t === value.t && item.event === value.event)), value])
      return value
    },
    [],
  )

  const applyControl = useCallback(async (action: string, fields: Record<string, unknown> = {}) => {
    const result = await api.control(action, fields)
    setGate(result.gate)
    setEvents((current) => [
      ...current.filter((item) => !(item.t === result.event.t && item.event === result.event.event)),
      result.event,
    ])
    return result
  }, [])

  useEffect(() => {
    let active = true
    api
      .health()
      .then(({ session: state }) => {
        if (!active) return
        setSession(state)
        if (state.configured && !clientReadyRecorded.current) {
          clientReadyRecorded.current = true
          // The browser is a session condition; record it with every page load.
          api.measurement('ui_client_ready', { userAgent: navigator.userAgent, telemetryVersion: 1 }).catch(() => undefined)
        }
      })
      .catch(() => {
        if (active) setBackendDown(true)
      })
    return () => {
      active = false
    }
  }, [])

  useEffect(() => {
    if (!configured) return
    let cancelled = false
    const refresh = async () => {
      try {
        const [eventResult, sessionResult, decisionResult, gateResult] = await Promise.all([
          api.events(),
          api.session(),
          api.decisionPending().catch(() => ({ pending: null })),
          api.gate(),
        ])
        if (!cancelled) {
          setEvents(eventResult.events)
          setSession(sessionResult)
          setPendingDecision(decisionResult.pending)
          setGate(gateResult)
        }
      } catch {
        // The terminal remains usable during a short Docker/API transition.
      }
    }
    refresh()
    const timer = window.setInterval(refresh, 1400)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [configured])

  useEffect(() => {
    if (!configured || task) return
    let cancelled = false
    let timer = 0
    const load = () => {
      api
        .task()
        .then((sheet) => {
          if (!cancelled) setTask(sheet)
        })
        .catch(() => {
          // The study container needs a moment before TASK.md is readable.
          if (!cancelled) timer = window.setTimeout(load, 3000)
        })
    }
    load()
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [configured, task])

  useEffect(() => {
    if (!configured || view !== 'task' || initialTaskOpenRecorded.current) return
    initialTaskOpenRecorded.current = true
    record('ui_task_open', { available: Boolean(task), entry: 'initial' }).catch(() => undefined)
  }, [configured, record, task, view])

  // Task time is anchored to the participant's explicit start, not to the
  // moment the environment container was launched.
  const partStart = latestEvent(events, 'ui_part_start')
  const phaseEnd = latestEvent(events, 'phase_end')
  const rawPartComplete = latestEvent(events, 'ui_part_complete')
  const partReopened = latestEvent(events, 'ui_part_reopened')
  // A Complete Part that was undone no longer ends the part: a later
  // `ui_part_reopened` supersedes it, so the timer resumes and the
  // questionnaire stops being due.
  const partCompleteEvent = rawPartComplete && (!partReopened || partReopened.t < rawPartComplete.t)
    ? rawPartComplete
    : undefined
  // Either the hook's phase_end marker or the panel's Complete Part action ends
  // the part; the later of the two drives the questionnaire.
  const partEndedByResearcher = latestEvent(events, 'ui_part_end_researcher')
  const endSignal = partEndedByResearcher
    ?? (partCompleteEvent && (!phaseEnd || partCompleteEvent.t >= phaseEnd.t) ? partCompleteEvent : phaseEnd)

  const questionnaire = latestEvent(events, 'ui_questionnaire_submit')
  // Auto-open the questionnaire once per end signal. Guarding on the signal's
  // timestamp (not just the effect deps) stops the poll loop from re-forcing it
  // open — otherwise a minimized questionnaire would pop back every second.
  const questionnaireAutoOpenedRef = useRef(0)
  useEffect(() => {
    if (
      configured &&
      endSignal &&
      (!questionnaire || questionnaire.t < endSignal.t) &&
      endSignal.t > questionnaireDismissedAt &&
      questionnaireAutoOpenedRef.current !== endSignal.t
    ) {
      questionnaireAutoOpenedRef.current = endSignal.t
      setQuestionnaireOpen(true)
      setQuestionnaireMinimized(false)
    }
  }, [configured, endSignal, questionnaire, questionnaireDismissedAt])

  const latestPlan = latestEvent(events, 'plan_produced')
  const c1Gate = gate.pending.find((item) => item.kind === 'c1')
  const c2Gate = gate.pending.find((item) => item.kind === 'c2')
  const c3Gate = gate.pending.find((item) => item.kind === 'c3')
  const planPending = Boolean(c1Gate)
  const latestPlanDecision = latestEvent(events, ['c1_confirm', 'c1_implicit_confirm', 'c1_plan_abandoned'])
  const latestSummary = latestEvent(events, 'c3_summary')
  // A risky command is *blocked* inside the hook until this panel answers,
  // so the pending decision comes from the decision channel, not from log events.
  const riskPending = Boolean(pendingDecision)
  const [clock, setClock] = useState(() => Date.now())
  useEffect(() => {
    if (!pendingDecision?.expiresAt) return
    setClock(Date.now())
    const timer = window.setInterval(() => setClock(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [pendingDecision?.expiresAt])
  const c4Remaining = pendingDecision?.expiresAt
    ? Math.max(0, Math.ceil((pendingDecision.expiresAt - clock) / 1000))
    : null
  const rawPulse = pendingProbe(events)
  // Optimistically hide an answered pulse until the hook confirms it, so the
  // drawer cannot be double-submitted while the response is being parsed.
  // Once the Part has ended (e.g. by the researcher), only the questionnaire is asked.
  const pendingPulse = rawPulse && rawPulse.t > pulseSubmittedAt && !session?.partComplete ? rawPulse : undefined
  const latestPrompt = latestEvent(events, 'user_prompt')
  const latestTurnBoundary = latestEvent(events, ['turn_end', 'session_end'])
  const turnInProgress = Boolean(
    latestPrompt && (!latestTurnBoundary || latestTurnBoundary.t < latestPrompt.t),
  )
  const completionBlockedReason = !partStart
    ? 'Begin the Part from the Task page first.'
    : gate.locked
      ? `Make the pending ${(GATE_NAMES[gate.active?.kind || ''] || 'decision').toLowerCase()} decision before completing the Part.`
      : pendingPulse
        ? 'Answer the open in-situ pulse before completing the Part.'
        : turnInProgress
          ? 'Wait for Claude to finish the current turn before completing the Part.'
          : ''
  const lastStepChoice = latestEvent(events, 'ui_step_choice')
  // After a step is accepted, the panel offers the next move (gate 3).
  const awaitingNextStep = Boolean(
    lastStepChoice?.choice === 'enough' && (!latestPrompt || latestPrompt.t < lastStepChoice.t)
    && partStart && !gate.locked && !turnInProgress && !session?.partComplete,
  )
  // A freshly asked pulse always shows expanded, even if the previous one was
  // minimized before it was answered.
  useEffect(() => {
    setProbeMinimized(false)
  }, [pendingPulse?.t])
  const checkpoints = checkpointNumbers(events)
  const checkpointSummaries = useMemo(() => checkpointChangeSummaries(events), [events])
  const diffStats = useMemo(() => parseDiffStats(diff), [diff])
  const reviewDiff = selectedCheckpoint && checkpointDiff?.checkpoint === selectedCheckpoint
    ? checkpointDiff.diff
    : diff
  const reviewDiffStats = useMemo(() => parseDiffStats(reviewDiff), [reviewDiff])
  const reviewChangedFiles = useMemo(() => changedFilePaths(reviewDiff), [reviewDiff])
  const sessionEnded = Boolean(session && session.configured && !session.running && session.exitCode !== null && session.exitCode !== undefined)
  // The part is fully done once its questionnaire is submitted; the page then
  // hands over permanently to the waiting-for-researcher state.
  const sessionComplete = Boolean(questionnaire)
  // Derived from the append-only log, like every other terminal state, so a
  // browser reload cannot drop a withdrawn participant back into the live
  // instrument.
  const withdrawal = latestEvent(events, 'ui_participant_withdraw')
  const sessionWithdrawn = Boolean(withdrawal) || Boolean(session?.withdrawn)
  // The two test-run streams are recorded differently: Claude's arrive from the
  // hook as `c2_test_run` with `cmd` truncated to 120 characters, while the
  // participant's arrive from the bridge as `ui_test_run` with a full,
  // re-canonicalised `command`. The exit code and duration land separately, on
  // the matching `ui_test_result`.
  const testRuns = useMemo(() => {
    const results = events.filter((event) => event.event === 'ui_test_result')
    return events
      .filter((event) => event.event === 'c2_test_run' || event.event === 'ui_test_run')
      .map((event) => {
        const participant = event.event === 'ui_test_run'
        const command = String((participant ? event.command : event.cmd) ?? '')
        // Pair with the first result at or after this run: the bridge accepts
        // one visible test at a time, so ordering is enough to match them.
        const result = participant
          ? results.find((candidate) => candidate.t >= event.t && candidate.command === command)
          : undefined
        return {
          t: event.t,
          actor: participant ? 'participant' as const : 'claude' as const,
          command,
          exitCode: result?.exitCode as number | undefined,
          durationMs: result?.durationMs as number | undefined,
        }
      })
      .sort((left, right) => left.t - right.t)
  }, [events])

  const selectedChecks = events.filter((event) => event.event === 'ui_step_choice' && event.choice === 'check').length
  const quickResults = events.filter((event) => event.event === 'quick_check_result' && event.prompt_n === c2Gate?.promptN)
  // Every earlier check that may be run again without Claude, newest first, once per command.
  const earlierChecks = useMemo(() => {
    const seen = new Set<string>()
    return [...events].reverse().filter((event) => {
      if (event.event !== 'quick_check_result' || event.rerunnable !== true || event.prompt_n === c2Gate?.promptN) return false
      const key = `${String(event.cwd)}|${String(event.command)}`
      if (seen.has(key)) return false
      seen.add(key)
      return true
    })
  }, [events, c2Gate?.promptN])
  const reruns = events.filter((event) => event.event === 'ui_check_rerun').slice(-5).reverse()
  const summaryPending = Boolean(c3Gate)
  const activeGateKind = gate.active?.kind
  const [terminalLockTitle, terminalLockDetail] = gate.active
    ? gate.active.kind === 'c4' && pendingDecision?.kind === 'mode'
      ? ['Automatic edits · allow or keep confirming', "Claude's next edit waits for your decision in the panel."]
      : GATE_LOCK_COPY[gate.active.kind] || [
        `${gate.active.kind.toUpperCase()} · ${gate.active.label[0].toUpperCase()}${gate.active.label.slice(1)}`,
        'Make the pending decision in the panel first.',
      ]
    : ['', '']

  // How long each Review tab is shown, per stage review. "Claude's explanation"
  // shown is the C3 behavioural trace (exposure, not reading).
  const reviewPromptN = c2Gate?.promptN
  useEffect(() => {
    if (view !== 'review') return
    const started = Date.now()
    return () => {
      const durationMs = Date.now() - started
      if (durationMs >= 250) {
        record('ui_review_tab_view', { tab: reviewTab, durationMs, promptN: reviewPromptN ?? null }).catch(() => undefined)
      }
    }
  }, [view, reviewTab, reviewPromptN, record])

  const planRevisionAwaitingDetail = c1Gate?.state === 'revision_detail'
  const planAwaitingRevisedPlan = c1Gate?.state === 'awaiting_plan'
  const planRevisionUnanswered = c1Gate?.state === 'revision_unanswered'
  const terminalInputLocked = gate.inputLocked ?? gate.locked

  useEffect(() => {
    setPlanViewMode('plain')
  }, [latestPlan?.t])

  useEffect(() => {
    if (checkpoints.length && !rollbackCheckpoint) setRollbackCheckpoint(`flowscope-cp-${checkpoints[0]}`)
  }, [checkpoints, rollbackCheckpoint])

  const openTask = async () => {
    setView('task')
    await record('ui_task_open', { available: Boolean(task) }).catch(() => undefined)
  }

  const openReview = async () => {
    setView('review')
    // A stage result opens on Claude's explanation, so its account of the code
    // is in front of the participant rather than below the fold.
    setReviewTab(c2Gate?.stageResult && latestSummary ? 'explanation' : 'diff')
    setReviewMode(null)
    setDiffOpenedAt(Date.now())
    setDiffLoading(true)
    setFilesLoading(true)
    setCheckpointLoading(true)
    try {
      const [diffResult, filesResult, checkpointsResult] = await Promise.all([
        api.diff(),
        api.files(),
        api.checkpoints(),
      ])
      setDiff(diffResult.diff)
      setFileList(filesResult.files)
      setCheckpointList(checkpointsResult.checkpoints)
      setBaseline(checkpointsResult.baseline)
      const stats = parseDiffStats(diffResult.diff)
      await record('ui_diff_open', stats)
      // A stage result is reviewed through the changes of that step (gate 4).
      if (c2Gate?.stageResult) {
        const stepCheckpoint = [...events].reverse()
          .find((event) => event.event === 'checkpoint' && event.prompt_n === c2Gate.promptN)
        if (stepCheckpoint) {
          const tag = `flowscope-cp-${String(stepCheckpoint.n)}`
          setSelectedCheckpoint(tag)
          setActiveFile(null)
          setStepDiffNote(`Showing this step's changes (checkpoint ${String(stepCheckpoint.n)}). Choose "All changes" to see everything.`)
          await openCheckpointDiff(tag, true)
        } else {
          setSelectedCheckpoint('')
          setStepDiffNote('This step changed no files. The diff shows all changes so far.')
        }
      } else {
        setStepDiffNote('')
      }
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'Could not open the diff.', 'error')
    } finally {
      setDiffLoading(false)
      setFilesLoading(false)
      setCheckpointLoading(false)
    }
  }

  const openFile = async (path: string) => {
    setFileLoading(true)
    try {
      const result = await api.fileContent(path)
      setActiveFile(result)
      setReviewTab(reviewChangedFiles.has(path) ? 'diff' : 'file')
      await record('ui_file_open', { path }).catch(() => undefined)
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'Could not read the file.', 'error')
    } finally {
      setFileLoading(false)
    }
  }

  const openCheckpointDiff = async (tag: string, automatic = false) => {
    setCheckpointLoading(true)
    try {
      const result = await api.checkpointDiff(tag)
      setCheckpointDiff(result)
      // Opening the step's own changes by default is not the participant's choice.
      if (!automatic) await record('ui_checkpoint_open', { checkpoint: tag }).catch(() => undefined)
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'Could not read the checkpoint diff.', 'error')
    } finally {
      setCheckpointLoading(false)
    }
  }

  const selectComparison = async (tag: string) => {
    setSelectedCheckpoint(tag)
    setActiveFile(null)
    setReviewTab('diff')
    if (!tag) return
    await openCheckpointDiff(tag)
  }

  const showAllChanges = () => {
    setActiveFile(null)
    setReviewTab('diff')
  }

  const acceptDiff = async () => {
    try {
      await applyControl('c2_accept', {
        ...diffStats,
        dwellMs: Date.now() - diffOpenedAt,
      })
      setReviewDecision('accepted')
      setReviewNote('')
      setReviewMode(null)
      setView('workspace')
      showToast(c2Gate?.stageResult ? 'Step accepted. Ask Claude for the next step, or complete the Part.' : 'Review accepted. Review the updated working model to continue.')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The review decision could not be recorded.', 'error')
    }
  }

  const requestDiffRevision = async () => {
    if (!reviewNote.trim()) return
    try {
      await applyControl('review_revise', {
        ...diffStats,
        dwellMs: Date.now() - diffOpenedAt,
        note: reviewNote.trim(),
        source: noteSource(),
      })
      setReviewDecision('revision')
      setReviewNote('')
      setNoteOrigin(null)
      setReviewMode(null)
      setView('workspace')
      showToast(c2Gate?.stageResult ? 'Claude will propose a new step for your approval.' : 'Revision request returned to Claude Code; the previous working model was superseded.')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The revision request could not be delivered.', 'error')
    }
  }

  const noteSource = () =>
    noteOrigin === null ? 'own' : reviewNote.trim() === noteOrigin.trim() ? 'suggestion' : 'edited_suggestion'

  const editReviewNote = (value: string) => {
    setReviewNote(value)
    if (!value.trim()) setNoteOrigin(null)
  }

  const requestStepCheck = async () => {
    if (!reviewNote.trim()) return
    try {
      await applyControl('step_check', { note: reviewNote.trim(), dwellMs: Date.now() - diffOpenedAt, source: noteSource() })
      setReviewNote('')
      setNoteOrigin(null)
      setReviewDecision(null)
      setReviewMode(null)
      setView('workspace')
      showToast('Your check was sent. Claude will report the evidence and pause.')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The check could not be delivered.', 'error')
    }
  }

  const requestNextStep = async () => {
    try {
      await applyControl('next_step')
      showToast('Claude will propose the next step for your approval.')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The request could not be delivered.', 'error')
    }
  }

  const rerunCheck = async (sourceAt: number) => {
    setRerunBusy(sourceAt)
    try {
      const result = await api.rerunCheck(sourceAt)
      showToast(result.status === 'completed' ? 'Re-run finished: the command succeeded.'
        : result.status === 'timed_out' ? 'Re-run stopped at the 60-second budget.' : 'Re-run finished: the command failed.')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The check could not be run again.', 'error')
    } finally {
      setRerunBusy(null)
    }
  }

  const confirmPlan = async () => {
    try {
      await applyControl('c1_confirm', { view: planViewMode })
      showToast('Next step approved. Claude will pause after it.')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The plan decision could not be delivered.', 'error')
    }
  }

  // Revise opens the terminal: the participant types the change to Claude there.
  const requestPlanRevision = async () => {
    try {
      await applyControl('c1_revise', { view: planViewMode })
      setTerminalFocus((count) => count + 1)
      showToast('Type what should change in the terminal, then press Enter.')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The revision decision could not be delivered.', 'error')
    }
  }

  const cancelPlanRevision = async () => {
    try {
      await applyControl('c1_revise_cancel')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The revision could not be withdrawn.', 'error')
    }
  }

  const rerequestPlan = async () => {
    try {
      await applyControl('c1_rerequest')
      showToast('Claude was asked for the revised plan.')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The request could not be delivered.', 'error')
    }
  }

  const acknowledgeSummary = async () => {
    if (!latestSummary) return
    try {
      await applyControl('c3_ack', { view: 'review' })
      showToast('Working model acknowledged. Terminal input is available again.')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The working-model review could not be recorded.', 'error')
    }
  }

  const choosePlanView = (mode: PlanViewMode) => {
    setPlanViewMode(mode)
    if (latestPlan) {
      record('ui_plan_view', {
        planAt: latestPlan.t,
        planId: latestPlan.plan_id,
        version: latestPlan.version,
        view: mode,
      }).catch(() => undefined)
    }
  }

  const confirmWithdraw = async () => {
    setWithdrawConfirmOpen(false)
    // Show the exit form immediately. Withdrawal tears down the PTY and
    // finalises the capture, which can take several seconds, and the
    // participant must never be left staring at an unresponsive screen after
    // asking to stop. The takeover page is driven by the recorded event, so it
    // arrives on its own even if this request fails outright.
    setWithdrawFormOpen(true)
    try {
      await applyControl('participant_withdraw')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The session could not be closed cleanly.', 'error')
    }
  }

  const submitWithdrawForm = async (skipped: boolean) => {
    setWithdrawFormOpen(false)
    try {
      await record('ui_withdraw_questionnaire', {
        skipped,
        // Absent rather than empty when skipped: a blank answer and a declined
        // answer are different data.
        ...(skipped ? {} : {
          ...(withdrawConfidence === null ? {} : { confidence: withdrawConfidence }),
          ...(withdrawReason.trim() ? { reason: withdrawReason.trim() } : {}),
        }),
      })
    } catch {
      // The withdrawal itself is already recorded; the optional form is not
      // allowed to block the participant from leaving.
    }
  }

  // The panel Complete Part action: end the part without touching the terminal.
  // The bridge records ui_part_complete (→ questionnaire, frozen timer) and
  // locks input to read-only; the transcript stays visible behind it.
  const completePart = async () => {
    if (completionBlockedReason || session?.partComplete) {
      showToast(completionBlockedReason || `Part ${session?.phase || ''} is already complete.`)
      return
    }
    setCompleteConfirmOpen(false)
    try {
      await applyControl('complete_part')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The part could not be completed.', 'error')
    }
  }

  // Hand the configured environment over to the participant: re-baseline the
  // repository, clear Claude's conversation, and switch the instrument on.
  const beginParticipantSession = async () => {
    setHandoffConfirmOpen(false)
    try {
      await applyControl('begin_participant_session')
      setView('task')
      showToast('Participant session started. The instrument is now recording.')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The session could not be handed over.', 'error')
    }
  }

  // Undo a mistaken Complete Part: unlock the terminal, drop the questionnaire,
  // and let the timer run again. Only reachable before the questionnaire is in.
  const reopenPart = async () => {
    try {
      await applyControl('reopen_part')
      setQuestionnaireOpen(false)
      setQuestionnaireMinimized(false)
      showToast('Part reopened — the terminal is live again and timing continues.')
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The part could not be reopened.', 'error')
    }
  }

  const handleRisk = async (decision: 'approve' | 'cancel') => {
    if (!pendingDecision || decisionBusy) return
    setDecisionBusy(true)
    try {
      // The server writes the decision file the blocked hook is waiting for
      // and records ui_risk_approve/cancel with the reaction time.
      await api.decide(pendingDecision.id, decision)
      setPendingDecision(null)
      showToast(
        pendingDecision.kind === 'mode'
          ? decision === 'approve'
            ? 'Automatic edits allowed for the rest of this Part.'
            : 'Edits stay confirmed one by one. Press Shift+Tab in the terminal to switch back.'
          : decision === 'approve'
            ? 'Approved — the held command may now execute.'
            : 'Cancelled — the command was denied before it could run.',
      )
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The decision could not be delivered.', 'error')
    } finally {
      setDecisionBusy(false)
    }
  }

  const submitPulse = async (challenge: number, skill: number, comment: string) => {
    // The answer is recorded outside the conversation
    // and never typed into the terminal.
    await record('ui_probe_submit', { dim: pendingPulse?.dim, c_score: challenge, s_score: skill, comment })
    setPulseSubmittedAt(pendingPulse?.t ?? Date.now())
    setProbeMinimized(false)
  }

  const beginPart = async () => {
    if (partStart) {
      setView('workspace')
      return
    }
    await record('ui_part_start', { phase: session?.phase }).catch(() => undefined)
    setView('workspace')
    showToast(`Part ${session?.phase || ''} timing started.`)
  }

  const submitQuestionnaire = async (payload: Record<string, unknown>) => {
    try {
      await record('ui_questionnaire_submit', payload)
      setQuestionnaireOpen(false)
      setQuestionnaireMinimized(false)
      showToast(`Part ${session?.phase || ''} questionnaire saved outside the terminal stream.`)
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'The questionnaire could not be saved.', 'error')
    }
  }

  // The baseline tag exists from handoff onward, so the dialog is opened
  // through a fetch rather than relying on Review having been visited first.
  const openRollback = async () => {
    setRollbackOpen(true)
    try {
      const result = await api.checkpoints()
      setCheckpointList(result.checkpoints)
      setBaseline(result.baseline)
    } catch {
      // The numbered checkpoints derived from the event log still work.
    }
  }

  const performRollback = async () => {
    if (!rollbackConfirmed || !rollbackCheckpoint) return
    try {
      await api.rollback(rollbackCheckpoint, rollbackClean)
      setRollbackOpen(false)
      setRollbackConfirmed(false)
      setRollbackClean(false)
      const label = rollbackCheckpoint === STUDY_BASELINE_REF
        ? 'Original repository state'
        : rollbackCheckpoint
      showToast(`${label} restored. The decision is in the C4 trace.`)
    } catch (problem) {
      showToast(problem instanceof Error ? problem.message : 'Rollback failed.', 'error')
    }
  }

  if (session === null && !backendDown) {
    return (
      <div className="splash-screen fs-surface" data-flow-theme={theme}>
        <div className="wordmark large">FlowScope</div>
        <p>Connecting to the local FlowScope bridge…</p>
      </div>
    )
  }

  if (backendDown || !configured || !session) {
    return (
      <div className="launch-screen fs-surface" data-flow-theme={theme}>
        <div className="launch-card">
          <div className="launch-masthead"><strong>FlowScope</strong><span>Session launcher</span></div>
          <div className="press-rule"><span /></div>
          <h1>Start a session from the command line</h1>
          <p>
            The browser never configures a session. A host launcher assembles the container, and this page becomes the
            participant surface once the bridge inside it is up.
          </p>
          {backendDown && (
            <div className="launch-warning">
              <WarningCircle size={15} /> The in-container bridge is not reachable at this address. Start the formal
              study runtime with the command below.
            </div>
          )}
          <div className="launch-commands">
            <div>
              <span>Formal study · self-contained participant runtime</span>
              <code>./flowscope.sh run P001 A</code>
            </div>
          </div>
          <p className="launch-footnote">
            The formal-study procedure is documented in <code>study/RUNBOOK.md</code>.
          </p>
        </div>
      </div>
    )
  }

  const planText = latestPlan?.plan_text ? String(latestPlan.plan_text) : ''
  const planPlainText = latestPlan?.plan_plain_text ? String(latestPlan.plan_plain_text) : planText
  const planEngineeringText = latestPlan?.plan_engineering_text
    ? String(latestPlan.plan_engineering_text)
    : planText
  const planBlocks = parsePlanBlocks(planViewMode === 'plain' ? planPlainText : planEngineeringText)
  const latestChangeText = latestSummary?.summary_text ? String(latestSummary.summary_text) : ''
  const latestModelText = latestSummary?.model_text ? String(latestSummary.model_text) : ''
  const pendingGateKinds = new Set(gate.pending.map((item) => item.kind))
  if (riskPending) pendingGateKinds.add('c4')
  // Claude's account is part of the result review (v3); it has a chip of its
  // own only while an earlier workflow's separate acknowledgement is pending.
  const queueKinds = summaryPending ? (['c4', 'c1', 'c2', 'c3'] as const) : (['c4', 'c1', 'c2'] as const)
  const queueChips = queueKinds.map((kind) => ({
    kind,
    state: activeGateKind === kind ? 'pending' : pendingGateKinds.has(kind) ? 'queued' : 'clear',
  }))
  const c4Resolution = latestEvent(events, ['c4_exec', 'ui_risk_approve', 'ui_risk_cancel'])
  const modeHeld = pendingDecision?.kind === 'mode'
  // Declining automatic edits cannot switch Claude Code back; the participant does (Shift+Tab).
  const lastModeDecision = [...events].reverse()
    .find((event) => (event.event === 'ui_risk_cancel' || event.event === 'ui_risk_approve') && event.kind === 'mode')
  const lastModeEvent = latestEvent(events, ['mode_change', 'mode_observed'])
  const switchBackNeeded = Boolean(
    lastModeDecision?.event === 'ui_risk_cancel'
    && lastModeEvent?.mode === 'acceptEdits' && lastModeEvent.t <= lastModeDecision.t,
  )
  const repository = repositoryLabel(session.instance)
  const taskBody = task?.text.replace(/^#\s+Task\s*\n+/i, '') || ''

  const renderWorkspace = () => (
    <div className="view workspace-view">
      <div className="workspace-grid">
        <aside className={`decision-rail ${gate.locked ? 'locked' : ''}`} ref={decisionRailRef} tabIndex={-1} aria-labelledby="decisions-heading">
          <h1 className="visually-hidden">Workspace</h1>
          <div className="rail-heading">
            <div>
              <h2 id="decisions-heading">Your decisions</h2>
            </div>
            <span className="rail-pending"><strong className={activeGateKind ? `gate-${activeGateKind}` : ''}>{pendingGateKinds.size}</strong> pending</span>
          </div>
          <div className="gate-queue" aria-label="Decision queue">
            {queueChips.map((chip) => (
              <span className={`queue-chip ${chip.kind} ${chip.state}`} key={chip.kind}>
                {GATE_NAMES[chip.kind]} <em>{chip.state}</em>
              </span>
            ))}
            <span className="queue-note">one decision at a time · commands first</span>
          </div>

          <div className="decision-spine">
          <section className={`decision-card intent-card ${planPending ? 'needs-action' : ''} ${activeGateKind === 'c1' ? 'active-gate' : ''}`} data-active={activeGateKind === 'c1'} data-resolved={Boolean(latestPlanDecision)}>
            <header>
              <span className="dimension-chip c1" aria-hidden="true" />
              <div>
                <span>Plan</span>
                <strong role="heading" aria-level={3}>
                  {planRevisionAwaitingDetail
                    ? 'Type your change in the terminal'
                    : planRevisionUnanswered
                      ? 'No revised plan yet'
                    : planAwaitingRevisedPlan
                      ? 'Waiting for the revised plan'
                      : planPending
                        ? 'Plan awaits your decision'
                        : latestPlanDecision?.event === 'c1_confirm' || latestPlanDecision?.event === 'c1_implicit_confirm'
                          ? 'Plan confirmed'
                          : latestPlan
                            ? 'Plan decided'
                            : 'No plan yet'}
                </strong>
              </div>
              <time>{activeGateKind === 'c1' ? 'now' : latestPlanDecision ? 'resolved' : c1Gate ? 'queued' : '—'}</time>
            </header>
            <div className="content-switch" role="group" aria-label="Plan detail level">
              <button type="button" aria-pressed={planViewMode === 'plain'} className={planViewMode === 'plain' ? 'active' : ''} disabled={!latestPlan} onClick={() => choosePlanView('plain')}>
                Plain-language
              </button>
              <button type="button" aria-pressed={planViewMode === 'engineering'} className={planViewMode === 'engineering' ? 'active' : ''} disabled={!latestPlan} onClick={() => choosePlanView('engineering')}>
                Engineering details
              </button>
            </div>
            {latestPlan ? (
              <>
                {planBlocks.length ? (
                  <div className={`plan-preview ${planViewMode}`}>
                    {planBlocks.map((block, index) => {
                      // A field renders as its own labelled block (label on its
                      // own line) rather than a bold run-in, so Goal/Acceptance
                      // read as sections instead of one dense paragraph.
                      if (block.type === 'field') return (
                        <div className="plan-field" key={index}>
                          <span className="plan-head">{block.label}</span>
                          <p>{renderInlineCode(block.value)}</p>
                        </div>
                      )
                      if (block.type === 'header') return <p className="plan-head" key={index}>{block.text}</p>
                      if (block.type === 'list') {
                        const items = block.items.map((item, itemIndex) => <li key={itemIndex}>{renderInlineCode(item)}</li>)
                        return block.ordered ? <ol className="plan-list" key={index}>{items}</ol> : <ul className="plan-list" key={index}>{items}</ul>
                      }
                      return <p key={index}>{renderInlineCode(block.text)}</p>
                    })}
                  </div>
                ) : (
                  <p className="card-note">The full [PLAN] block is in the terminal transcript.</p>
                )}
                <p className="plan-footnote">Both views describe the same plan version. Engineering details are authoritative; Plain-language is a simplified explanation.</p>
              </>
            ) : (
              <p className="card-note">
                When Claude proposes a [PLAN], its plain-language and engineering views appear here for one panel decision.
              </p>
            )}
            {planPending && activeGateKind === 'c1' ? (
              c1Gate?.state === 'decision' || !c1Gate?.state ? (
                /* Two equal options: the panel must not favour approving over revising. */
                <div className="equal-actions">
                  <button type="button" className="secondary-button" onClick={requestPlanRevision}>Revise</button>
                  <button type="button" className="secondary-button" onClick={confirmPlan}><Check size={16} /> Approve next step</button>
                </div>
              ) : planRevisionAwaitingDetail ? (
                <div className="revision-detail">
                  <p className="card-note"><strong>Type what should change in the terminal</strong>, then press Enter. Claude answers with a revised plan.</p>
                  <div className="equal-actions">
                    <button type="button" className="secondary-button" onClick={() => setTerminalFocus((count) => count + 1)}>Go to the terminal</button>
                    <button type="button" className="secondary-button" onClick={cancelPlanRevision}>Back to the plan decision</button>
                  </div>
                </div>
              ) : planRevisionUnanswered ? (
                <div className="revision-detail">
                  <p className="card-note">Claude replied without a revised plan. Choose how to continue.</p>
                  {/* Three equal ways out, so the panel can never stay stuck here. */}
                  <div className="equal-actions stacked">
                    <button type="button" className="secondary-button" onClick={rerequestPlan}>Ask Claude for the revised plan</button>
                    <button type="button" className="secondary-button" onClick={confirmPlan}><Check size={16} /> Approve the plan shown</button>
                    <button type="button" className="secondary-button" onClick={requestPlanRevision}>Revise again</button>
                  </div>
                </div>
              ) : (
                <div className="waiting-line"><CircleNotch size={14} className="spin" /> Claude is answering your revision. Terminal input stays held.</div>
              )
            ) : planPending ? (
              <div className="waiting-line"><LockKey size={14} /> Make the earlier decision first.</div>
            ) : (
              latestPlanDecision && (
                <div className="resolved-line"><Check size={15} /> Explicit decision captured at {formatClock(latestPlanDecision.t)}</div>
              )
            )}
          </section>

          <section className={`decision-card review-card ${c2Gate ? 'needs-action' : ''} ${activeGateKind === 'c2' || awaitingNextStep ? 'active-gate' : ''}`} data-active={activeGateKind === 'c2'} data-resolved={Boolean(reviewDecision)}>
            <header>
              <span className="dimension-chip c2" aria-hidden="true" />
              <div>
                <span>Result review</span>
                <strong role="heading" aria-level={3}>{c2Gate?.stageResult ? 'Stage result awaits your decision' : c2Gate ? 'Evidence review required' : 'Cumulative change review'}</strong>
              </div>
              <time>{activeGateKind === 'c2' ? 'now' : reviewDecision === 'accepted' ? 'resolved' : 'queued'}</time>
            </header>
            <div className="quick-stats">
              <span><b>{diffStats.files}</b> files</span>
              <span className="added"><b>+{diffStats.additions}</b> added</span>
            </div>
            {/* Kept out of the quick-stats row above: those are facts about the
                repository, with no actor. Test runs are somebody's action, and
                summing Claude's with the participant's let Claude's
                verification be read as the participant's own — the one number
                where that conflation does the most damage, since whether the
                participant checked for themselves is what C2 measures. */}
            <div className="test-attribution">
              <span className="test-attribution-label">Tests</span>
              <button
                type="button"
                className="test-attribution-toggle"
                aria-expanded={testDetailOpen}
                onClick={() => setTestDetailOpen((open) => !open)}
                disabled={!testRuns.length}
              >
                <span>Claude <b>{testRuns.filter((run) => run.actor === 'claude').length}</b></span>
                <span className="test-attribution-sep">·</span>
                <span>checks you selected <b>{selectedChecks}</b></span>
                {testRuns.some((run) => run.actor === 'participant') && <span>legacy manual tests <b>{testRuns.filter((run) => run.actor === 'participant').length}</b></span>}
                {testRuns.length > 0 && (testDetailOpen ? <CaretUp size={12} /> : <CaretDown size={12} />)}
              </button>
            </div>
            {testDetailOpen && testRuns.length > 0 && (
              <ul className="test-attribution-detail">
                {testRuns.map((run, index) => (
                  <li key={`${run.t}-${index}`} className={run.actor}>
                    <span className="test-run-actor">{run.actor === 'claude' ? 'Claude' : 'You'}</span>
                    <code>{run.command}</code>
                    {run.exitCode !== undefined && (
                      <span className={`test-run-outcome ${run.exitCode === 0 ? 'passed' : 'failed'}`}>
                        exit {run.exitCode}{run.durationMs === undefined ? '' : ` · ${Math.round(run.durationMs / 1000)}s`}
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            )}
            <p className="card-note">After each approved step, open the review. It opens on Claude's explanation of the step; the check results and the diff are on the other tabs. Then check something, change something, or accept the step.</p>
            {awaitingNextStep && (
              <div className="next-step-choice">
                <strong>Step accepted. What next?</strong>
                {/* Two equal, neutral options: the panel must not nudge towards either. */}
                <div className="next-step-actions">
                  <button type="button" className="secondary-button" onClick={requestNextStep}><ArrowRight size={15} /> Ask Claude for the next step</button>
                  <button type="button" className="secondary-button" disabled={Boolean(completionBlockedReason)} onClick={() => setCompleteConfirmOpen(true)}><ClipboardText size={15} /> Complete Part {session.phase}</button>
                </div>
                <p className="card-note">Or type your own instruction in the terminal.</p>
              </div>
            )}
            <button type="button" className="full-button" onClick={openReview}>
              <Eye size={16} /> Open linked review <ArrowRight size={15} />
            </button>
            {c2Gate && activeGateKind !== 'c2' && (
              <div className="waiting-line"><LockKey size={14} /> Waiting behind {activeGateKind?.toUpperCase()}.</div>
            )}
            {!c2Gate && reviewDecision && (
              <div className="resolved-line c2"><Check size={14} /> {reviewDecision === 'accepted' ? 'Evidence review accepted' : 'Revision requested · awaiting new evidence'}</div>
            )}
          </section>

          {/* v3 shows Claude's account of the code only in Review, where it opens
              first; a copy here would split its exposure (the C3 trace is the time
              it is on screen in Review) and put Claude's account before the evidence.
              A separate acknowledgement exists only in earlier workflows; if one is
              ever pending, this card keeps the panel from stalling on it. */}
          {summaryPending && (
            <section className={`decision-card summary-card needs-action ${activeGateKind === 'c3' ? 'active-gate' : ''}`} data-active={activeGateKind === 'c3'}>
              <header>
                <span className="dimension-chip c3" aria-hidden="true" />
                <div>
                  <span>Claude's account of the code</span>
                  <strong role="heading" aria-level={3}>Claude's account awaits acknowledgement</strong>
                </div>
                <time>{activeGateKind === 'c3' ? 'now' : 'queued'}</time>
              </header>
              <p className="card-note">Read Claude's account in Review, then acknowledge it here.</p>
              <div className="equal-actions">
                <button type="button" className="secondary-button" onClick={openReview}><Eye size={15} /> Open Review</button>
                <button type="button" className="secondary-button" disabled={activeGateKind !== 'c3'} onClick={acknowledgeSummary}><Check size={15} /> Acknowledge</button>
              </div>
            </section>
          )}
          </div>
        </aside>

        <div className="terminal-column">
          <TerminalPane
            session={session}
            inputLocked={terminalInputLocked || Boolean(session.partComplete)}
            focusSignal={terminalFocus}
            hint={planRevisionAwaitingDetail ? 'Type what should change in the plan, then press Enter.' : ''}
            lockTitle={session.partComplete ? `Part ${session.phase} complete` : terminalLockTitle}
            lockDetail={
              session.partComplete
                ? questionnaire
                  ? 'The questionnaire is recorded. The transcript remains available for researcher reference.'
                  : 'The transcript stays here for reference; finish the questionnaire in the panel.'
                : terminalLockDetail
            }
            lockKind={session.partComplete ? 'end' : activeGateKind}
            partStarted={Boolean(partStart)}
            onEndUndo={session.partComplete && !questionnaire && !partEndedByResearcher ? reopenPart : undefined}
            onFocusGate={terminalInputLocked && activeGateKind
              ? () => {
                  const card = document.querySelector<HTMLElement>('.decision-card.active-gate')
                  card?.scrollIntoView({ behavior: 'smooth', block: 'center' })
                  card?.querySelector<HTMLElement>('button:not([disabled]), textarea, input')?.focus()
                }
              : undefined}
            // F6: to the decision that is waiting (a held command sits in the right
            // column), otherwise to the decisions on the left.
            onLeaveTerminal={() => {
              const card = document.querySelector<HTMLElement>('.decision-card.active-gate')
              if (card) {
                card.scrollIntoView({ block: 'nearest' })
                card.querySelector<HTMLElement>('button:not([disabled]), textarea, input')?.focus()
              } else {
                decisionRailRef.current?.focus()
              }
            }}
          />
        </div>

        {/* Right column (two columns below 1440 px: it stacks under the decisions). */}
        <aside className="safety-rail" aria-label="Commands and recovery">
          <section className={`decision-card risk-card gate-card-c4 ${riskPending ? 'needs-action' : ''} ${activeGateKind === 'c4' ? 'active-gate' : ''} ${riskPending || switchBackNeeded ? '' : 'compact'}`} data-active={activeGateKind === 'c4'} data-resolved={Boolean(c4Resolution)}>
            {riskPending || switchBackNeeded ? (
              <header>
                <span className="dimension-chip c4" aria-hidden="true" />
                <div>
                  <span>Command approval</span>
                  <strong role="heading" aria-level={3}>{modeHeld ? 'Automatic edits need your decision' : riskPending ? 'Command held before execution' : 'Switch back to confirming edits'}</strong>
                </div>
                <time>{riskPending ? 'now' : 'pending'}</time>
              </header>
            ) : (
              /* Idle: one line. A held command expands the card and takes the focus. */
              <header className="compact-header">
                <span className="dimension-chip c4" aria-hidden="true" />
                <strong role="heading" aria-level={3}>Command approval</strong>
                <span className="compact-status">
                  {c4Resolution ? (c4Resolution.event === 'ui_risk_cancel' ? 'Last: cancelled, nothing ran' : 'Last: approved once') : 'No command waiting'}
                </span>
              </header>
            )}
            {riskPending ? (
              <>
                <span className="held-label">Held before execution</span>
                {modeHeld ? (
                  <p>Claude Code was switched to accept file edits without asking. Claude's next edit is held: allow automatic edits for the rest of this Part, or keep confirming each edit.</p>
                ) : (
                  <code>{String(pendingDecision?.cmd || 'High-risk command')}</code>
                )}
                <p>Nothing has run yet.{c4Remaining !== null && <> Decide within <strong className="c4-countdown">{formatTimer(c4Remaining * 1000)}</strong>; without a decision {modeHeld ? 'the edit is not made' : 'the command is not run'} and Claude asks again.</>}</p>
                {c4Remaining !== null && c4Remaining <= C4_WARNING_S && (
                  <p className="c4-warning" role="alert">Less than {C4_WARNING_S} seconds left to decide.</p>
                )}
                <div className="equal-actions">
                  <button type="button" className="secondary-button" disabled={decisionBusy} onClick={() => handleRisk('cancel')}>{modeHeld ? 'Keep confirming each edit' : <><X size={15} /> Cancel</>}</button>
                  <button type="button" className="secondary-button" disabled={decisionBusy} onClick={() => handleRisk('approve')}>{modeHeld ? 'Allow automatic edits' : 'Approve once'}</button>
                </div>
              </>
            ) : switchBackNeeded ? (
              <p className="c4-warning" role="status">Press <strong>Shift+Tab</strong> in the terminal until it no longer shows that edits are accepted automatically. Until then, Claude's edits are refused.</p>
            ) : null}
          </section>
          <div className="recovery-point">
            <ClockCounterClockwise size={17} />
            <div>
              <span>Latest recovery point</span>
              <strong>{checkpoints.length ? `Checkpoint ${checkpoints[0]}` : 'No checkpoint yet'}</strong>
            </div>
            {/* Enabled from handoff onward: the baseline is a valid target even
                before Claude's first change creates flowscope-cp-1. */}
            <button type="button" disabled={!checkpoints.length && !partStart} onClick={openRollback}>Roll back…</button>
          </div>
        </aside>
      </div>
    </div>
  )

  const renderTask = () => (
    <div className="view task-view">
      <header className="view-header">
        <div>
          <span className="eyebrow">Part {session.phase} · task sheet</span>
          <h1>{task ? task.title : 'The task sheet is loading'}</h1>
          <p>
            This is the same TASK.md that lives in the environment. Read it before and during the work as often as
            you need.
          </p>
        </div>
        <span className="task-file-label"><FileText size={15} /> TASK.md</span>
      </header>
      <article className="task-sheet">
        {task ? (
          <>
            <div className="task-issue-meta">
              <span>Repository</span>
              <code>{repository}</code>
            </div>
            <h2 className="task-issue-title">{task.title}</h2>
            <div className="markdown-body">
              <ReactMarkdown>{taskBody}</ReactMarkdown>
            </div>
          </>
        ) : (
          <div className="loading-panel"><CircleNotch className="spin" /> Waiting for the environment to expose TASK.md…</div>
        )}
      </article>
      {!partStart && (
        <div className="task-start-panel">
          <div>
            <span className="eyebrow">Ready when you are</span>
            <p>Start the timer after you understand the reported behaviour.</p>
          </div>
          <button type="button" className="primary-button" disabled={!task || !session.running} onClick={beginPart}>
            <Play size={15} /> Begin Part {session.phase}
          </button>
        </div>
      )}
      {partStart && (
        <div className="task-continue-panel">
          <button type="button" className="secondary-button" onClick={() => setView('workspace')}>
            Continue to workspace <ArrowRight size={15} />
          </button>
        </div>
      )}
    </div>
  )

  const reviewTabs: { id: ReviewTab; label: string }[] = [
    { id: 'explanation', label: "Claude's explanation" },
    { id: 'checks', label: `Check results${quickResults.length + earlierChecks.length + reruns.length ? ` (${quickResults.length + earlierChecks.length + reruns.length})` : ''}` },
    { id: 'diff', label: 'Diff' },
    { id: 'file', label: 'Current file' },
  ]

  const chooseReviewMode = (mode: 'check' | 'change') => {
    setReviewMode(mode)
    window.setTimeout(() => document.getElementById('review-request')?.focus(), 0)
  }

  const renderAccount = (text: string, tag: string) => {
    const fields = parseTaggedFields(text)
    if (fields.length) {
      return (
        <dl className="model-fields">
          {fields.map((field, index) => (
            <div key={`${field.key}-${index}`}><dt>{field.key}</dt><dd>{renderInlineCode(field.value)}</dd></div>
          ))}
        </dl>
      )
    }
    const raw = accountText(text)
    return raw ? <p className="account-raw">{raw}</p> : <p className="card-note">No {tag} was supplied for this step.</p>
  }

  const renderReview = () => (
    <div className="view review-view">
      <div className="review-bar">
        <span className="eyebrow">{c2Gate?.stageResult ? 'Result of the last step' : 'All changes so far'}</span>
        <button type="button" className="secondary-button" onClick={() => setView('workspace')}>
          Back to your decisions
        </button>
      </div>
      <div className="review-layout">
        <main className={`review-workbench ${treeCollapsed ? 'tree-collapsed' : ''}`}>
          <RepositoryTree
            files={fileList}
            changedFiles={reviewChangedFiles}
            activePath={activeFile?.path}
            loading={filesLoading}
            onOpen={openFile}
            allChangesActive={!activeFile}
            onAllChanges={showAllChanges}
            collapsed={treeCollapsed}
            onToggleCollapsed={() => setTreeCollapsed((collapsed) => !collapsed)}
          />

          <section className="review-code-panel">
            <div className="review-tabs" role="tablist" aria-label="Evidence">
              {reviewTabs.map((tab) => (
                <button
                  type="button"
                  role="tab"
                  key={tab.id}
                  id={`review-tab-${tab.id}`}
                  aria-selected={reviewTab === tab.id}
                  aria-controls="review-tab-panel"
                  className={reviewTab === tab.id ? 'active' : ''}
                  onClick={() => setReviewTab(tab.id)}
                >
                  {tab.label}
                </button>
              ))}
            </div>

            <div className={`review-tab-body ${reviewTab}`} role="tabpanel" id="review-tab-panel" aria-labelledby={`review-tab-${reviewTab}`}>
              {reviewTab === 'explanation' && (
                <div className="explanation-panel">
                  {latestSummary ? (
                    <>
                      <section>
                        <h3>What changed</h3>
                        {renderAccount(latestChangeText, 'change summary')}
                      </section>
                      <section>
                        <h3>Claude's account of the code</h3>
                        {renderAccount(latestModelText, 'account of the code')}
                      </section>
                      <p className="model-footnote"><Brain size={13} /> This is Claude's own account, not a verified fact.</p>
                    </>
                  ) : (
                    <p className="card-note">After an approved step, Claude's explanation of what changed appears here.</p>
                  )}
                </div>
              )}

              {reviewTab === 'checks' && (
                <div className="checks-panel">
                  {quickResults.length === 0 && reruns.length === 0 && earlierChecks.length === 0 && (
                    <p className="card-note">No check has been run yet. Choose “Check something” to ask for one.</p>
                  )}
                  {quickResults.map((result, index) => (
                    <details className="quick-check-evidence" key={index} open>
                      <summary>{result.status === 'timed_out' ? 'Not completed — time budget reached' : result.status === 'not_run' ? 'Not run' : result.status === 'failed' ? 'Command failed' : 'Command completed'} · {formatDuration(Number(result.durationMs || 0))}{testSummary(result.output) && <> · <strong>{testSummary(result.output)}</strong></>}</summary>
                      <p>{result.status === 'not_run' ? 'Requested command' : 'Executed command'} <code>{String(result.command || '')}</code></p>
                      {result.exitCode != null && <p>Exit code: {String(result.exitCode)}</p>}
                      {result.envMutation === true && <p className="env-note">This command installs software: it changed the environment, not the repository.</p>}
                      <pre>{String(result.output || '(no output)')}</pre>
                      {Boolean(result.output_truncated) && <p>Only the last 12 kB of output is shown and recorded.</p>}
                      {result.rerunnable === true && (
                        <button type="button" className="secondary-button" aria-label={`Run again without Claude: ${String(result.command || '')}`} disabled={rerunBusy !== null || turnInProgress || Boolean(session.partComplete)} onClick={() => rerunCheck(result.t)}>
                          {rerunBusy === result.t ? <CircleNotch size={14} className="spin" /> : <ArrowClockwise size={14} />} Run again without Claude
                        </button>
                      )}
                    </details>
                  ))}
                  {reruns.map((result) => (
                    <details className="quick-check-evidence rerun" key={result.t}>
                      <summary>Your re-run · {result.status === 'timed_out' ? 'not completed' : result.status === 'failed' ? 'failed' : 'completed'} · {formatDuration(Number(result.durationMs || 0))}{testSummary(result.output) && <> · <strong>{testSummary(result.output)}</strong></>}</summary>
                      <p>Ran <code>{String(result.command || '')}</code> without Claude at {formatClock(result.t)}</p>
                      <pre>{String(result.output || '(no output)')}</pre>
                    </details>
                  ))}
                  {earlierChecks.length > 0 && (
                    <details className="earlier-checks" open={quickResults.length === 0}>
                      <summary>Earlier checks ({earlierChecks.length}) — run one again without Claude</summary>
                      <ul>
                        {earlierChecks.map((check) => (
                          <li key={check.t}>
                            <code>{String(check.command || '')}</code>
                            <span>{testSummary(check.output) || String(check.status)}</span>
                            <button type="button" className="secondary-button" aria-label={`Run again: ${String(check.command || '')}`} disabled={rerunBusy !== null || turnInProgress || Boolean(session.partComplete)} onClick={() => rerunCheck(check.t)}>
                              {rerunBusy === check.t ? <CircleNotch size={14} className="spin" /> : <ArrowClockwise size={14} />} Run again
                            </button>
                          </li>
                        ))}
                      </ul>
                    </details>
                  )}
                </div>
              )}

              {(reviewTab === 'diff' || reviewTab === 'file') && (
                <>
                  {reviewTab === 'diff' && (
                    <div className="review-toolbar">
                      <label className="comparison-picker">
                        <GitCommit size={14} />
                        <span>Compare</span>
                        <select value={selectedCheckpoint} onChange={(event) => selectComparison(event.target.value)}>
                          <option value="">All changes · study baseline → current code</option>
                          {checkpointList.map((checkpoint) => (
                            <option key={checkpoint.tag} value={checkpoint.tag}>{checkpointComparisonLabel(checkpoint.tag)}</option>
                          ))}
                        </select>
                      </label>
                      {stepDiffNote && <span className="step-diff-note">{stepDiffNote}</span>}
                      <div className="diff-stats">
                        <span><strong>{reviewDiffStats.files}</strong> files</span>
                        <span className="added">+{reviewDiffStats.additions}</span>
                        <span className="removed">−{reviewDiffStats.deletions}</span>
                      </div>
                    </div>
                  )}
                  {reviewTab === 'diff' && selectedCheckpoint && checkpointSummaries[Number(selectedCheckpoint.split('-').pop())] && (
                    <div className="checkpoint-detail">
                      <GitCommit size={13} />
                      <span><strong>Checkpoint {checkpointNumber(selectedCheckpoint)} includes:</strong> {renderInlineCode(checkpointSummaries[checkpointNumber(selectedCheckpoint)])}</span>
                    </div>
                  )}
                  <div className="source-bar">
                    <div className="source-title">
                      {activeFile ? <FileCode size={14} /> : <Files size={14} />}
                      <strong>{activeFile?.path || 'All participant changes'}</strong>
                      {activeFile && reviewChangedFiles.has(activeFile.path) && <span className="changed-badge">M</span>}
                    </div>
                  </div>
                  <div className="review-source-content">
                    {diffLoading || (selectedCheckpoint && checkpointLoading) ? (
                      <div className="loading-panel"><CircleNotch size={20} className="spin" /> Reading repository snapshot…</div>
                    ) : reviewTab === 'diff' ? (
                      <DiffViewer diff={reviewDiff} selectedPath={activeFile?.path} />
                    ) : fileLoading ? (
                      <div className="loading-panel"><CircleNotch size={20} className="spin" /> Reading file…</div>
                    ) : activeFile ? (
                      <div className="file-viewer linked-file-viewer">
                        {activeFile.truncated && <span className="truncated-flag">first 200 kB shown</span>}
                        <pre>{activeFile.content}</pre>
                      </div>
                    ) : (
                      <div className="diff-empty"><FileCode size={28} /><strong>Select a file</strong><span>Choose a repository file to read its current content.</span></div>
                    )}
                  </div>
                </>
              )}
            </div>
          </section>
        </main>
        <aside className="verification-panel" aria-label="Your decision">
          <section className="verification-section decision-section">
            <header><Stamp size={19} /><div><span>Your decision</span><strong>{c2Gate?.stageResult ? 'What happens next?' : 'Accept or request revision'}</strong></div></header>
            {c2Gate?.stageResult ? (
              <>
                {/* Three equal options; choosing the kind of request first keeps a
                    change from being sent as a check. */}
                <div className="decision-options" role="group" aria-label="What happens next">
                  <button type="button" className="decision-option" aria-pressed={reviewMode === 'check'} disabled={activeGateKind !== 'c2'} onClick={() => chooseReviewMode('check')}>
                    <strong><Flask size={15} /> Check something</strong>
                    <span>Claude runs commands to answer your question and changes nothing.</span>
                  </button>
                  <button type="button" className="decision-option" aria-pressed={reviewMode === 'change'} disabled={activeGateKind !== 'c2'} onClick={() => chooseReviewMode('change')}>
                    <strong><PaperPlaneTilt size={15} /> Change something</strong>
                    <span>Claude proposes a new plan for your approval first.</span>
                  </button>
                  <button type="button" className="decision-option" disabled={activeGateKind !== 'c2'} onClick={acceptDiff}>
                    <strong><Check size={15} /> Accept this step</strong>
                    <span>Keep this result and decide the next move.</span>
                  </button>
                </div>
                {reviewMode && (
                  <div className="decision-compose">
                    <label htmlFor="review-request">{reviewMode === 'check' ? 'What should Claude check?' : 'What should change?'}</label>
                    <textarea id="review-request" value={reviewNote} onChange={(event) => editReviewNote(event.target.value)} rows={3}
                      placeholder={reviewMode === 'check' ? 'A question about the result, in your own words…' : 'What should be different, in your own words…'} />
                    {/* Suggestions stay visibly secondary to the participant's own words (D5). */}
                    {reviewMode === 'check' && Array.isArray(latestSummary?.check_options) && latestSummary.check_options.length > 0 && (
                      <div className="check-suggestions">
                        <span>Claude suggests (optional):</span>
                        <ul>
                          {latestSummary.check_options.map((option, index) => (
                            <li key={index}>
                              <button type="button" className="link-button" onClick={() => { setReviewNote(String(option)); setNoteOrigin(String(option)) }}>{String(option)}</button>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                    <div className="equal-actions">
                      <button type="button" className="secondary-button" onClick={() => { setReviewMode(null); setReviewNote(''); setNoteOrigin(null) }}>Cancel</button>
                      <button type="button" className="secondary-button" disabled={!reviewNote.trim() || activeGateKind !== 'c2'} onClick={reviewMode === 'check' ? requestStepCheck : requestDiffRevision}>
                        <PaperPlaneTilt size={15} /> {reviewMode === 'check' ? 'Send the check' : 'Send the change'}
                      </button>
                    </div>
                    <p className="card-note">{reviewMode === 'check' ? 'Commands share a 60-second budget, plus time for Claude to respond.' : 'Nothing changes until you approve the new plan.'}</p>
                  </div>
                )}
              </>
            ) : (
              <div className="decision-compose">
                <label htmlFor="review-request">Revision note</label>
                <textarea id="review-request" value={reviewNote} onChange={(event) => editReviewNote(event.target.value)} rows={3} placeholder="Describe a concern in your own words…" />
                <div className="equal-actions">
                  <button type="button" className="secondary-button" disabled={activeGateKind !== 'c2'} onClick={acceptDiff}><Check size={16} /> Accept the review</button>
                  <button type="button" className="secondary-button" disabled={!reviewNote.trim() || !['c2', 'c3'].includes(activeGateKind || '')} onClick={requestDiffRevision}><PaperPlaneTilt size={15} /> Request revision</button>
                </div>
              </div>
            )}
            {!c2Gate && (
              <p className="card-note">No result is waiting for a decision. The evidence stays available here.</p>
            )}
            {reviewDecision && (
              <div className={`decision-recorded ${reviewDecision}`}>
                <CheckCircle size={16} />
                Last decision: {reviewDecision === 'accepted' ? 'accepted' : 'revision requested'}
              </div>
            )}
          </section>
          <div className="method-note"><Info size={16} /><span>A check covers only the question you asked. Command success does not establish full correctness. Official evaluation runs after the interview in a separate researcher-only container.</span></div>
        </aside>
      </div>
    </div>
  )

  const navItems: { id: ViewId; label: string }[] = [
    { id: 'task', label: 'Task' },
    { id: 'workspace', label: 'Workspace' },
    { id: 'review', label: 'Review' },
  ]

  // Researcher setup precedes the participant session: the bridge starts every
  // session in "setup", where nothing is recorded or timed and the instrument
  // is silent, so Claude Code can be configured first. A PIN opens it; the
  // hand-off re-baselines the repository and starts the participant flow.
  if (session.stage === 'setup') {
    if (!setupUnlocked) {
      return (
        <div className="app-shell fs-surface ended-shell" data-flow-theme={theme}>
          <div className="ended-takeover">
            <div className="ended-emblem"><Flask size={40} /></div>
            <span className="eyebrow">Researcher setup</span>
            <h1>Configure the environment before the participant begins.</h1>
            <p>Enter the researcher PIN to open the configuration terminal. Nothing is recorded or timed until you hand the session over.</p>
            <ResearcherGate onUnlock={() => setSetupUnlocked(true)} />
          </div>
        </div>
      )
    }
    return (
      <div className="app-shell fs-surface" data-flow-theme={theme}>
        <header className="topbar">
          <div className="topbar-primary">
            <div className="product-name">
              <strong>FlowScope</strong>
              <span>Researcher setup</span>
            </div>
            <div className="session-meta">
              <span className="mode-chip setup">Setup · not recorded</span>
              <code className="instance-label">{repositoryLabel(session.instance)}</code>
              <button type="button" className="theme-button" onClick={cycleTheme} title="Theme: auto → day → night">
                {themeChoice === 'auto' ? <CircleHalf size={15} /> : themeChoice === 'light' ? <Sun size={15} /> : <Moon size={15} />}
                <span>{themeChoice === 'auto' ? 'Auto' : themeChoice === 'light' ? 'Day' : 'Night'}</span>
              </button>
              <button type="button" className="complete-button" onClick={() => setHandoffConfirmOpen(true)}>
                <Play size={15} /> Start participant session
              </button>
            </div>
          </div>
          <div className="press-rule"><span /></div>
        </header>
        <main className="main-shell">
          <div className="view setup-view">
            <div className="setup-banner">
              <Flask size={16} />
              <span>
                <strong>Configure Claude Code here.</strong> Sign in, pick the model and effort, check the
                environment. The instrument is fully silent and the clock has not started. Do not manipulate files in
                the repository as handing over commits the current state as the participant's baseline, so anything left here reaches every measurement.
              </span>
            </div>
            {/* Same wrapper the workspace uses: it is what lets the terminal
                shrink with the window instead of clipping at a stale width. */}
            <div className="terminal-column">
              <TerminalPane session={session} partStarted={false} />
            </div>
          </div>
        </main>
        {handoffConfirmOpen && (
          <div className="modal-backdrop">
            <section className="modal-card confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="handoff-title" ref={handoffDialogRef}>
              <div className="warning-symbol"><Play size={22} /></div>
              <span className="eyebrow">Hand over · one way</span>
              <h2 id="handoff-title">Start the participant session?</h2>
              <p>This commits the current repository state as the participant's baseline, clears Claude's conversation, and switches the instrument on. You cannot return to setup afterwards.</p>
              <p className="card-note">Finish login and any first-run prompts first: the hand-off types <code>/clear</code> into the terminal, so Claude Code must be sitting at an idle prompt.</p>
              <div className="modal-actions">
                <button type="button" className="secondary-button" onClick={() => setHandoffConfirmOpen(false)}>Cancel</button>
                <button type="button" className="primary-button" onClick={beginParticipantSession}><Play size={14} /> Start participant session</button>
              </div>
            </section>
          </div>
        )}
        <div className="toast-region" role="status">{toast?.tone === 'info' && <div className="toast-message"><CheckCircle size={17} />{toast.message}</div>}</div>
        <div className="toast-region" role="alert">{toast?.tone === 'error' && <div className="toast-message error"><WarningCircle size={17} />{toast.message}<button type="button" className="toast-close" aria-label="Dismiss message" onClick={() => setToast(null)}><X size={14} /></button></div>}</div>
      </div>
    )
  }

  // Withdrawal outranks completion and is checked first: it is a permanent
  // takeover, so nothing below this point — no navigation, no terminal, no
  // gate — is ever constructed once a participant has stopped. The optional
  // exit form is rendered inside the takeover rather than before it, so the
  // participant is already out of the instrument while answering it.
  if (sessionWithdrawn) {
    return (
      <div className="app-shell fs-surface ended-shell" data-flow-theme={theme}>
        <div className="ended-takeover">
          <div className="ended-emblem"><SignOut size={40} /></div>
          <span className="eyebrow">Part {session.phase} · withdrawn</span>
          <h1>You have stopped this session.</h1>
          <p>Thank you for the time you gave. Please leave this window as it is and let the researcher know you are done.</p>
          {withdrawFormOpen && (
            <section className="withdraw-form">
              <p className="withdraw-form-note">If you would like to answer, these two optional questions help us understand what happened. You may skip them.</p>
              <label>
                <span>How well did you feel you understood the current state of the code?</span>
                <ScaleSelector
                  value={withdrawConfidence ?? undefined}
                  onChange={setWithdrawConfidence}
                  low="Not at all"
                  high="Very well"
                />
              </label>
              <label>
                <span>What made you want to stop? (optional)</span>
                <textarea
                  value={withdrawReason}
                  onChange={(event) => setWithdrawReason(event.target.value)}
                  rows={3}
                />
              </label>
              <div className="modal-actions">
                <button type="button" className="secondary-button" onClick={() => submitWithdrawForm(true)}>Skip and finish</button>
                <button type="button" className="primary-button" onClick={() => submitWithdrawForm(false)}>Submit and finish</button>
              </div>
            </section>
          )}
        </div>
      </div>
    )
  }

  // Once the questionnaire is in, the participant surface remains in a common
  // read-only completion state for every runtime profile.
  if (sessionComplete) {
    return (
      <div className="app-shell fs-surface ended-shell" data-flow-theme={theme}>
        <div className="ended-takeover">
          <div className="ended-emblem"><CheckCircle size={40} /></div>
          <span className="eyebrow">Part {session.phase} · complete</span>
          <h1>Thank you! Your responses are recorded.</h1>
          <p>Please leave this window as it is and wait for the researcher's next instruction.</p>
        </div>
      </div>
    )
  }

  return (
    <div className="app-shell fs-surface" data-flow-theme={theme}>
      <header className="topbar">
        <div className="topbar-primary">
          <div className="product-name">
            <strong>FlowScope</strong>
          </div>
          <div className="session-meta">
            <span className="mode-chip part">Part {session.phase}</span>
            <code className="instance-label">{repositoryLabel(session.instance)}</code>
            <div className="session-status">
              <span className={`live-indicator ${session.running && partStart ? 'on' : ''}`} />
              <span className="status-label">
                {!session.running
                  ? 'Environment closed'
                  : !partStart
                    ? 'Waiting to begin'
                    : gate.locked
                      ? `${GATE_NAMES[gate.active?.kind || ''] || 'Decision'} pending`
                      : 'Environment live'}
              </span>
              <strong>{session.pid}</strong>
            </div>
            <button type="button" className="theme-button" onClick={cycleTheme} title="Theme: auto → day → night">
              {themeChoice === 'auto' ? <CircleHalf size={15} /> : themeChoice === 'light' ? <Sun size={15} /> : <Moon size={15} />}
              <span>{themeChoice === 'auto' ? 'Auto' : themeChoice === 'light' ? 'Day' : 'Night'}</span>
            </button>
            {questionnaire ? (
              <div className="complete-done" title="The questionnaire for this part has been submitted">
                <CheckCircle size={15} /> Part {session.phase} recorded
              </div>
            ) : (
              <button
                type="button"
                className="complete-button"
                disabled={Boolean(session.partComplete) || Boolean(completionBlockedReason)}
                onClick={() => setCompleteConfirmOpen(true)}
                title={
                  session.partComplete
                    ? `Part ${session.phase} is already complete`
                    : completionBlockedReason || `Complete Part ${session.phase} — locks the terminal and opens the questionnaire`
                }
              >
                <ClipboardText size={15} /> Complete Part {session.phase}
              </button>
            )}
            {/* Withdrawal is the participant's own exit, and consent guarantees it
                is always available: here it is on every page (Task, Workspace,
                Review) and never scrolls away. No gate, open probe or unfinished
                turn may stand in its way, and its plain styling does not
                discourage using it. */}
            <button
              type="button"
              className="withdraw-button"
              onClick={() => setWithdrawConfirmOpen(true)}
              title={`You can stop at any time, for any reason. To finish Part ${session.phase} normally instead, use Complete Part ${session.phase}.`}
            >
              <SignOut size={15} /> Stop and withdraw
            </button>
          </div>
        </div>
        <div className="press-rule"><span /></div>
        <div className="topbar-navigation">
          <nav aria-label="Primary navigation">
          {navItems.map((item) => {
            return (
              <button
                type="button"
                className={view === item.id ? 'active' : ''}
                key={item.id}
                onClick={() => {
                  if (item.id === 'review') openReview()
                  else if (item.id === 'task') openTask()
                  else setView(item.id)
                }}
                aria-current={view === item.id ? 'page' : undefined}
              >
                <span>{item.label}</span>
              </button>
            )
          })}
          </nav>
          <div className={`gate-strip ${gate.locked ? `active ${gate.active?.kind || ''}` : ''}`}>
            {gate.locked
              ? <><LockKey size={14} /> {planRevisionAwaitingDetail && activeGateKind === 'c1' ? 'Plan · type your change in the terminal' : GATE_STRIP_LABELS[gate.active?.kind || ''] || `${gate.active?.kind.toUpperCase()} active · terminal input held`}</>
              : partStart
                ? 'Trace clear · terminal input available'
                : 'Session not started'}
          </div>
        </div>
      </header>

      <main className="main-shell">

        {sessionEnded && (
          <div className="ended-banner">
            <Pulse size={15} />
            <span>
              The environment has exited. Session data stays on disk for the researcher; this window can be closed.
            </span>
          </div>
        )}

        {view === 'workspace' && renderWorkspace()}
        {view === 'task' && renderTask()}
        {view === 'review' && renderReview()}
      </main>

      <QuestionnaireDialog
        open={questionnaireOpen}
        phase={session.phase || 'A'}
        minimized={questionnaireMinimized}
        onMinimize={() => setQuestionnaireMinimized(true)}
        onReopen={session.partComplete && !questionnaire && !partEndedByResearcher ? reopenPart : undefined}
        // Minimised, not closed: the answers are kept if the participant goes back.
        onWithdraw={() => {
          setQuestionnaireMinimized(true)
          setWithdrawConfirmOpen(true)
        }}
        onClose={() => {
          setQuestionnaireOpen(false)
          setQuestionnaireMinimized(false)
          setQuestionnaireDismissedAt(Date.now())
        }}
        onSubmit={submitQuestionnaire}
      />
      {questionnaireOpen && questionnaireMinimized && (
        <button type="button" className="questionnaire-pending" onClick={() => setQuestionnaireMinimized(false)}>
          <ClipboardText size={16} /> Questionnaire in progress — resume
        </button>
      )}
      {/* Announced without taking focus: the participant may be typing in the terminal. */}
      <div className="visually-hidden" role="status">{pendingPulse && !probeMinimized ? 'A quick rating is waiting in the panel.' : ''}</div>
      <ProbeDialog
        dimension={pendingPulse?.dim as DimensionId | undefined}
        trigger={typeof pendingPulse?.trigger === 'string' ? pendingPulse.trigger : undefined}
        minimized={probeMinimized}
        onMinimize={() => setProbeMinimized(true)}
        onSubmit={submitPulse}
      />
      {pendingPulse && probeMinimized && (
        <button type="button" className="probe-pending" onClick={() => setProbeMinimized(false)}>
          <Pulse size={16} /> In-situ pulse waiting — answer
        </button>
      )}

      {rollbackOpen && (
        <div className="modal-backdrop">
          <section className="modal-card confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="rollback-title" ref={rollbackDialogRef}>
            <div className="warning-symbol"><Warning size={22} /></div>
            <span className="eyebrow">Recovery</span>
            <h2 id="rollback-title">Restore a recovery checkpoint?</h2>
            <p>This runs <code>git reset --hard</code> inside the disposable participant container. Changes after the selected checkpoint will be discarded; research logs remain protected.</p>
            <label><span>Checkpoint</span><select value={rollbackCheckpoint} onChange={(event) => setRollbackCheckpoint(event.target.value)}>
              {checkpoints.map((checkpoint) => (
                <option key={checkpoint} value={`flowscope-cp-${checkpoint}`}>Checkpoint {checkpoint}</option>
              ))}
              {baseline && <option value={STUDY_BASELINE_REF}>Original repository state (before any change)</option>}
            </select></label>
            {rollbackCheckpoint === STUDY_BASELINE_REF ? (
              <p className="rollback-detail"><strong>Restores to:</strong> the repository exactly as you received it, discarding every change made during this Part.</p>
            ) : rollbackCheckpoint && checkpointSummaries[Number(rollbackCheckpoint.split('-').pop())] ? (
              <p className="rollback-detail"><strong>Restores to:</strong> {renderInlineCode(checkpointSummaries[Number(rollbackCheckpoint.split('-').pop())])}</p>
            ) : null}
            {/* git reset --hard only restores tracked files, so without this the
                worktree keeps every file added since the target and is not
                really the state the participant chose. */}
            <label className="confirm-checkbox"><input type="checkbox" checked={rollbackClean} onChange={(event) => setRollbackClean(event.target.checked)} /><span>Also delete files created after this point (otherwise they are kept).</span></label>
            <label className="confirm-checkbox"><input type="checkbox" checked={rollbackConfirmed} onChange={(event) => setRollbackConfirmed(event.target.checked)} /><span>I understand that later code changes will be lost.</span></label>
            <div className="modal-actions"><button type="button" className="secondary-button" onClick={() => setRollbackOpen(false)}>Cancel</button><button type="button" className="danger-button" disabled={!rollbackConfirmed} onClick={performRollback}><ArrowCounterClockwise size={14} /> Restore checkpoint</button></div>
          </section>
        </div>
      )}

      {completeConfirmOpen && (
        <div className="modal-backdrop">
          <section className="modal-card confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="complete-title" ref={completeDialogRef}>
            <div className="warning-symbol"><ClipboardText size={22} /></div>
            <span className="eyebrow">Part {session.phase} · completion</span>
            <h2 id="complete-title">Complete Part {session.phase}?</h2>
            <p>This locks the terminal to read-only and opens the final questionnaire. Your transcript stays visible. If you clicked this by mistake you can still reopen the task — until the questionnaire is submitted.</p>
            {completionBlockedReason && <p className="card-note">{completionBlockedReason}</p>}
            <div className="modal-actions">
              <button type="button" className="secondary-button" onClick={() => setCompleteConfirmOpen(false)}>Cancel</button>
              <button type="button" className="primary-button" disabled={Boolean(completionBlockedReason)} onClick={completePart}><ClipboardText size={14} /> Complete Part {session.phase}</button>
            </div>
          </section>
        </div>
      )}

      {withdrawConfirmOpen && (
        <div className="modal-backdrop">
          <section className="modal-card confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="withdraw-title" ref={withdrawDialogRef}>
            <div className="warning-symbol"><SignOut size={22} /></div>
            <span className="eyebrow">Your choice</span>
            <h2 id="withdraw-title">Stop this session?</h2>
            {/* States the consequences plainly and gives no reason to stay:
                a withdrawal prompt must not read as an attempt to talk the
                participant out of leaving. */}
            <p>You can stop at any time and you do not need to give a reason. The work you have done so far is kept but will not be scored, and you will not return to the task.</p>
            <div className="modal-actions">
              <button type="button" className="secondary-button" onClick={() => setWithdrawConfirmOpen(false)}>Go back to the task</button>
              <button type="button" className="danger-button" onClick={confirmWithdraw}><SignOut size={14} /> Stop and withdraw</button>
            </div>
          </section>
        </div>
      )}

      <div className="toast-region" role="status">{toast?.tone === 'info' && <div className="toast-message"><CheckCircle size={17} />{toast.message}</div>}</div>
        <div className="toast-region" role="alert">{toast?.tone === 'error' && <div className="toast-message error"><WarningCircle size={17} />{toast.message}<button type="button" className="toast-close" aria-label="Dismiss message" onClick={() => setToast(null)}><X size={14} /></button></div>}</div>
    </div>
  )
}
