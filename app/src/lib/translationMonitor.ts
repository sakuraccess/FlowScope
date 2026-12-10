import { reportClientError } from '@/lib/clientErrors'

// The study uses the original English interface (index.html: translate=no).
// Record detectable translation, but do not patch DOM methods or swallow
// rendering failures: the error boundary offers an explicit reload.
export function installTranslationMonitor() {
  // Record that the page was translated: a measurement condition the
  // analysis must know about, not only a technical one.
  let recorded = false
  const html = document.documentElement
  let timer = 0
  const check = () => {
    const translated = /\btranslated-(ltr|rtl)\b/.test(html.className) || html.querySelector('font[style*="vertical-align"]')
    if (translated && !recorded) {
      recorded = true
      window.clearInterval(timer)
      fetch('/api/measurement', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ event: 'ui_page_translated', lang: html.lang || '' }),
      }).catch(() => reportClientError('translation_record', 'could not record ui_page_translated'))
    }
  }
  new MutationObserver(check).observe(html, { attributes: true, attributeFilter: ['class', 'lang'] })
  timer = window.setInterval(check, 5000)
}
