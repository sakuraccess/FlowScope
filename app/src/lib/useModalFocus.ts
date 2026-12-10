import { type RefObject, useEffect, useRef } from 'react'

const FOCUSABLE = 'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

/**
 * Keyboard behaviour of a modal dialog (WCAG 2.4.3): focus moves into it
 * (`[data-autofocus]` first), Tab and Shift+Tab stay inside, Escape runs
 * `onEscape`, and focus returns to where it was when the dialog closes.
 * Every dialog keeps a cancel or minimise exit, so withdrawal stays reachable.
 */
export function useModalFocus(ref: RefObject<HTMLElement | null>, active: boolean, onEscape?: () => void) {
  // The latest handler without re-running the effect, which would steal focus back.
  const escape = useRef(onEscape)
  useEffect(() => {
    escape.current = onEscape
  })

  useEffect(() => {
    const dialog = ref.current
    if (!active || !dialog) return
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const target = dialog.querySelector<HTMLElement>('[data-autofocus]') ?? dialog.querySelector<HTMLElement>(FOCUSABLE)
    ;(target ?? dialog).focus()

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && escape.current) {
        event.preventDefault()
        escape.current()
        return
      }
      if (event.key !== 'Tab') return
      const items = [...dialog.querySelectorAll<HTMLElement>(FOCUSABLE)]
        .filter((item) => item.offsetParent !== null && item.tabIndex >= 0)
      if (!items.length) return
      const first = items[0]
      const last = items[items.length - 1]
      // Focus may sit on something outside the tab order, such as the heading
      // focused on open; Tab from there must still stay inside.
      const outside = !items.includes(document.activeElement as HTMLElement)
      if (event.shiftKey && (outside || document.activeElement === first)) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && (outside || document.activeElement === last)) {
        event.preventDefault()
        first.focus()
      }
    }
    dialog.addEventListener('keydown', onKeyDown)
    return () => {
      dialog.removeEventListener('keydown', onKeyDown)
      if (previous?.isConnected) previous.focus()
    }
  }, [ref, active])
}
