import type {
  BaselineInfo,
  CheckpointInfo,
  FlowEvent,
  GateState,
  PendingDecision,
  SessionState,
  TaskSheet,
} from '@/types'

type RequestOptions = RequestInit & { timeoutMs?: number }

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), options.timeoutMs ?? 15_000)
  try {
    const response = await fetch(path, {
      ...options,
      signal: controller.signal,
      headers: {
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...options.headers,
      },
    })
    if (!response.ok) {
      const payload = await response.json().catch(() => ({ error: response.statusText }))
      throw new Error(payload.error || `Request failed (${response.status})`)
    }
    return (await response.json()) as T
  } finally {
    window.clearTimeout(timer)
  }
}

export const api = {
  health: () => request<{ ok: boolean; session: SessionState }>('/api/health', { timeoutMs: 2_500 }),
  session: () => request<SessionState>('/api/session'),
  task: () => request<TaskSheet>('/api/task', { timeoutMs: 20_000 }),
  terminalInput: (data: string) =>
    request<{ ok: boolean }>('/api/terminal/input', { method: 'POST', body: JSON.stringify({ data }) }),
  terminalResize: (cols: number, rows: number) =>
    request<{ ok: boolean }>('/api/terminal/resize', {
      method: 'POST',
      body: JSON.stringify({ cols, rows }),
    }),
  events: () => request<{ events: FlowEvent[]; capturedAt: number }>('/api/events', { timeoutMs: 20_000 }),
  gate: () => request<GateState>('/api/gate', { timeoutMs: 5_000 }),
  diff: () => request<{ diff: string; capturedAt: number }>('/api/diff', { timeoutMs: 30_000 }),
  measurement: (event: string, fields: Record<string, unknown> = {}) =>
    request<FlowEvent>('/api/measurement', {
      method: 'POST',
      body: JSON.stringify({ event, ...fields }),
    }),
  control: (action: string, fields: Record<string, unknown> = {}) =>
    request<{ ok: boolean; event: FlowEvent; gate: GateState }>('/api/control', {
      method: 'POST',
      body: JSON.stringify({ action, ...fields }),
    }),
  // Re-run a recorded check exactly as Claude ran it, without Claude.
  rerunCheck: (sourceAt: number) =>
    request<FlowEvent>('/api/checks/rerun', {
      method: 'POST',
      body: JSON.stringify({ sourceAt }),
      timeoutMs: 80_000,
    }),
  rollback: (checkpoint: string, clean = false) =>
    request<{ checkpoint: string; clean: boolean; exitCode: number; output: string }>('/api/rollback', {
      method: 'POST',
      body: JSON.stringify({ checkpoint, clean }),
      timeoutMs: 45_000,
    }),
  decisionPending: () =>
    request<{ pending: PendingDecision | null }>('/api/decision/pending', { timeoutMs: 5_000 }),
  decide: (id: string, decision: 'approve' | 'cancel') =>
    request<{ ok: boolean; id: string; decision: string }>('/api/decision', {
      method: 'POST',
      body: JSON.stringify({ id, decision }),
    }),
  files: () => request<{ files: string[] }>('/api/files', { timeoutMs: 25_000 }),
  fileContent: (path: string) =>
    request<{ path: string; content: string; truncated: boolean }>(
      `/api/file?path=${encodeURIComponent(path)}`,
      { timeoutMs: 20_000 },
    ),
  checkpoints: () =>
    request<{ checkpoints: CheckpointInfo[]; baseline: BaselineInfo | null }>(
      '/api/checkpoints',
      { timeoutMs: 20_000 },
    ),
  checkpointDiff: (checkpoint: string) =>
    request<{ checkpoint: string; diff: string }>(
      `/api/checkpoints/diff?checkpoint=${encodeURIComponent(checkpoint)}`,
      { timeoutMs: 30_000 },
    ),
}
