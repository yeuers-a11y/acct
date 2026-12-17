import assert from 'node:assert/strict'
import fs from 'node:fs'

const VIEW = fs.readFileSync(
  new URL('../src/views/docs/FeatureDocsView.vue', import.meta.url), 'utf8')

const START = 'let observer = null'
const END = '</script>'
const BLOCK = VIEW.slice(VIEW.indexOf(START), VIEW.indexOf(END, VIEW.indexOf(START)))

function deferred() {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

function makeHarness() {
  const state = {
    activeId: { value: 'fd-sec-1' },
    created: 0,
    observed: 0,
    disconnected: 0,
    callback: null,
    mounted: null,
    unmounted: null,
    nextTick: deferred(),
  }
  class FakeObserver {
    constructor(callback) {
      state.created += 1
      state.callback = callback
    }
    observe() { state.observed += 1 }
    disconnect() { state.disconnected += 1 }
  }
  const factory = new Function('deps', `
    const {
      nextTick, document, IntersectionObserver, headingList, activeId,
      onMounted, onBeforeUnmount,
    } = deps
    ${BLOCK}
  `)
  factory({
    nextTick: () => state.nextTick.promise,
    document: {
      querySelector: () => ({ id: 'content-root' }),
      getElementById: (id) => ({ id }),
    },
    IntersectionObserver: FakeObserver,
    headingList: [{ id: 'fd-sec-1' }, { id: 'fd-sec-2' }],
    activeId: state.activeId,
    onMounted: (fn) => { state.mounted = fn },
    onBeforeUnmount: (fn) => { state.unmounted = fn },
  })
  return state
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

console.log('== 功能文档页：目录观察器离页生命周期 ==')

await test('等待 nextTick 期间离页：不再创建无法断开的观察器', async () => {
  const page = makeHarness()
  const mounted = page.mounted()
  page.unmounted()
  page.nextTick.resolve()
  await mounted
  assert.equal(page.created, 0, '页面已卸载，仍新建了目录观察器')
  assert.equal(page.observed, 0)
})

await test('观察器回调在离页后返回：不再改写目录高亮', async () => {
  const page = makeHarness()
  const mounted = page.mounted()
  page.nextTick.resolve()
  await mounted
  assert.equal(page.created, 1)
  assert.equal(page.observed, 2)

  page.unmounted()
  assert.equal(page.disconnected, 1)
  page.callback([{ isIntersecting: true, target: { id: 'fd-sec-2' } }])
  assert.equal(page.activeId.value, 'fd-sec-1', '离页后的观察器回调仍改写了旧目录高亮')
})

console.log(`OK  feature_docs_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
