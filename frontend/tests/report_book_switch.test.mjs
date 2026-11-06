/**
 * 报表详情页切账套后必须回到报表列表。
 *
 * 模板 id 是账套作用域内的：切到另一本账后，URL 里的旧 id 通常不存在。
 * 继续留在 /reports/:id 就会向后端请求旧模板，页面只能显示一句
 * 「报表模板不存在」（用户 2026-11-06 在生产页提的）。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const MAIN_LAYOUT = fs.readFileSync(
  new URL('../src/layouts/MainLayout.vue', import.meta.url), 'utf8')

function matchBracket(src, start, open, close) {
  let depth = 0, quote = null
  for (let i = start; i < src.length; i++) {
    const c = src[i]
    if (quote) {
      if (c === '\\') i++
      else if (c === quote) quote = null
      continue
    }
    if (c === '/' && src[i + 1] === '/') {
      const nl = src.indexOf('\n', i)
      i = nl === -1 ? src.length : nl
      continue
    }
    if (c === "'" || c === '"' || c === '`') { quote = c; continue }
    if (c === open) depth++
    else if (c === close && --depth === 0) return i
  }
  return -1
}

function grabFn(name, src) {
  const m = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(src)
  assert.ok(m, `源码里找不到 function ${name}(`)
  const bodyStart = src.indexOf('{', src.indexOf('(', m.index))
  const bodyEnd = matchBracket(src, bodyStart, '{', '}')
  assert.ok(bodyEnd !== -1, `${name} 的函数体没配平`)
  return src.slice(m.index, bodyEnd + 1)
}

const makeOnBookChange = new Function('route', 'router', 'store', 'tabs', `
  ${grabFn('onBookChange', MAIN_LAYOUT)}
  return onBookChange
`)

async function switchBook(routeName, id, opened = []) {
  const calls = []
  const route = { name: routeName }
  const router = { replace: async (target) => calls.push(['replace', target]) }
  const store = { setBook: async (bookId) => calls.push(['setBook', bookId]) }
  const tabs = {
    opened,
    open: (target) => calls.push(['tab-open', target]),
  }
  await makeOnBookChange(route, router, store, tabs)(id)
  return calls
}

assert.deepEqual(await switchBook('report-view', 9, [{ key: 'reports', path: '/reports/14' }]), [
  ['tab-open', { name: 'reports', path: '/reports' }],
  ['replace', { name: 'reports' }],
  ['setBook', 9],
])
assert.deepEqual(await switchBook('general-ledger', 9, [{ key: 'reports', path: '/reports/14' }]), [
  ['tab-open', { name: 'reports', path: '/reports' }],
  ['setBook', 9],
])
assert.deepEqual(await switchBook('general-ledger', 9), [
  ['setBook', 9],
])

console.log('  OK   切账套时报表详情和报表标签都收回列表；没有报表标签时不额外创建')
