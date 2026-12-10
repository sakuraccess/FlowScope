// Pure helpers for probes and check evidence. No app imports, so they are
// unit-tested directly in Node (frontend-tests/checks.test.ts).

type Timed = { t: number; event: string; dim?: unknown }

/**
 * The oldest delivered probe without its own answer.
 *
 * The hook and the bridge can each deliver a probe, so two may be open at
 * once. Each answer closes one probe of its dimension, oldest first — the
 * same pairing export.py validates — so none is left behind unanswered.
 */
export function oldestOpenProbe<T extends Timed>(events: T[]): T | undefined {
  const byTime = [...events].sort((left, right) => left.t - right.t)
  const answers = byTime.filter((event) => event.event === 'ui_probe_submit')
  for (const asked of byTime.filter((event) => event.event === 'probe_asked' || event.event === 'ui_probe_asked')) {
    const answer = answers.findIndex((event) => event.dim === asked.dim && event.t >= asked.t)
    if (answer < 0) return asked
    answers.splice(answer, 1)
  }
  return undefined
}

const COUNT = String.raw`\d+ (?:passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)`
const PYTEST_SUMMARY = new RegExp(String.raw`(?:${COUNT}(?:, ${COUNT})*|no tests ran) in \d+(?:\.\d+)?s`, 'g')

/** The last pytest summary in a command's output, e.g. "265 passed in 0.23s". */
export function testSummary(output: unknown): string | undefined {
  const matches = [...String(output ?? '').matchAll(PYTEST_SUMMARY)]
  return matches.length ? matches[matches.length - 1][0] : undefined
}
