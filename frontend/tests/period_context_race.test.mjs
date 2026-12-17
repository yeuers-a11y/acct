/**
 * 期末页的账套上下文守卫。
 *
 * 本年利润与未分配利润的科目下拉会独立拉账套科目表；同一年份在不同账套之间
 * 切换时，只比较年份会把旧账套的科目写进新账套。写入科目设置也要按发起时
 * 的账套/年度落地，不能把旧请求结果投到切换后的页面。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'

const PANEL = fs.readFileSync(
  new URL('../src/views/period/PeriodPanel.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PANEL)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const start = match.index
  let index = PANEL.indexOf('(', start)
  let depth = 0
  for (; index < PANEL.length; index++) {
    if (PANEL[index] === '(') depth++
    else if (PANEL[index] === ')' && --depth === 0) break
  }
  index = PANEL.indexOf('{', index)
  depth = 0
  for (; index < PANEL.length; index++) {
    if (PANEL[index] === '{') depth++
    else if (PANEL[index] === '}' && --depth === 0) break
  }
  return PANEL.slice(start, index + 1)
}

function deferred() {
  let resolve
  const promise = new Promise(done => { resolve = done })
  return { promise, resolve }
}

const STALE = Symbol('stale')
function makeLatest() {
  let seq = 0
  const loading = { value: false }
  const run = async (task) => {
    const mine = ++seq
    loading.value = true
    try {
      const value = await task()
      return mine === seq ? value : STALE
    } catch (error) {
      if (mine !== seq) return STALE
      throw error
    } finally {
      if (mine === seq) loading.value = false
    }
  }
  return {
    loading,
    run,
    isStale: (value) => value === STALE,
    invalidate() {
      seq++
      loading.value = false
    },
  }
}

test('科目下拉响应落地前换了账套，旧账套科目不能覆盖新账套', async () => {
  const reply = deferred()
  const profitSubjects = { value: [] }
  const latest = makeLatest()
  const store = { bookId: 1, currentPeriod: { year: 2026 } }
  const loadProfitSubjects = new Function('deps', `
    const {
      store, profitSubjects, subjectApi, runProfitSubjectsLoad,
      isProfitSubjectsStale,
    } = deps
    ${grabFn('loadProfitSubjects')}
    return loadProfitSubjects
  `)({
    store,
    profitSubjects,
    subjectApi: { subjectFlat: () => reply.promise },
    runProfitSubjectsLoad: latest.run,
    isProfitSubjectsStale: latest.isStale,
  })

  const request = loadProfitSubjects(1, 2026)
  store.bookId = 2
  reply.resolve([{ code: 'OLD' }])
  await request

  assert.deepEqual(profitSubjects.value, [])

  const retainedReply = deferred()
  const retainedSubjects = { value: [] }
  const retainedLatest = makeLatest()
  const retainedStore = { bookId: 1, currentYear: 2026 }
  const loadRetainedSubjects = new Function('deps', `
    const {
      store, retainedSubjects, subjectApi, runRetainedSubjectsLoad,
      isRetainedSubjectsStale,
    } = deps
    ${grabFn('loadRetainedSubjects')}
    return loadRetainedSubjects
  `)({
    store: retainedStore,
    retainedSubjects,
    subjectApi: { subjectFlat: () => retainedReply.promise },
    runRetainedSubjectsLoad: retainedLatest.run,
    isRetainedSubjectsStale: retainedLatest.isStale,
  })

  const retainedRequest = loadRetainedSubjects(1, 2026)
  retainedStore.bookId = 2
  retainedReply.resolve([{ code: 'OLD' }])
  await retainedRequest

  assert.deepEqual(retainedSubjects.value, [])
})

test('科目设置写请求返回前换了账套，旧结果不写当前页面', async () => {
  const reply = deferred()
  const profit = { value: { setting_code: '' } }
  const profitFormCode = { value: 'AUTO' }
  const profitAsked = { value: false }
  const operating = { value: false }
  const savingProfit = { value: false }
  const messages = []
  const store = { bookId: 1, currentPeriod: { year: 2026 } }
  const onProfitChange = new Function('deps', `
    let alive = true
    const {
      store, profit, profitFormCode, profitAsked, api, ElMessage,
      failureText, AUTO, operating, savingProfit,
    } = deps
    ${grabFn('onProfitChange')}
    return onProfitChange
  `)({
    store,
    profit,
    profitFormCode,
    profitAsked,
    operating,
    savingProfit,
    api: { setProfitSubject: () => reply.promise },
    ElMessage: { success: text => messages.push(text), error: text => messages.push(text) },
    failureText: (_error, fallback) => fallback,
    AUTO: 'AUTO',
  })

  const request = onProfitChange('4103')
  store.bookId = 2
  reply.resolve({ source: 'setting', setting_code: '4103' })
  await request

  assert.equal(profit.value.setting_code, '')
  assert.equal(profitAsked.value, false)
  assert.deepEqual(messages, [])
})

function carryHarness({ ask, apiResult, loadPeriods }) {
  const store = {
    bookId: 1,
    periodId: 10,
    currentPeriod: { id: 10, code: '2026-01' },
  }
  const said = { success: [], warning: [], error: [] }
  const deps = {
    store,
    prevBlocked: { value: false },
    prevPeriod: { value: { code: '2025-12' } },
    carryInfo: { value: { has: false, vouchers: [] } },
    carrying: { value: false },
    operating: { value: false },
    ask,
    api: { carryForward: apiResult },
    storeLoadPeriods: loadPeriods,
    loadCarryInfo: async () => {},
    ElMessage: {
      success: text => said.success.push(text),
      warning: text => said.warning.push(text),
      error: text => said.error.push(text),
    },
    failureText: text => text?.message || '结转失败',
    Switch: Symbol('Switch'),
  }
  const doCarry = new Function('deps', `
    let alive = true
    const {
      store, prevBlocked, prevPeriod, carryInfo, carrying, operating, ask, api,
      loadCarryInfo, ElMessage, failureText, Switch,
    } = deps
    store.loadPeriods = deps.storeLoadPeriods
    ${grabFn('doCarry')}
    return doCarry
  `)(deps)
  return { store, said, carrying: deps.carrying, operating: deps.operating, doCarry }
}

test('结转确认框打开期间换账套，确认后不再发请求', async () => {
  const answer = deferred()
  let calls = 0
  const page = carryHarness({
    ask: () => answer.promise,
    apiResult: async () => { calls++; return { replaced: false, vouchers: ['记-1'] } },
    loadPeriods: async () => {},
  })

  const request = page.doCarry()
  page.store.bookId = 2
  answer.resolve(true)
  await request

  assert.equal(calls, 0)
  assert.equal(page.carrying.value, false)
})

test('结转确认框打开时再次点击只弹一次，也不会覆盖原确认会话', async () => {
  const answer = deferred()
  let asks = 0
  const page = carryHarness({
    ask: () => {
      asks += 1
      return answer.promise
    },
    apiResult: async () => ({ replaced: false, vouchers: ['记-1'] }),
    loadPeriods: async () => {},
  })

  const first = page.doCarry()
  const second = page.doCarry()
  assert.equal(asks, 1)
  assert.equal(page.operating.value, true)
  answer.resolve(false)
  await Promise.all([first, second])

  assert.equal(page.operating.value, false)
  assert.equal(page.carrying.value, false)
})

test('结转成功后期间刷新失败，不把已成功的结转报成失败', async () => {
  const page = carryHarness({
    ask: async () => true,
    apiResult: async () => ({ replaced: false, vouchers: ['记-1'] }),
    loadPeriods: async () => { throw new Error('refresh failed') },
  })

  await page.doCarry()

  assert.equal(page.said.success.length, 1)
  assert.equal(page.said.error.length, 0)
  assert.match(page.said.warning[0], /结转已完成，但期间列表刷新失败/)
})

test('结账与批量反结账也固定发起上下文，并把确认成功与刷新失败分开', () => {
  for (const name of ['doClose', 'previewUnclose']) {
    const source = grabFn(name)
    assert.match(source, /const bookId = store\.bookId/)
    assert.match(source, /const sameContext = \(\) => store\.bookId === bookId && store\.periodId === p\.id/)
    assert.match(source, /if \(!sameContext\(\)\) return/)
    assert.match(source, /已完成，但期间列表刷新失败/)
  }
})
