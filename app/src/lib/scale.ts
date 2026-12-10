// The 1–7 rating scale: option names and keyboard movement. No app imports,
// so it is unit-tested in Node (frontend-tests/scale.test.ts).

export const SCALE_MIN = 1
export const SCALE_MAX = 7

/** The accessible name of one option: the end points carry their anchor text. */
export function scaleOptionLabel(score: number, low: string, high: string): string {
  if (score === SCALE_MIN) return `${score}, ${low}`
  if (score === SCALE_MAX) return `${score}, ${high}`
  return String(score)
}

/**
 * The score an arrow, Home or End key moves to (WAI-ARIA radio group: arrows
 * move and select), or undefined for any other key. Without a value, focus
 * rests on the first option, so moving starts from there.
 */
export function stepScore(current: number | undefined, key: string): number | undefined {
  const at = current ?? SCALE_MIN
  switch (key) {
    case 'ArrowRight':
    case 'ArrowDown':
      return current === undefined ? SCALE_MIN : Math.min(SCALE_MAX, at + 1)
    case 'ArrowLeft':
    case 'ArrowUp':
      return Math.max(SCALE_MIN, at - 1)
    case 'Home':
      return SCALE_MIN
    case 'End':
      return SCALE_MAX
    default:
      return undefined
  }
}
