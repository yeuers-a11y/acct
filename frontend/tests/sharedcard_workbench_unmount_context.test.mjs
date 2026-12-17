import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/sharedcard/components/WorkBenchTab.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PAGE)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = PAGE.indexOf('{', PAGE.indexOf('(', match.index))
  let depth = 0
  let quote = null
  for (let index = open; index < PAGE.length; index++) {
    const char = PAGE[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) return PAGE.slice(match.index, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

function grabWatchCallback(name) {
  const start = PAGE.indexOf(`watch(${name},`)
  assert.notEqual(start, -1, `源码里找不到 watch(${name})`)
  const arrow = PAGE.indexOf('=>', start)
  assert.notEqual(arrow, -1, `${name} 的 watch 不是箭头函数`)
  const open = PAGE.indexOf('{', arrow)
  let depth = 0
  let quote = null
  for (let index = open; index < PAGE.length; index++) {
    const char = PAGE[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) {
      return `async function(open) ${PAGE.slice(open, index + 1)}`
    }
  }
  throw new Error(`${name} 的 watch 回调没配平`)
}

function makePage() {
  const calls = { scrollBy: [], cleared: [] }
  const timers = new Map()
  const pendingTicks = []
  let nextTimer = 1
  const box = {
    scrollTop: 0,
    scrollHeight: 200,
    clientHeight: 80,
    scrollBy(options) {
      calls.scrollBy.push(options)
      this.scrollTop += options.top
    },
  }
  const periodChipsRef = { value: box }
  const periodAtStart = { value: true }
  const periodAtEnd = { value: true }

  const factory = new Function('deps', `
    let alive = true
    let periodScrollTimer = null
    const {
      periodChipsRef, periodAtStart, periodAtEnd,
      nextTick, setTimeout, clearTimeout,
    } = deps
    ${grabFn('syncPeriodButtons')}
    ${grabFn('shiftPeriodChips')}
    const onShowPeriods = ${grabWatchCallback('showPeriods')}
    return {
      syncPeriodButtons,
      shiftPeriodChips,
      onShowPeriods,
      unmountContext() { alive = false },
    }
  `)
  const page = factory({
    periodChipsRef,
    periodAtStart,
    periodAtEnd,
    nextTick() {
      return new Promise((resolve) => pendingTicks.push(resolve))
    },
    setTimeout(callback, ms) {
      const id = nextTimer++
      timers.set(id, { callback, ms })
      return id
    },
    clearTimeout(id) {
      calls.cleared.push(id)
      timers.delete(id)
    },
  })

  return {
    ...page,
    box,
    periodAtStart,
    periodAtEnd,
    calls,
    timers,
    pendingTicks,
    flushTicks() {
      while (pendingTicks.length) pendingTicks.shift()()
    },
    runNextTimer() {
      const entry = timers.entries().next().value
      assert.ok(entry, '没有可执行的定时器')
      const [id, timer] = entry
      timers.delete(id)
      timer.callback()
      return timer
    },
  }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log('  OK   ' + name)
    pass++
  } catch (error) {
    console.log('  FAIL ' + name + '\n       ' + String(error.message).split('\n')[0])
    fail++
  }
}

console.log('== 共享卡工作台：期间栏离页后的滚动回调 ==')

await test('滚动后的同步定时器晚到：已离页不再改写按钮状态', () => {
  const page = makePage()
  page.shiftPeriodChips(1)
  page.unmountContext()
  page.runNextTimer()

  assert.equal(page.periodAtStart.value, true)
  assert.equal(page.periodAtEnd.value, true)
})

await test('展开期间栏等待渲染期间离页：不再滚动旧横条或同步按钮', async () => {
  const page = makePage()
  const running = page.onShowPeriods(true)
  assert.equal(page.pendingTicks.length, 1)

  page.unmountContext()
  page.flushTicks()
  await running

  assert.equal(page.box.scrollTop, 0)
  assert.equal(page.periodAtStart.value, true)
  assert.equal(page.periodAtEnd.value, true)
})

await test('正常展开期间栏：仍滚到末尾并同步两端按钮', async () => {
  const page = makePage()
  const running = page.onShowPeriods(true)
  page.flushTicks()
  await running

  assert.equal(page.box.scrollTop, 200)
  assert.equal(page.periodAtStart.value, false)
  assert.equal(page.periodAtEnd.value, true)
})

await test('正常横向滚动：仍滚一行并延迟同步按钮', () => {
  const page = makePage()
  page.shiftPeriodChips(1)
  assert.deepEqual(page.calls.scrollBy, [{ top: 29, behavior: 'smooth' }])
  assert.equal(page.timers.size, 1)

  const timer = page.runNextTimer()
  assert.equal(timer.ms, 200)
  assert.equal(page.periodAtStart.value, false)
  assert.equal(page.periodAtEnd.value, false)
})

await test('连续滚动只保留最后一次同步，卸载钩子清理排队的定时器', () => {
  const page = makePage()
  page.shiftPeriodChips(1)
  page.shiftPeriodChips(1)

  assert.equal(page.timers.size, 1)
  assert.equal(page.calls.cleared.length, 1)

  const unmount = PAGE.match(/onBeforeUnmount\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, '找不到工作台期间栏的卸载钩子')
  assert.match(unmount[0], /alive = false/)
  assert.match(unmount[0], /clearTimeout\(periodScrollTimer\)/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  sharedcard_workbench_unmount_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
