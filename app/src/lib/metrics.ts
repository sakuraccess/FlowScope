import type { DiffStats, FlowEvent } from '@/types'

import { parseTaggedFields } from './account'
import { oldestOpenProbe } from './checks'

export function countEvents(events: FlowEvent[], names: string | string[]): number {
  const accepted = new Set(Array.isArray(names) ? names : [names])
  return events.filter((event) => accepted.has(event.event)).length
}

export function latestEvent(events: FlowEvent[], names: string | string[]): FlowEvent | undefined {
  const accepted = new Set(Array.isArray(names) ? names : [names])
  return [...events].reverse().find((event) => accepted.has(event.event))
}

export function pendingProbe(events: FlowEvent[]): FlowEvent | undefined {
  // probe_asked comes from the instrument at a turn boundary; ui_probe_asked is
  // the bridge-delivered C3 probe, asked at a stage decision. Show the oldest
  // one still open, so a second probe never hides the first.
  return oldestOpenProbe(events)
}

// The instance id ends in the number of the upstream pull request that holds
// the official fix, so the participant surface shows the repository only.
export function repositoryLabel(instance?: string) {
  const [owner = '', repo = ''] = (instance || '').split('__')
  return repo ? `${owner}/${repo.replace(/-[0-9]+$/, '')}` : 'task repository'
}

