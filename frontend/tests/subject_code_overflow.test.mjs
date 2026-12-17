import test from 'node:test'
import assert from 'node:assert/strict'
import { nextCode } from '../src/utils/subjectCode.js'

test('子科目末段排满后不能回绕到 00 或重复编码', () => {
  const children = Array.from({ length: 100 }, (_, index) => ({
    code: `1101${String(index).padStart(2, '0')}`,
  }))
  const parent = { code: '1101', level: 2, children }
  assert.equal(nextCode('4-2-2-2', parent, children), '')
})

test('一级科目末段排满后不能给出越位编码', () => {
  assert.equal(nextCode('4-2-2-2', null, [{ code: '9999', level: 1 }]), '')
})

test('未排满时仍按原规则接下一个号', () => {
  const parent = {
    code: '1101',
    level: 2,
    children: [{ code: '110198' }, { code: '110199' }],
  }
  assert.equal(nextCode('4-2-2-2', parent, parent.children), '')
  parent.children = [{ code: '110197' }, { code: '110198' }]
  assert.equal(nextCode('4-2-2-2', parent, parent.children), '110199')
})
