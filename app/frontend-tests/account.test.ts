import { deepStrictEqual, strictEqual } from 'node:assert'
import { test } from 'node:test'

import { accountText, parseTaggedFields } from '../src/lib/account.js'

test('English fields keep their keys and rejoin continuation lines', () => {
  deepStrictEqual(
    parseTaggedFields('[WORKING-MODEL]\nRepository: demo app\nRisks and unknowns: one\n- two\n'),
    [{ key: 'Repository', value: 'demo app' }, { key: 'Risks and unknowns', value: 'one - two' }],
  )
})

test('fields written in Chinese or with a full-width colon are recognised', () => {
  deepStrictEqual(
    parseTaggedFields('[WORKING-MODEL]\n仓库：Falcon 框架\n当前状态：已实现\n1. 尚未运行测试\nRepository：deepset/Haystack'),
    [
      { key: '仓库', value: 'Falcon 框架' },
      { key: '当前状态', value: '已实现 1. 尚未运行测试' },
      { key: 'Repository', value: 'deepset/Haystack' },
    ],
  )
})

test('prose, list items and URLs do not become keys', () => {
  deepStrictEqual(parseTaggedFields('[CHANGE-SUMMARY]\n1. Ran: pytest\nSee https://example.org: done'), [])
  strictEqual(accountText('[CHANGE-SUMMARY]\nNo fields here.'), 'No fields here.')
})
