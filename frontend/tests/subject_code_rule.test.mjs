import test from 'node:test'
import assert from 'node:assert/strict'

import { parseRule } from '../src/utils/subjectCode.js'

const DEFAULT_RULE = [4, 2, 2, 2]

test('科目编码规则遇到带尾缀或小数的分段时整串退回默认', () => {
  assert.deepEqual(parseRule('4x-2-2'), DEFAULT_RULE)
  assert.deepEqual(parseRule('4.5-2-2'), DEFAULT_RULE)
})

test('科目编码规则保留合法规则与既有空白清理', () => {
  assert.deepEqual(parseRule('4-2-2-2'), [4, 2, 2, 2])
  assert.deepEqual(parseRule('4-3-2'), [4, 3, 2])
  assert.deepEqual(parseRule(' 4 - 3 - 2 '), [4, 3, 2])
})
