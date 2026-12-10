import { strictEqual } from 'node:assert'
import { test } from 'node:test'

import { scaleOptionLabel, stepScore } from '../src/lib/scale.js'

test('the end points of a rating are named with their anchors', () => {
  strictEqual(scaleOptionLabel(1, 'Not at all demanding', 'Extremely demanding'), '1, Not at all demanding')
  strictEqual(scaleOptionLabel(4, 'Not at all demanding', 'Extremely demanding'), '4')
  strictEqual(scaleOptionLabel(7, 'Not at all demanding', 'Extremely demanding'), '7, Extremely demanding')
})

test('arrow keys move one step and stop at the ends; other keys do nothing', () => {
  strictEqual(stepScore(4, 'ArrowRight'), 5)
  strictEqual(stepScore(4, 'ArrowDown'), 5)
  strictEqual(stepScore(4, 'ArrowLeft'), 3)
  strictEqual(stepScore(7, 'ArrowRight'), 7)
  strictEqual(stepScore(1, 'ArrowLeft'), 1)
  strictEqual(stepScore(5, 'Home'), 1)
  strictEqual(stepScore(2, 'End'), 7)
  strictEqual(stepScore(3, 'Tab'), undefined)
  strictEqual(stepScore(3, '5'), undefined)
})

test('without a rating, the first arrow press selects the focused first option', () => {
  strictEqual(stepScore(undefined, 'ArrowRight'), 1)
  strictEqual(stepScore(undefined, 'ArrowLeft'), 1)
})
