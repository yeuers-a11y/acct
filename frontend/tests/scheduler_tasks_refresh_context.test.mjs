/**
 * 计划任务页的手动刷新与后台轮询上下文。
 *
 * 手动刷新要能覆盖正在进行的轮询，最终只允许最后一趟请求落进页面；
 * 刷新入口必须防重，后台轮询遇到显式刷新则让路，旧失败不能干扰新结果。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/system/SchedulerTasks.vue', import.meta.url), 'utf8')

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

function makeHarness(handlers = {}) {
  const calls = { tasks: 0, runs: 0 }
  const state = {
    tasks: { value: [] },
    runs: { value: [] },
    loading: { value: false },
    runsLoading: { value: false },
    refreshing: { value: false },
    api: {
      schedulerTasks() {
        calls.tasks += 1
        return (handlers.tasks || (async () => []))(calls.tasks)
      },
      schedulerRuns(limit) {
        calls.runs += 1
        assert.equal(limit, 50)
        return (handlers.runs || (async () => []))(calls.runs)
      },
    },
  }
  const functions = new Function('deps', `
    let alive = true
    const { tasks, runs, loading, runsLoading, refreshing, api } = deps
    let tasksSeq = 0
    let runsSeq = 0
    ${['loadTasks', 'loadRuns', 'refresh'].map(grabFn).join('\n')}
    return {
      loadTasks, loadRuns, refresh,
      invalidate() { tasksSeq += 1; runsSeq += 1 },
      unmount() {
        alive = false
        tasksSeq += 1
        runsSeq += 1
      },
    }
  `)(state)
  return { ...state, calls, functions }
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

console.log('== 计划任务刷新与轮询上下文 ==')

await test('后台轮询在途时手动刷新会覆盖它，旧轮询晚回不能倒灌', async () => {
  const pollReply = deferred()
  const tasksReply = deferred()
  const refreshReply = deferred()
  const page = makeHarness({
    tasks: () => tasksReply.promise,
    runs: (call) => (call === 1 ? pollReply.promise : refreshReply.promise),
  })

  const poll = page.functions.loadRuns()
  const refreshing = page.functions.refresh()
  assert.equal(page.calls.tasks, 1)
  assert.equal(page.calls.runs, 2)
  assert.equal(page.runsLoading.value, true)
  assert.equal(page.refreshing.value, true)

  refreshReply.resolve([{ run_id: 'new' }])
  tasksReply.resolve([{ task_key: 'daily:backup' }])
  assert.equal(await refreshing, true)
  assert.deepEqual(page.runs.value, [{ run_id: 'new' }])
  assert.equal(page.runsLoading.value, false)
  assert.equal(page.refreshing.value, false)

  pollReply.resolve([{ run_id: 'old' }])
  assert.equal(await poll, false)
  assert.deepEqual(page.runs.value, [{ run_id: 'new' }])
})

await test('手动刷新连点只发一趟，刷新在途时轮询不会叠请求', async () => {
  const tasksReply = deferred()
  const runsReply = deferred()
  const page = makeHarness({
    tasks: () => tasksReply.promise,
    runs: () => runsReply.promise,
  })

  const first = page.functions.refresh()
  const second = page.functions.refresh()
  const poll = page.functions.loadRuns()
  assert.equal(page.calls.tasks, 1)
  assert.equal(page.calls.runs, 1)
  assert.equal(await second, false)
  assert.equal(await poll, false)

  tasksReply.resolve([{ task_key: 'monthly:closing' }])
  runsReply.resolve([{ run_id: 'r1' }])
  assert.equal(await first, true)
  assert.equal(page.tasks.value.length, 1)
  assert.equal(page.runs.value.length, 1)
  assert.equal(page.loading.value, false)
  assert.equal(page.runsLoading.value, false)
  assert.equal(page.refreshing.value, false)
})

await test('旧轮询失败不覆盖新数据，也不影响下一轮成功', async () => {
  const oldPoll = deferred()
  const manualRuns = deferred()
  const nextPoll = deferred()
  const page = makeHarness({
    tasks: async () => [],
    runs: (call) => {
      if (call === 1) return oldPoll.promise
      if (call === 2) return manualRuns.promise
      return nextPoll.promise
    },
  })

  const failed = page.functions.loadRuns()
  const refreshing = page.functions.refresh()
  manualRuns.resolve([{ run_id: 'kept' }])
  assert.equal(await refreshing, true)

  oldPoll.reject(new Error('outdated'))
  assert.equal(await failed, false)
  assert.deepEqual(page.runs.value, [{ run_id: 'kept' }])
  assert.equal(page.runsLoading.value, false)

  const next = page.functions.loadRuns()
  nextPoll.resolve([{ run_id: 'fresh' }])
  assert.equal(await next, true)
  assert.deepEqual(page.runs.value, [{ run_id: 'fresh' }])
})

await test('卸载后在途响应失效，刷新按钮防重并正确清理轮询定时器', async () => {
  const pollReply = deferred()
  const page = makeHarness({ runs: () => pollReply.promise })
  const poll = page.functions.loadRuns()
  page.functions.invalidate()
  pollReply.resolve([{ run_id: 'after-unmount' }])
  assert.equal(await poll, false)
  assert.deepEqual(page.runs.value, [])

  const button = PAGE.slice(PAGE.indexOf('<div class="tools">'), PAGE.indexOf('</div>', PAGE.indexOf('<div class="tools">')) + 6)
  assert.match(button, /:loading="refreshing"/)
  assert.match(button, /:disabled="refreshing"/)
  assert.match(PAGE, /clearInterval\(timer\)[\s\S]*tasksSeq \+= 1[\s\S]*runsSeq \+= 1/)
})

await test('卸载后的排队轮询直接退出，不再发起请求或改加载态', async () => {
  const page = makeHarness()
  page.functions.unmount()
  assert.equal(await page.functions.loadRuns(), false)
  assert.equal(page.calls.runs, 0, '页面卸载后仍发出了执行记录请求')
  assert.equal(page.runsLoading.value, false)
})

await test('手动刷新在途卸载：晚到收尾不再改写旧页面刷新锁', async () => {
  const tasksReply = deferred()
  const runsReply = deferred()
  const page = makeHarness({
    tasks: () => tasksReply.promise,
    runs: () => runsReply.promise,
  })
  const running = page.functions.refresh()
  assert.equal(page.refreshing.value, true)
  page.functions.unmount()
  tasksReply.resolve([{ task_key: 'daily:backup' }])
  runsReply.resolve([{ run_id: 'late' }])
  assert.equal(await running, false)
  assert.equal(page.refreshing.value, true, '离页后收尾仍改写了旧页面刷新锁')
  assert.deepEqual(page.tasks.value, [])
  assert.deepEqual(page.runs.value, [])
})

await test('卸载钩子标记失活，轮询回调也检查存活', () => {
  assert.match(PAGE, /setInterval\(\(\) => \{\s*if \(!alive\) return\s+void loadRuns\(\)/)
  const unmount = PAGE.match(/onUnmounted\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, '找不到计划任务页的卸载钩子')
  assert.match(unmount[0], /alive = false/)
  assert.match(unmount[0], /clearInterval\(timer\)/)
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
