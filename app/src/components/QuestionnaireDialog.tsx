import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, Check, ClipboardText, Minus, SignOut } from '@phosphor-icons/react'

import { CONFIDENCE_BASIS, QUESTIONNAIRE_ITEMS } from '@/data/study'
import { ScaleSelector } from '@/components/ScaleSelector'
import { useModalFocus } from '@/lib/useModalFocus'

type Props = {
  open: boolean
  phase: 'A' | 'B'
  minimized?: boolean
  onMinimize?: () => void
  // Undo a mistaken Complete Part. Absent once the part can no longer be
  // reopened (i.e. after this questionnaire has been submitted).
  onReopen?: () => void
  // Withdrawal stays reachable while this modal covers the top bar (consent:
  // the participant may stop at any time).
  onWithdraw?: () => void
  onClose: () => void
  onSubmit: (payload: Record<string, unknown>) => Promise<void>
}

export function QuestionnaireDialog({ open, phase, minimized = false, onMinimize, onReopen, onWithdraw, onClose, onSubmit }: Props) {
  const [page, setPage] = useState(0)
  const [scores, setScores] = useState<Record<string, number>>({})
  const [confidence, setConfidence] = useState<number>()
  const [basis, setBasis] = useState<string[]>([])
  const [comment, setComment] = useState('')
  const [startedAt, setStartedAt] = useState(Date.now())
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const bodyRef = useRef<HTMLDivElement>(null)
  const dialogRef = useRef<HTMLElement>(null)
  const titleRef = useRef<HTMLHeadingElement>(null)
  useModalFocus(dialogRef, open && !minimized, onMinimize)

  useEffect(() => {
    if (open) {
      setPage(0)
      setScores({})
      setConfidence(undefined)
      setBasis([])
      setComment('')
      setStartedAt(Date.now())
      setError('')
    }
  }, [open])

  // Each page starts reading from its first item, not the previous scroll depth,
  // and keyboard focus returns to the page heading.
  useEffect(() => {
    bodyRef.current?.scrollTo({ top: 0 })
    if (page > 0) titleRef.current?.focus()
  }, [page])

  // The Flow Short Scale comes first, as it is meant to be answered straight
  // after the activity and before the analytic challenge/skill items can prime
  // it (study/PROTOCOL.md). Answers are keyed by item id, so order is free.
  const groups = useMemo(
    () => [
      QUESTIONNAIRE_ITEMS.filter((item) => item.group === 'flow'),
      QUESTIONNAIRE_ITEMS.filter((item) => item.group === 'dimension'),
    ],
    [],
  )

  // Rendering null while minimized (rather than unmounting) preserves the
  // partly-filled answers, so the participant can browse Review and come back.
  if (!open || minimized) return null
  const activeItems = page < 2 ? groups[page] : []
  const pageComplete = page < 2
    ? activeItems.every((item) => scores[item.id] !== undefined)
    : confidence !== undefined && basis.length > 0
  const toggleBasis = (id: string) =>
    setBasis((current) => (current.includes(id) ? current.filter((item) => item !== id) : [...current, id]))

  const submit = async () => {
    setBusy(true)
    setError('')
    try {
      await onSubmit({
        phase,
        responses: scores,
        confidence,
        // In the listed order, whatever order they were ticked in.
        confidenceBasis: CONFIDENCE_BASIS.map((option) => option.id).filter((id) => basis.includes(id)),
        comment,
        durationMs: Date.now() - startedAt,
        itemCount: QUESTIONNAIRE_ITEMS.length + 1,
        itemOrder: ['flow', 'dimension', 'confidence', 'confidenceBasis'],
      })
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : 'Questionnaire could not be saved.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="modal-backdrop questionnaire-backdrop">
      <section className="modal-card questionnaire-dialog" role="dialog" aria-modal="true" aria-labelledby="questionnaire-title" ref={dialogRef}>
        <header className="modal-header questionnaire-header">
          <div className="questionnaire-icon"><ClipboardText size={22} /></div>
          <div>
            <span className="eyebrow">Part {phase}</span>
            <h2 id="questionnaire-title" ref={titleRef} tabIndex={-1} data-autofocus>About this task</h2>
            <p>Answer from your experience in this task part, on a scale from 1 to 7.</p>
          </div>
          <span className="questionnaire-progress">{page + 1} / 3</span>
          {onMinimize && (
            <button type="button" className="questionnaire-minimize" onClick={onMinimize} aria-label="Minimize the questionnaire; your answers are kept" title="Minimize — your answers are kept; a reminder stays on the page">
              <Minus size={16} />
            </button>
          )}
        </header>
        <div className="progress-track"><span style={{ width: `${((page + 1) / 3) * 100}%` }} /></div>

        <div className="questionnaire-body" ref={bodyRef}>
          {page < 2 ? (
            activeItems.map((item, index) => (
              <div className="questionnaire-item" key={item.id}>
                <div className="question-copy">
                  <span aria-hidden="true">{String(index + 1).padStart(2, '0')}</span>
                  <p id={`question-${item.id}`}>{item.label}</p>
                </div>
                <ScaleSelector
                  value={scores[item.id]}
                  onChange={(score) => setScores((current) => ({ ...current, [item.id]: score }))}
                  low={item.low}
                  high={item.high}
                  labelledBy={`question-${item.id}`}
                />
              </div>
            ))
          ) : (
            <div className="completion-fields">
              <div className="questionnaire-item confidence-item">
                <div className="question-copy">
                  <span aria-hidden="true">01</span>
                  <div>
                    <p id="question-confidence">How confident are you that your final solution for Part {phase} is correct?</p>
                    <small>This prediction is recorded before the hidden acceptance tests are run.</small>
                  </div>
                </div>
                <ScaleSelector
                  value={confidence}
                  onChange={setConfidence}
                  low="Not at all confident"
                  high="Completely confident"
                  labelledBy="question-confidence"
                />
              </div>
              <fieldset className="questionnaire-item confidence-basis">
                <legend className="question-copy">
                  <span aria-hidden="true">02</span>
                  <p>What did your confidence rest on? Choose all that apply.</p>
                </legend>
                <div className="basis-options">
                  {CONFIDENCE_BASIS.map((option) => (
                    <label key={option.id} className="basis-option">
                      <input type="checkbox" checked={basis.includes(option.id)} onChange={() => toggleBasis(option.id)} />
                      <span>{option.label}</span>
                    </label>
                  ))}
                </div>
              </fieldset>
              <label className="open-response">
                <span>Optional reflection</span>
                <textarea
                  value={comment}
                  onChange={(event) => setComment(event.target.value)}
                  placeholder="What most influenced your confidence or uncertainty?"
                  rows={4}
                />
              </label>
              <div className="measurement-note">
                <Check size={18} />
                <p>Your answers are stored outside the conversation with Claude.</p>
              </div>
            </div>
          )}
        </div>

        {error && <div className="form-error questionnaire-error">{error}</div>}
        {(onReopen || onWithdraw) && (
          <div className="questionnaire-exits">
            {onReopen && (
              <button type="button" className="questionnaire-reopen" onClick={onReopen}>
                Opened this by mistake? Reopen the task and keep working.
              </button>
            )}
            {onWithdraw && (
              <button type="button" className="questionnaire-withdraw" onClick={onWithdraw}>
                <SignOut size={14} /> Stop and withdraw
              </button>
            )}
          </div>
        )}
        <footer className="modal-actions questionnaire-actions">
          <button
            type="button"
            className="secondary-button"
            onClick={page === 0 ? (onMinimize ?? onClose) : () => setPage((current) => current - 1)}
          >
            {page === 0 ? <><Minus size={16} /> Minimize</> : <><ArrowLeft size={16} /> Back</>}
          </button>
          {page < 2 ? (
            <button type="button" className="primary-button" disabled={!pageComplete} onClick={() => setPage((current) => current + 1)}>
              Continue <ArrowRight size={16} />
            </button>
          ) : (
            <button type="button" className="primary-button" disabled={!pageComplete || busy} onClick={submit}>
              {busy ? 'Saving…' : 'Submit questionnaire'} <Check size={16} />
            </button>
          )}
        </footer>
      </section>
    </div>
  )
}
