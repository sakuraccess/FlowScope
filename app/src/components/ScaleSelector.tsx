import type { KeyboardEvent } from 'react'

import { SCALE_MAX, SCALE_MIN, scaleOptionLabel, stepScore } from '@/lib/scale'

type Props = {
  value?: number
  onChange: (value: number) => void
  low?: string
  high?: string
  compact?: boolean
  disabled?: boolean
  // Id of the question text, so the group is announced with its question.
  labelledBy?: string
}

// A radio group (WCAG 1.3.1, 4.1.2): one Tab stop, arrow keys move and select,
// and the end points are named with their anchors.
export function ScaleSelector({ value, onChange, low = 'Low', high = 'High', compact = false, disabled, labelledBy }: Props) {
  const scores = Array.from({ length: SCALE_MAX - SCALE_MIN + 1 }, (_, index) => SCALE_MIN + index)
  const tabStop = value ?? SCALE_MIN

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (disabled) return
    const next = stepScore(value, event.key)
    if (next === undefined) return
    event.preventDefault()
    onChange(next)
    event.currentTarget.querySelector<HTMLButtonElement>(`[data-score="${next}"]`)?.focus()
  }

  return (
    <div className={`scale-wrap ${compact ? 'compact' : ''}`}>
      <div
        className="scale-buttons"
        role="radiogroup"
        aria-labelledby={labelledBy}
        aria-label={labelledBy ? undefined : `${low} to ${high}`}
        onKeyDown={onKeyDown}
      >
        {scores.map((score) => (
          <button
            key={score}
            type="button"
            role="radio"
            data-score={score}
            aria-checked={value === score}
            aria-label={scaleOptionLabel(score, low, high)}
            tabIndex={score === tabStop ? 0 : -1}
            className={value === score ? 'selected' : ''}
            onClick={() => onChange(score)}
            disabled={disabled}
          >
            {score}
          </button>
        ))}
      </div>
      {/* The anchors are already in the end points' names. */}
      <div className="scale-anchors" aria-hidden="true">
        <span>{low}</span>
        <span>{high}</span>
      </div>
    </div>
  )
}
