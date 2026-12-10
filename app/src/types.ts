export type ViewId = 'workspace' | 'task' | 'review'

export type SessionState = {
  configured: boolean
  running: boolean
  exitCode?: number | null
  cursor?: number
  sessionId?: string
  pid?: string
  phase?: 'A' | 'B'
  instance?: string
  startedAt?: number
  partComplete?: boolean
  withdrawn?: boolean
  // 'setup' while the researcher configures Claude Code (nothing recorded or
  // timed), 'participant' once the session has been handed over.
  stage?: 'setup' | 'participant'
}

export type TaskSheet = {
  title: string
  text: string
}

export type FlowEvent = {
  t: number
  event: string
  pid?: string
  phase?: string
  source?: string
  dim?: 'C1' | 'C2' | 'C3' | 'C4'
  c_score?: number
  s_score?: number
  [key: string]: unknown
}

export type DimensionId = 'C1' | 'C2' | 'C3' | 'C4'

export type DimensionDefinition = {
  id: DimensionId
  skill: `S${1 | 2 | 3 | 4}`
  title: string
  challengeItem: string
  skillItem: string
  // Shown above the two items of an in-situ probe: which moment they are about.
  probeLeadIn: string
  accent: string
}

export type ScaleItem = {
  id: string
  group: 'dimension' | 'flow'
  dimension?: DimensionId
  label: string
  low: string
  high: string
}

export type DiffStats = {
  files: number
  additions: number
  deletions: number
}

export type PendingDecision = {
  id: string
  cmd: string
  t: number
  // 'command': a risky Bash command; 'mode': the switch to accepting edits automatically.
  kind?: 'command' | 'mode'
  expiresAt?: number  // when the hook denies the call on its own
}

export type GateKind = 'c1' | 'c2' | 'c3' | 'c4'

export type GateItem = {
  kind: GateKind
  id: string
  t: number
  label: string
  promptN?: number
  planId?: number
  version?: number
  lines?: number
  stageResult?: boolean
  stepKind?: string
  modelPresent?: boolean
  // revision_detail: Revise was clicked and the change is typed in the terminal;
  // revision_unanswered: Claude replied without a new plan (recovery choices).
  state?: 'decision' | 'revision_detail' | 'awaiting_plan' | 'revision_unanswered'
}

export type GateState = {
  locked: boolean
  // False while the participant types a plan revision into the terminal.
  inputLocked?: boolean
  active: GateItem | null
  pending: GateItem[]
  capturedAt: number
}

export type CheckpointInfo = {
  tag: string
  n: number
  at: number
}

// The repository as handed over, before any of Claude's changes. Kept separate
// from the numbered checkpoints because it is not one of them.
export type BaselineInfo = {
  tag: string
  at: number
}

export type PlanViewMode = 'plain' | 'engineering'
export type ReviewTab = 'explanation' | 'checks' | 'diff' | 'file'
