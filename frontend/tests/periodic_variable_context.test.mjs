import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/periodic/page.js', import.meta.url), 'utf8')

function grabAsyncArrow(name) {
  const start = SRC.indexOf(`const ${name} =`)
  assert.notEqual(start, -1, `源码里找不到 const ${name} =`)
  const open = SRC.indexOf('{', SRC.indexOf('=>', start))
  let depth = 0
  let quote = null
  for (let index = open; index < SRC.length; index++) {
    const char = SRC[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) return SRC.slice(start, index + 1)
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

function makePage() {
  const requests = []
  const gates = []
  const timers = new Map()
  const cleared = []
  let nextTimer = 1
  const varCatalog = { value: [] }
  const varPreviews = { value: {} }
  const message = { value: '' }

  const factory = new Function('deps', `
    let alive = true
    let varTimer = null
    const varSeq = {}
    const {
      host, draft, year, month, varCatalog, varPreviews, message,
      errorText, setTimeout, clearTimeout,
    } = deps
    ${grabAsyncArrow('loadVariables')}
    ${grabAsyncArrow('refreshVariables')}
    ${grabAsyncArrow('scheduleVariables')}
    return {
      loadVariables,
      refreshVariables,
      scheduleVariables,
      unmountContext() { alive = false },
    }
  `)
  const page = factory({
    host: {
      api: {
        post(url, payload) {
          const gate = deferred()
          requests.push({ url, payload })
          gates.push(gate)
          return gate.promise
        },
      },
    },
    draft: { value: { day_of_month: 15, name: '房租', entries: [] } },
    year: { value: 2026 },
    month: { value: 12 },
    varCatalog,
    varPreviews,
    message,
    errorText(error) {
      return error?.message || '操作失败'
    },
    setTimeout(callback, ms) {
      const id = nextTimer++
      timers.set(id, { callback, ms })
      return id
    },
    clearTimeout(id) {
      cleared.push(id)
      timers.delete(id)
    },
  })

  return {
    ...page,
    varCatalog,
    varPreviews,
    message,
    requests,
    timers,
    cleared,
    gateAt(index) {
      assert.ok(gates[index], `第 ${index + 1} 个变量请求尚未发出`)
      return gates[index]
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

console.log('== 周期记账：摘要变量请求与离页定时器 ==')

await test('较早请求失败：不覆盖后来请求成功的变量结果与页面提示', async () => {
  const page = makePage()
  const target = { key: 'entry:0' }
  const first = page.refreshVariables(target, '旧摘要')
  const second = page.refreshVariables(target, '新摘要')

  page.gateAt(1).resolve({
    variables: [{ name: '本月', value: '2026-12' }],
    resolved: '新摘要 2026-12',
    unknown: [],
  })
  await second
  page.gateAt(0).reject(new Error('旧请求网络失败'))
  await first

  assert.equal(page.varCatalog.value[0].name, '本月')
  assert.equal(page.varPreviews.value['entry:0'].text, '新摘要 2026-12')
  assert.equal(page.message.value, '')
})

await test('当前请求失败：仍显示错误提示', async () => {
  const page = makePage()
  const running = page.refreshVariables({ key: 'entry:0' }, '当前摘要')
  page.gateAt(0).reject(new Error('变量服务不可用'))
  await running

  assert.equal(page.message.value, '变量服务不可用')
})

await test('连续输入摘要：只保留最后一次变量请求', async () => {
  const page = makePage()
  const target = { key: 'entry:0' }
  page.scheduleVariables(target, '第一次')
  page.scheduleVariables(target, '第二次')

  assert.equal(page.timers.size, 1)
  assert.equal(page.cleared.length, 1)
  page.runNextTimer()
  assert.equal(page.requests.length, 1)
  assert.equal(page.requests[0].payload.template, '第二次')
})

await test('定时器等待期间离页：不再发出变量请求', () => {
  const page = makePage()
  page.scheduleVariables({ key: 'entry:0' }, '离页前的摘要')
  page.unmountContext()
  page.runNextTimer()

  assert.equal(page.requests.length, 0)
})

await test('卸载钩子标记失活并清理排队的变量定时器', () => {
  const unmount = SRC.match(/host\.onUnmounted\(\(\) => \{[\s\S]*?\n      \}\)/)
  assert.ok(unmount, '找不到周期记账页的卸载钩子')
  assert.match(unmount[0], /alive = false/)
  assert.match(unmount[0], /clearTimeout\(varTimer\)/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  periodic_variable_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
