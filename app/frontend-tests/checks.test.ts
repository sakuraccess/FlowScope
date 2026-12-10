import { strictEqual } from 'node:assert'
import { test } from 'node:test'

import { oldestOpenProbe, testSummary } from '../src/lib/checks.js'

test('open probes are answered oldest first, one answer per probe', () => {
  const events = [
    { t: 100, event: 'probe_asked', dim: 'C2' },
    { t: 200, event: 'ui_probe_asked', dim: 'C3' },
  ]
  strictEqual(oldestOpenProbe(events)?.dim, 'C2')
  const answeredC2 = [...events, { t: 250, event: 'ui_probe_submit', dim: 'C2' }]
  strictEqual(oldestOpenProbe(answeredC2)?.dim, 'C3')
  strictEqual(oldestOpenProbe([...answeredC2, { t: 260, event: 'ui_probe_submit', dim: 'C3' }]), undefined)
})

test('a second probe of the same dimension needs its own answer', () => {
  const events = [
    { t: 100, event: 'probe_asked', dim: 'C2' },
    { t: 150, event: 'ui_probe_submit', dim: 'C2' },
    { t: 300, event: 'probe_asked', dim: 'C2' },
  ]
  strictEqual(oldestOpenProbe(events)?.t, 300)
})

test('the last pytest summary line is extracted from check output', () => {
  strictEqual(testSummary('....\n265 passed in 0.23s\n'), '265 passed in 0.23s')
  strictEqual(testSummary('== 1 failed, 2 passed, 1 warning in 4.51s =='), '1 failed, 2 passed, 1 warning in 4.51s')
  strictEqual(testSummary('collected 0 items\n\nno tests ran in 0.01s'), 'no tests ran in 0.01s')
  strictEqual(testSummary('3 passed in 1s\n...\n1 failed in 2.0s'), '1 failed in 2.0s')
  strictEqual(testSummary('grep: no match'), undefined)
  strictEqual(testSummary(undefined), undefined)
})
