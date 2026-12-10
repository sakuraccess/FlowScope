import { useEffect, useState } from 'react'
import { ArrowRight, Minus, Pulse, Timer } from '@phosphor-icons/react'

import { ScaleSelector } from '@/components/ScaleSelector'
import { CHALLENGE_ANCHORS, DIMENSIONS, SKILL_ANCHORS, probeLeadIn } from '@/data/study'
import type { DimensionId } from '@/types'

type Props = {
  dimension?: DimensionId
  // What occasioned the probe; C4's lead-in depends on it.
  trigger?: string
  minimized?: boolean
  onMinimize?: () => void
  onSubmit: (challenge: number, skill: number, comment: string) => Promise<void>
}

export function ProbeDialog({ dimension, trigger, minimized = false, onMinimize, onSubmit }: Props) {
  const [challenge, setChallenge] = useState<number>()
  const [skill, setSkill] = useState<number>()
  const [comment, setComment] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    setChallenge(undefined)
    setSkill(undefined)
    setComment('')
  }, [dimension])

  // Minimized keeps the probe pending (still "capture this moment") but tucks it
  // out of the way; rendering null preserves the partly-entered ratings.
  if (!dimension || minimized) return null
  const definition = DIMENSIONS.find((item) => item.id === dimension)!
  const submit = async () => {
    if (!challenge || !skill) return
    setBusy(true)
    try {
      await onSubmit(challenge, skill, comment)
    } finally {
      setBusy(false)
    }
  }

  // Not modal and never focused on arrival: the participant may be typing in the
  // terminal, and keystrokes landing here would become ratings. Escape tucks it away.
  return (
    <div
      className="probe-drawer"
      role="dialog"
      aria-labelledby="probe-title"
      onKeyDown={(event) => {
        if (event.key === 'Escape' && onMinimize) {
          event.preventDefault()
          onMinimize()
        }
      }}
    >
      <header>
        <div className="probe-icon"><Pulse size={17} /></div>
        <div>
          <span className="eyebrow">Quick rating</span>
          <h3 id="probe-title">Two quick ratings</h3>
        </div>
        <span className="pulse-live" title="Two quick ratings — about 15 seconds"><Timer size={13} /> ~15 sec</span>
        {onMinimize && (
          <button type="button" className="probe-minimize" onClick={onMinimize} aria-label="Minimize the rating; your entries are kept" title="Minimize — answer in a moment; your entries are kept">
            <Minus size={15} />
          </button>
        )}
      </header>
      {/* The lead-in fixes what the item is about; the item itself stays word for
          word the post-task one, so the two measurement moments compare. */}
      <p className="probe-lead-in" id="probe-lead-in">{probeLeadIn(definition.id, trigger)}</p>
      <div className="probe-question">
        <p id="probe-challenge">{definition.challengeItem}</p>
        <ScaleSelector
          value={challenge}
          onChange={setChallenge}
          {...CHALLENGE_ANCHORS}
          labelledBy="probe-lead-in probe-challenge"
          compact
        />
      </div>
      <div className="probe-question">
        <p id="probe-skill">{definition.skillItem}</p>
        <ScaleSelector
          value={skill}
          onChange={setSkill}
          {...SKILL_ANCHORS}
          labelledBy="probe-lead-in probe-skill"
          compact
        />
      </div>
      <label className="probe-comment">
        <span>Optional note</span>
        <input value={comment} onChange={(event) => setComment(event.target.value)} placeholder="One short sentence" />
      </label>
      <button className="primary-button" type="button" disabled={!challenge || !skill || busy} onClick={submit}>
        Record and continue <ArrowRight size={16} />
      </button>
    </div>
  )
}
