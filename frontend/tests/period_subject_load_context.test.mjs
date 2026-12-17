/**
 * 期末页：本年利润 / 未分配利润科目的读取与写入上下文。
 *
 * 同账套同年度也会重复读取；先发后到的科目表、设置状态或写入结果不能
 * 覆盖后一趟。科目设定在途时再次选择要回到已保存值，切账套/年度后旧结果
 * 不得改写新页面。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PANEL = fs.readFileSync(
  new URL('../src/views/period/PeriodPanel.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PANEL)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = PANEL.indexOf('{', PANEL.indexOf('(', match.index))
  assert.notEqual(open, -1, `${name} 没有函数体`)
  let depth = 0
  let quote = null
  for (let index = open; index < PANEL.length; index++) {
    const char = PANEL[index]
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
    if (char === '}' && --depth === 0) return PANEL.slice(match.index, index + 1)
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

function makeSubjectLoadHarness(kind) {
  const requests = []
  const subjects = { value: [{ code: 'OLD' }] }
  const latest = makeLatest()
  const store = kind === 'profit'
    ? { bookId: 7, currentPeriod: { year: 2026 } }
    : { bookId: 7, currentYear: 2026 }
  const fnName = kind === 'profit' ? 'loadProfitSubjects' : 'loadRetainedSubjects'
  const subjectsName = kind === 'profit' ? 'profitSubjects' : 'retainedSubjects'
  const runName = kind === 'profit'
    ? 'runProfitSubjectsLoad' : 'runRetainedSubjectsLoad'
  const staleName = kind === 'profit'
    ? 'isProfitSubjectsStale' : 'isRetainedSubjectsStale'
  const loadSubjects = new Function('deps', `
    const {
      store, ${subjectsName}, subjectApi,
      ${runName}, ${staleName},
    } = deps
    ${grabFn(fnName)}
    return ${fnName}
  `)({
    store,
    [subjectsName]: subjects,
    subjectApi: {
      subjectFlat(bookId, params) {
        requests.push([bookId, params.year])
        return new Promise((resolve, reject) => {
          requests.at(-1).reply = { resolve, reject }
        })
      },
    },
    [runName]: latest.run,
    [staleName]: latest.isStale,
  })
  return { store, subjects, loading: latest.loading, requests, loadSubjects }
}

function makeInfoHarness(kind) {
  const requests = []
  const latest = makeLatest()
  const store = kind === 'profit'
    ? { bookId: 7, currentPeriod: { year: 2026 } }
    : { bookId: 7, currentYear: 2026 }
  const value = { value: { setting_code: '' } }
  const valueForm = { value: 'AUTO' }
  const asked = { value: false }
  const loadedSubjects = []
  const fnName = kind === 'profit' ? 'loadProfit' : 'loadRetained'
  const subjectLoader = kind === 'profit' ? 'loadProfitSubjects' : 'loadRetainedSubjects'
  const apiFn = kind === 'profit' ? 'getProfitSubject' : 'getRetainedSubject'
  const valueName = kind
  const formName = kind === 'profit' ? 'profitFormCode' : 'retainedFormCode'
  const askedName = kind === 'profit' ? 'profitAsked' : 'retainedAsked'
  const runName = kind === 'profit' ? 'runProfitLoad' : 'runRetainedLoad'
  const staleName = kind === 'profit' ? 'isProfitLoadStale' : 'isRetainedLoadStale'
  const invalidateName = kind === 'profit'
    ? 'invalidateProfitLoad' : 'invalidateRetainedLoad'
  const invalidateSubjectsName = kind === 'profit'
    ? 'invalidateProfitSubjectsLoad' : 'invalidateRetainedSubjectsLoad'
  const loadInfo = new Function('deps', `
    const {
      store, ${valueName}, ${formName}, ${askedName}, ${subjectLoader},
      ${runName}, ${staleName}, ${invalidateName}, ${invalidateSubjectsName},
      api, AUTO,
    } = deps
    ${grabFn(fnName)}
    return ${fnName}
  `)({
    store,
    [valueName]: value,
    [formName]: valueForm,
    [askedName]: asked,
    [runName]: latest.run,
    [staleName]: latest.isStale,
    [invalidateName]: latest.invalidate,
    [invalidateSubjectsName]: () => {},
    [subjectLoader]: (...args) => loadedSubjects.push(args),
    api: {
      [apiFn](bookId, year) {
        const request = { bookId, year }
        requests.push(request)
        return new Promise((resolve, reject) => {
          request.reply = { resolve, reject }
        })
      },
    },
    AUTO: '__auto__',
  })
  return { store, value, valueForm, asked, loadedSubjects, requests, loadInfo }
}

function makeChangeHarness(kind) {
  const requests = []
  const messages = { success: [], error: [] }
  const saving = { value: false }
  const operating = { value: false }
  const store = kind === 'profit'
    ? { bookId: 7, currentPeriod: { year: 2026 } }
    : { bookId: 7, currentYear: 2026 }
  const value = { value: { setting_code: '4103' } }
  const form = { value: '4103' }
  const asked = { value: false }
  const fnName = kind === 'profit' ? 'onProfitChange' : 'onRetainedChange'
  const apiFn = kind === 'profit' ? 'setProfitSubject' : 'setRetainedSubject'
  const change = new Function('deps', `
    let alive = true
    const {
      store, ${kind}, ${kind}FormCode, ${kind}Asked, operating,
      saving${kind === 'profit' ? 'Profit' : 'Retained'}, api, ElMessage,
      failureText, AUTO,
    } = deps
    ${grabFn(fnName)}
    return ${fnName}
  `)({
    store,
    [kind]: value,
    [`${kind}FormCode`]: form,
    [`${kind}Asked`]: asked,
    operating,
    [`saving${kind === 'profit' ? 'Profit' : 'Retained'}`]: saving,
    api: {
      [apiFn](bookId, year, code) {
        const request = { bookId, year, code }
        requests.push(request)
        return new Promise((resolve, reject) => {
          request.reply = { resolve, reject }
        })
      },
    },
    ElMessage: {
      success(message) { messages.success.push(message) },
      error(message) { messages.error.push(message) },
    },
    failureText: (_error, fallback) => fallback,
    AUTO: '__auto__',
  })
  return { store, value, form, asked, saving, operating, requests, messages, change }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log(`  OK   ${name}`)
    pass++
  } catch (error) {
    console.log(`  FAIL ${name}: ${error.message}`)
    fail++
  }
}

console.log('== 科目下拉读取 ==')

for (const [kind, label] of [['profit', '本年利润'], ['retained', '未分配利润']]) {
  await test(`${label}科目表同上下文乱序，先发后到的旧响应不覆盖新结果`, async () => {
    const page = makeSubjectLoadHarness(kind)
    const first = page.loadSubjects(7, 2026)
    const second = page.loadSubjects(7, 2026)
    assert.equal(page.requests.length, 2)
    assert.equal(page.loading.value, true)

    page.requests[1].reply.resolve([{ code: 'NEW' }])
    await second
    assert.deepEqual(page.subjects.value, [{ code: 'NEW' }])
    page.requests[0].reply.resolve([{ code: 'OLD' }])
    await first

    assert.deepEqual(page.subjects.value, [{ code: 'NEW' }])
    assert.equal(page.loading.value, false)
  })

  await test(`${label}科目状态同上下文乱序，旧响应不覆盖新设定`, async () => {
    const page = makeInfoHarness(kind)
    const first = page.loadInfo()
    const second = page.loadInfo()
    assert.equal(page.requests.length, 2)

    page.requests[1].reply.resolve({
      setting_code: 'NEW', subject: { code: 'NEW' }, source: 'setting',
    })
    await second
    page.requests[0].reply.resolve({
      setting_code: 'OLD', subject: { code: 'OLD' }, source: 'setting',
    })
    await first

    assert.equal(page.value.value.setting_code, 'NEW')
    assert.equal(page.valueForm.value, 'NEW')
    assert.equal(page.asked.value, true)
    assert.equal(page.loadedSubjects.length, 1)
  })
}

console.log('\n== 科目设定写入 ==')

for (const [kind, label] of [['profit', '本年利润'], ['retained', '未分配利润']]) {
  await test(`${label}设定连选只发一次，在途再选回到已保存值`, async () => {
    const page = makeChangeHarness(kind)
    const first = page.change('4104')
    assert.equal(page.saving.value, true)
    assert.equal(page.requests.length, 1)

    page.form.value = '4105'
    await page.change('4105')
    assert.equal(page.requests.length, 1)
    assert.equal(page.form.value, '4103')

    page.requests[0].reply.resolve({
      source: 'setting', setting_code: '4104',
    })
    await first
    assert.equal(page.value.value.setting_code, '4104')
    assert.equal(page.form.value, '4104')
    assert.equal(page.asked.value, true)
    assert.equal(page.saving.value, false)
  })

  await test(`${label}设定在途切账套，不写新页面也不提示`, async () => {
    const page = makeChangeHarness(kind)
    const running = page.change('4104')
    page.store.bookId = 8
    page.requests[0].reply.resolve({
      source: 'setting', setting_code: '4104',
    })
    await running

    assert.equal(page.value.value.setting_code, '4103')
    assert.equal(page.form.value, '4103')
    assert.equal(page.asked.value, false)
    assert.deepEqual(page.messages, { success: [], error: [] })
    assert.equal(page.saving.value, false)
  })

  await test(`${label}设定失败时拨回原值并释放锁`, async () => {
    const page = makeChangeHarness(kind)
    page.form.value = '4104'
    const running = page.change('4104')
    page.requests[0].reply.reject({ response: { data: { detail: '失败' } } })
    await running

    assert.equal(page.form.value, '4103')
    assert.deepEqual(page.messages.error, ['设定失败'])
    assert.equal(page.saving.value, false)
  })
}

await test('目的科目下拉接入独立读取守卫，写入受锁且显示状态', () => {
  assert.match(PANEL, /useLatestLoad\('period\/profit-info'\)/)
  assert.match(PANEL, /useLatestLoad\('period\/profit-subjects'\)/)
  assert.match(PANEL, /useLatestLoad\('period\/retained-info'\)/)
  assert.match(PANEL, /useLatestLoad\('period\/retained-subjects'\)/)
  assert.match(PANEL, /:disabled="!store\.canWrite \|\| operating \|\| savingProfit"/)
  assert.match(PANEL, /:disabled="!store\.canWrite \|\| operating \|\| savingRetained"/)
  assert.match(PANEL, /:loading="profitLoading \|\| savingProfit"/)
  assert.match(PANEL, /:loading="retainedLoading \|\| savingRetained"/)
  assert.match(PANEL, /if \(operating\.value \|\| savingProfit\.value\)/)
  assert.match(PANEL, /if \(operating\.value \|\| savingRetained\.value\)/)
  assert.match(PANEL, /if \(store\.bookId !== bookId \|\| store\.currentPeriod\?\.year !== year\) return/)
  assert.match(PANEL, /if \(store\.bookId !== bookId \|\| store\.currentYear !== year\) return/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
