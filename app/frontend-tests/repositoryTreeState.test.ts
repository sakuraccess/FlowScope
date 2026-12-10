import { deepStrictEqual, strictEqual } from 'node:assert'
import { test } from 'node:test'

import { mergeSuggestedExpanded } from '../src/lib/repositoryTreeState.js'

test('a poll with unchanged suggestions preserves manually expanded folders', () => {
  const current = new Set(['tests'])
  const result = mergeSuggestedExpanded(current, new Set())

  strictEqual(result, current)
  deepStrictEqual([...result], ['tests'])
})

test('changed-file ancestors are added without collapsing existing folders', () => {
  const current = new Set(['docs'])
  const result = mergeSuggestedExpanded(current, new Set(['src', 'src/datasets']))

  deepStrictEqual([...result].sort(), ['docs', 'src', 'src/datasets'])
  deepStrictEqual([...current], ['docs'])
})

test('an already applied suggestion does not trigger another state update', () => {
  const current = new Set(['src'])
  const result = mergeSuggestedExpanded(current, new Set(['src']))

  strictEqual(result, current)
})
