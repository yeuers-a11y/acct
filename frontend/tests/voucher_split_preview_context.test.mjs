/**
 * 拆分预览请求只允许最新一趟写入当前凭证；组件离页后晚到回包也不得
 * 再回填旧页或错误。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/components/VoucherSplitDialog.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PAGE)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const signatureEnd = PAGE.indexOf(') {', match.index)
  const open = signatureEnd + 2
  let depth = 0
  let quote = null
  for (let index = open; index < PAGE.length; index++) {
    const char = PAGE[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') {
      quote = char
      continue
    }
    if (char === '{') depth++
    if (char === '}' && --depth === 0) return PAGE.slice(match.index, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

const props = { bookId: 7, voucherId: 1 }
const requests = []
const preview = { value: null }
const error = { value: '' }
const atLine = { value: 0 }
const load = new Function('deps', `
  let alive = true
  let loadSeq = 0
  const { props, api, preview, error, atLine } = deps
  ${grabFn('load')}
  return load
`)({
  props,
  preview,
  error,
  atLine,
  api: {
    splitPreview(...args) {
      const request = deferred()
      requests.push({ args, ...request })
      return request.promise
    },
  },
})

const older = load()
props.voucherId = 2
const newer = load()
requests[1].resolve({
  candidates: [{ at_line: 2, valid: true }],
  marker: 'new',
})
await newer
requests[0].resolve({
  candidates: [{ at_line: 5, valid: true }],
  marker: 'old',
})
await older

assert.equal(preview.value.marker, 'new')
assert.equal(atLine.value, 2)
assert.deepEqual(requests.map((item) => item.args), [[7, 1], [7, 2]])
assert.match(PAGE, /watch\(\(\) => props\.voucherId,[\s\S]{0,80}loadSeq\+\+/)

console.log('== 离页后的拆分预览 ==')

function lateHarness() {
  const props2 = { bookId: 7, voucherId: 1 }
  const preview2 = { value: null }
  const error2 = { value: '' }
  const atLine2 = { value: 0 }
  let settle
  const pending = new Promise((resolve, reject) => {
    settle = { resolve, reject }
  })
  const load2 = new Function('deps', `
    let alive = true
    let loadSeq = 0
    const { props, api, preview, error, atLine } = deps
    ${grabFn('load')}
    return {
      load,
      unmount() { alive = false },
    }
  `)({
    props: props2,
    preview: preview2,
    error: error2,
    atLine: atLine2,
    api: { splitPreview: () => pending },
  })
  return { load: load2.load, unmount: load2.unmount, preview: preview2, error: error2, atLine: atLine2, settle }
}

{
  const page = lateHarness()
  const running = page.load()
  page.unmount()
  page.settle.resolve({
    candidates: [{ at_line: 2, valid: true }],
    marker: 'late-success',
  })
  await running
  assert.equal(page.preview.value, null)
  assert.equal(page.atLine.value, 0)
  assert.equal(page.error.value, '')
}

{
  const page = lateHarness()
  const running = page.load()
  page.unmount()
  page.settle.reject({ response: { data: { detail: '晚到失败' } } })
  await running
  assert.equal(page.preview.value, null)
  assert.equal(page.error.value, '')
}

assert.match(PAGE, /import \{[^}]*onBeforeUnmount[^}]*\} from 'vue'/)
assert.match(PAGE, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)

console.log('OK  voucher_split_preview_context: 1 passed, 0 failed')
