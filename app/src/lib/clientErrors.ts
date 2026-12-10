// Every client-side failure is recorded in the UI event stream as
// `ui_client_error`, so a display problem a participant reports ("the screen
// went white") leaves evidence in the bundle instead of only a reload.
let reported = 0

export function reportClientError(kind: string, error: unknown, extra: Record<string, unknown> = {}) {
  // A failure that repeats every frame must not flood the event stream.
  if (++reported > 50) return
  const value = error instanceof Error ? error : new Error(String(error))
  fetch('/api/measurement', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      event: 'ui_client_error',
      kind,
      message: value.message.slice(0, 500),
      stack: (value.stack || '').slice(0, 4000),
      userAgent: navigator.userAgent,
      ...extra,
    }),
  }).catch(() => undefined)
}
