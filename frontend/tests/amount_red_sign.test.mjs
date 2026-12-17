import test from 'node:test'
import assert from 'node:assert/strict'
import { isNegativeAmount } from '../src/utils/amountGrid.js'

test('数学减号与全角减号同样按红字判定', () => {
  assert.equal(isNegativeAmount('−100'), true)
  assert.equal(isNegativeAmount('－0.01'), true)
  assert.equal(isNegativeAmount('-100'), true)
})

test('零、负号草稿与无法识别的金额不算红字', () => {
  assert.equal(isNegativeAmount('0'), false)
  assert.equal(isNegativeAmount('-0.00'), false)
  assert.equal(isNegativeAmount('-'), false)
  assert.equal(isNegativeAmount('abc'), false)
})
