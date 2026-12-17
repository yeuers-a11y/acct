import assert from 'node:assert/strict'
import fs from 'node:fs'

const MAIN = fs.readFileSync(
  new URL('../src/layouts/MainLayout.vue', import.meta.url), 'utf8')

function grabFn(name, source = MAIN) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(source)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const start = match.index
  const bodyStart = source.indexOf('{', source.indexOf('(', start))
  let depth = 0
  let quote = null
  for (let index = bodyStart; index < source.length; index++) {
    const char = source[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) return source.slice(start, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function refreshPage() {
  const boot = deferred()
  const calls = { bootstrap: [], invalidate: [], notify: 0 }
  const refreshing = { value: false }
  const refreshKey = { value: 0 }
  const store = {
    bookId: 1,
    periodId: 5,
    currentYear: 2026,
    bootstrap(options) {
      calls.bootstrap.push(options)
      return boot.promise
    },
  }
  const route = {
    name: 'vouchers',
    fullPath: '/vouchers?page=1',
    path: '/vouchers',
  }
  const queryCache = {
    invalidate(scope) {
      calls.invalidate.push(scope)
    },
  }
  const factory = new Function('deps', `
    const refreshing = deps.refreshing
    const refreshKey = deps.refreshKey
    const store = deps.store
    const route = deps.route
    const queryCache = deps.queryCache
    const notifyManualRefresh = deps.notifyManualRefresh
    ${grabFn('refreshView')}
    return { refreshView }
  `)
  const fns = factory({
    refreshing,
    refreshKey,
    store,
    route,
    queryCache,
    notifyManualRefresh: () => { calls.notify++ },
  })
  return {
    ...fns,
    store,
    route,
    refreshing,
    refreshKey,
    calls,
    resolveBoot: (value) => boot.resolve(value),
    rejectBoot: (error) => boot.reject(error),
  }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log(`  OK   ${name}`)
    pass++
  } catch (error) {
    console.log(`  FAIL ${name}\n       ${String(error.message).split('\n')[0]}`)
    fail++
  }
}

console.log('== 刷新当前页 ==')

await test('当前页未变：拉完上下文后重挂一次并通知本地副本作废', async () => {
  const page = refreshPage()
  const pending = page.refreshView()
  assert.deepEqual(page.calls.bootstrap, [{ force: true }])
  assert.deepEqual(page.calls.invalidate, [{ scope: 'book', bookId: 1 }])
  page.resolveBoot()
  await pending
  assert.equal(page.refreshKey.value, 1)
  assert.equal(page.calls.notify, 1)
  assert.equal(page.refreshing.value, false)
})

await test('刷新期间服务端更新了期间，但还在当前页：仍重挂当前页', async () => {
  const page = refreshPage()
  const pending = page.refreshView()
  page.store.periodId = 6
  page.store.currentYear = 2027
  page.resolveBoot()
  await pending
  assert.equal(page.refreshKey.value, 1)
  assert.equal(page.calls.notify, 1)
})

await test('刷新期间切到别的页面：旧刷新不重挂/不通知新页', async () => {
  const page = refreshPage()
  const pending = page.refreshView()
  page.route.name = 'voucher-edit'
  page.route.fullPath = '/vouchers/12'
  page.resolveBoot()
  await pending
  assert.equal(page.refreshKey.value, 0)
  assert.equal(page.calls.notify, 0)
  assert.equal(page.refreshing.value, false)
})

await test('刷新期间同一页条件变了：不按旧地址重挂新条件页', async () => {
  const page = refreshPage()
  const pending = page.refreshView()
  page.route.fullPath = '/vouchers?page=2'
  page.resolveBoot()
  await pending
  assert.equal(page.refreshKey.value, 0)
  assert.equal(page.calls.notify, 0)
})

await test('刷新期间切换账套：旧刷新不重挂新账套页面', async () => {
  const page = refreshPage()
  const pending = page.refreshView()
  page.store.bookId = 2
  page.resolveBoot()
  await pending
  assert.equal(page.refreshKey.value, 0)
  assert.equal(page.calls.notify, 0)
})

await test('当前页刷新失败：仍重挂让页面自己报错，并释放按钮', async () => {
  const page = refreshPage()
  const pending = page.refreshView()
  page.rejectBoot(new Error('500'))
  await pending
  assert.equal(page.refreshKey.value, 1)
  assert.equal(page.calls.notify, 1)
  assert.equal(page.refreshing.value, false)
})

await test('失败回来前已切走：不重挂新页，按钮状态仍释放', async () => {
  const page = refreshPage()
  const pending = page.refreshView()
  page.route.name = 'voucher-edit'
  page.route.fullPath = '/vouchers/12'
  page.rejectBoot(new Error('500'))
  await pending
  assert.equal(page.refreshKey.value, 0)
  assert.equal(page.calls.notify, 0)
  assert.equal(page.refreshing.value, false)
})

await test('刷新在途重复点击只发一趟', async () => {
  const page = refreshPage()
  const first = page.refreshView()
  const second = page.refreshView()
  assert.equal(page.calls.bootstrap.length, 1)
  page.resolveBoot()
  await Promise.all([first, second])
  assert.equal(page.refreshKey.value, 1)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
