/**
 * 拆分预览请求只允许最新一趟写入当前凭证。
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

console.log('OK  voucher_split_preview_context: 1 passed, 0 failed')