export function formatDuration(milliseconds: number): string {
  if (!Number.isFinite(milliseconds) || milliseconds < 0) return '—'
  const seconds = Math.floor(milliseconds / 1000)
  if (seconds < 60) return `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  const remainder = seconds % 60
  return `${minutes}:${remainder.toString().padStart(2, '0')}`
}

export { accountText, parseTaggedFields } from './account'

// The plan's plain/engineering text is looser than the working model: a `[TAG]`
// header, `Label:`/`Label: value` section lines, and numbered/bulleted lists.
// parsePlanBlocks turns it into blocks the card renders in the UI font instead
// of a raw pre, so it stops reading like terminal output.
export type PlanBlock =
  | { type: 'field'; label: string; value: string }
  | { type: 'header'; text: string }
  | { type: 'list'; ordered: boolean; items: string[] }
  | { type: 'text'; text: string }

export function parsePlanBlocks(text: string): PlanBlock[] {
  if (!text) return []
  const blocks: PlanBlock[] = []
  let list: { type: 'list'; ordered: boolean; items: string[] } | null = null
  const flush = () => {
    if (list) {
      blocks.push(list)
      list = null
    }
  }
  for (const raw of text.replace(/\r/g, '').split('\n')) {
    const line = raw.trim()
    if (!line) {
      flush()
      continue
    }
    if (/^\[[A-Z0-9-]+\]$/.test(line)) continue // the [PLAIN-LANGUAGE] / [ENGINEERING-DETAILS] header
    const ordered = line.match(/^(\d+)[.)]\s+(.*)$/)
    const bullet = line.match(/^[-*•]\s+(.*)$/)
    if (ordered || bullet) {
      const isOrdered = Boolean(ordered)
      if (!list || list.ordered !== isOrdered) {
        flush()
        list = { type: 'list', ordered: isOrdered, items: [] }
      }
      list.items.push((ordered ? ordered[2] : bullet![1]).trim())
      continue
    }
    flush()
    // A short `Label:` (nothing after) heads a following list; `Label: value`
    // is an inline field. Keep the label to <= 4 words so ordinary prose with a
    // mid-sentence colon is not mistaken for a field.
    const header = line.match(/^([A-Z][A-Za-z]+(?: [A-Za-z]+){0,3}):$/)
    if (header) {
      blocks.push({ type: 'header', text: header[1] })
      continue
    }
    const field = line.match(/^([A-Z][A-Za-z]+(?: [A-Za-z]+){0,3}):\s+(.+)$/)
    if (field) {
      blocks.push({ type: 'field', label: field[1], value: field[2] })
      continue
    }
    blocks.push({ type: 'text', text: line })
  }
  flush()
  return blocks
}

// The design's session/reading timers always render zero-padded mm:ss.
export function formatTimer(milliseconds: number): string {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000))
  const minutes = Math.floor(seconds / 60)
  return `${minutes.toString().padStart(2, '0')}:${(seconds % 60).toString().padStart(2, '0')}`
}

export function formatClock(timestamp: number): string {
  return new Intl.DateTimeFormat(undefined, {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  }).format(new Date(timestamp))
}

export function parseDiffStats(diff: string): DiffStats {
  const files = new Set<string>()
  let additions = 0
  let deletions = 0
  for (const line of diff.split('\n')) {
    if (line.startsWith('diff --git ')) files.add(line)
    else if (line.startsWith('+') && !line.startsWith('+++')) additions += 1
    else if (line.startsWith('-') && !line.startsWith('---')) deletions += 1
  }
  return { files: files.size, additions, deletions }
}

export function changedFilePaths(diff: string): Set<string> {
  const paths = new Set<string>()
  for (const line of diff.split('\n')) {
    if (!line.startsWith('diff --git ')) continue
    const match = line.match(/ b\/(.+)$/)
    if (match?.[1]) paths.add(match[1])
  }
  return paths
}

export type DiffSection = {
  path: string
  lines: { type: 'meta' | 'add' | 'del' | 'context'; value: string; oldNo?: number; newNo?: number }[]
}

export function parseDiff(diff: string): DiffSection[] {
  const sections: DiffSection[] = []
  let current: DiffSection | undefined
  let oldNo = 0
  let newNo = 0
  for (const value of diff.split('\n')) {
    if (value.startsWith('diff --git ')) {
      const match = value.match(/ b\/(.+)$/)
      current = { path: match?.[1] || 'Changed file', lines: [{ type: 'meta', value }] }
      sections.push(current)
      continue
    }
    if (!current) continue
    const hunk = value.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/)
    if (hunk) {
      oldNo = Number(hunk[1])
      newNo = Number(hunk[2])
      current.lines.push({ type: 'meta', value })
    } else if (value.startsWith('+++') || value.startsWith('---') || value.startsWith('index ')) {
      current.lines.push({ type: 'meta', value })
    } else if (value.startsWith('+')) {
      current.lines.push({ type: 'add', value, newNo: newNo++ })
    } else if (value.startsWith('-')) {
      current.lines.push({ type: 'del', value, oldNo: oldNo++ })
    } else {
      current.lines.push({ type: 'context', value, oldNo: oldNo++, newNo: newNo++ })
    }
  }
  return sections
}

export function checkpointNumbers(events: FlowEvent[]): number[] {
  return Array.from(
    new Set(
      events
        .filter((event) => event.event === 'checkpoint' && Number.isFinite(Number(event.n)))
        .map((event) => Number(event.n)),
    ),
  ).sort((a, b) => b - a)
}

// Map each checkpoint number to the one-line change summary from the turn that
// created it, reusing the C3 change-summary Claude already emits. The matching
// summary is the last c3_summary at or before the checkpoint's timestamp (same
// turn). Lets the baseline picker and rollback show what a checkpoint contains
// instead of a bare tag — no extra model call.
export function checkpointChangeSummaries(events: FlowEvent[]): Record<number, string> {
  const summaries = events.filter((event) => event.event === 'c3_summary' && event.summary_text)
  const result: Record<number, string> = {}
  for (const event of events) {
    if (event.event !== 'checkpoint' || !Number.isFinite(Number(event.n))) continue
    const match = [...summaries].reverse().find((summary) => summary.t <= event.t)
    if (!match) continue
    const fields = parseTaggedFields(String(match.summary_text))
    const changed = fields.find((field) => /^what changed/i.test(field.key))
    const line = (changed?.value || fields[0]?.value || '').trim()
    if (line) result[Number(event.n)] = line
  }
  return result
}
