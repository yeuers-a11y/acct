/**
 * 「切回前台重取一次数据」这一刀。
 *
 * 用户报的现象：凭证列表页「过了几秒，点击就会整个页面刷新」。
 * 根因不在缓存本身，而在壳层（MainLayout）：切回前台时它让 viewKey 变，
 * `<component :key="viewKey">` 把整页组件连同 DOM 一起销毁重建 ——
 * 表格先空后满、滚动与勾选全丢，用户刚点下去的那一下也被这一重挂吞掉。
 *
 * 改法：壳层改成派事件，页面自己原地重取（不重建组件）。
 * 这里盯三件事：
 *   1. 派发事件 → 页面重取；
 *   2. 页面卸载 → 不再重取（别在看不见的页面上发请求）；
 *   3. 壳层那条路**不再**动 viewKey，而「刷新当前页」按钮那条路**仍然**动 ——
 *      前者是「回到前台顺手看一眼」，重挂整页太粗暴；后者是用户明确点的，重挂才对。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'
import { createRenderer } from 'vue'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const read = (p) => fs.readFileSync(new URL(p, import.meta.url), 'utf8')

// 组合式函数用的是 window —— Node 里没有，给一个最小的替身
globalThis.window = new EventTarget()

const server = await createServer({
  root: ROOT, logLevel: 'error', server: { middlewareMode: true }
})
const { useForegroundRefresh, FOREGROUND_REFRESH_EVENT } =
  await server.ssrLoadModule('/src/composables/useForegroundRefresh.js')
const { useLatestLoad } = await server.ssrLoadModule('/src/composables/useLatestLoad.js')

let pass = 0, fail = 0
const t = (name, fn) => { try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ } }
/** 异步版用例（要等请求落地的那几条）。用法与 t() 一样，直接 await。 */
const ta = async (name, fn) => {
  try { await fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

/**
 * 无 DOM 的挂载：用 vue 的自定义渲染器，节点的增删改都是空实现。
 * 组合式函数要的就是 onMounted / onUnmounted 这两个时机，跟 DOM 没关系。
 */
const nodeOps = {
  insert(child, parent) { (parent.children ||= []).push(child) },
  remove(child) { const i = child.parent?.children?.indexOf(child); if (i >= 0) child.parent.children.splice(i, 1) },
  createElement: (tag) => ({ tag, children: [] }),
  createText: (text) => ({ text }),
  createComment: (text) => ({ comment: text }),
  setText(node, text) { node.text = text },
  setElementText(node, text) { node.text = text },
  parentNode: (node) => node.parent ?? null,
  nextSibling: () => null,
  querySelector: () => null,
  setScopeId() {},
  patchProp() {},
}
const { createApp } = createRenderer(nodeOps)

/** 挂一个只干「订阅切回前台重取」这件事的组件，返回 { calls, app } */
function mountSubscriber() {
  const calls = []
  const app = createApp({
    setup() {
      useForegroundRefresh(() => calls.push(Date.now()))
      return () => null
    },
  })
  app.mount({ tag: 'root', children: [] })
  return { calls, app }
}

// ---- 组合式函数本身 ----
t('事件名是个非空字符串（壳层与页面靠它对上）', () => {
  assert.equal(typeof FOREGROUND_REFRESH_EVENT, 'string')
  assert.ok(FOREGROUND_REFRESH_EVENT.length > 0)
})

t('派发事件 → 页面重取一次', () => {
  const { calls, app } = mountSubscriber()
  window.dispatchEvent(new Event(FOREGROUND_REFRESH_EVENT))
  assert.equal(calls.length, 1, `重取了 ${calls.length} 次`)
  app.unmount()
})

t('连续派发 → 每次都重取（不是只认第一下）', () => {
  const { calls, app } = mountSubscriber()
  window.dispatchEvent(new Event(FOREGROUND_REFRESH_EVENT))
  window.dispatchEvent(new Event(FOREGROUND_REFRESH_EVENT))
  assert.equal(calls.length, 2, `重取了 ${calls.length} 次`)
  app.unmount()
})

t('页面卸载后不再重取（别在看不见的页面上发请求）', () => {
  const { calls, app } = mountSubscriber()
  app.unmount()
  window.dispatchEvent(new Event(FOREGROUND_REFRESH_EVENT))
  assert.equal(calls.length, 0, `卸载后又重取了 ${calls.length} 次`)
})

// ---- 静默：这一刀不能亮 loading ----
// 表格的遮罩（z-index 2000）盖住整张表 —— 用户刚点下去的那一下正好落在遮罩上，
// 动作被吃掉，「点了没反应」。切回前台的顺手重取必须是静默的。
await ta('普通的一趟：亮 loading（遮罩照旧）', async () => {
  const { loading, run } = useLatestLoad('test/normal')
  let done
  const p = run(() => new Promise((r) => { done = r }))
  assert.equal(loading.value, true, '普通的一趟没亮 loading')
  done('x')
  await p
  assert.equal(loading.value, false, '跑完了没收掉 loading')
})

await ta('静默的一趟：不亮 loading（别拿遮罩挡用户的点击）', async () => {
  const { loading, run } = useLatestLoad('test/silent')
  let done
  const p = run(() => new Promise((r) => { done = r }), { silent: true })
  assert.equal(loading.value, false, '静默的一趟亮了 loading')
  done('x')
  await p
})

await ta('静默的一趟接在亮着的一趟后面：遮罩照样收掉', async () => {
  const { loading, run } = useLatestLoad('test/mixed')
  let doneOld
  run(() => new Promise((r) => { doneOld = r }))
  assert.equal(loading.value, true)
  let doneNew
  const p = run(() => new Promise((r) => { doneNew = r }), { silent: true })
  doneNew('x')
  await p
  assert.equal(loading.value, false, '遮罩卡住了')
  doneOld('x')
})

// ---- 壳层：这一刀不再重挂整页 ----
const MAIN_LAYOUT = read('../src/layouts/MainLayout.vue')

t('壳层派事件，而不是重挂整页', () => {
  assert.ok(MAIN_LAYOUT.includes('FOREGROUND_REFRESH_EVENT'), '壳层没派这个事件')
  assert.ok(MAIN_LAYOUT.includes('window.dispatchEvent(new CustomEvent(FOREGROUND_REFRESH_EVENT))'),
    '壳层不是用 dispatchEvent 派的')
})

t('「切回前台」这条路不再动 viewKey 的重挂计数', () => {
  // refreshReadOnlyRoute 这个函数里不该再有 refreshKey 自增（注释里提到它不算）
  const fn = MAIN_LAYOUT.slice(MAIN_LAYOUT.indexOf('function refreshReadOnlyRoute'))
  const body = fn.slice(0, fn.indexOf('\n}')).replace(/\/\/.*$/gm, '')
  assert.ok(!body.includes('refreshKey.value += 1'),
    '切回前台还在重挂整页 —— 用户点一下就被整页刷新吞掉')
})

t('「刷新当前页」按钮那条路仍然重挂（用户明确点的动作，该重挂）', () => {
  const fn = MAIN_LAYOUT.slice(MAIN_LAYOUT.indexOf('async function refreshView'))
  const body = fn.slice(0, fn.indexOf('\n}'))
  assert.ok(body.includes('refreshKey.value += 1'), '刷新当前页不再重挂了')
})

// ---- 五个只读页都订上了 ----
const PAGES = [
  ['../src/views/voucher/VoucherList.vue', '凭证列表'],
  ['../src/views/ledger/BalanceSheet.vue', '资产负债表'],
  ['../src/views/ledger/GeneralLedger.vue', '总账'],
  ['../src/views/system/AuditLog.vue', '审计日志'],
]
for (const [p, label] of PAGES) {
  t(`${label}：订了切回前台重取`, () => {
    const src = read(p)
    const at = src.indexOf('useForegroundRefresh(')
    assert.ok(at >= 0, '没订')
    // 订的动作要落在自己的取数上：直接传 load，或回调里调 load
    const call = src.slice(at, at + 300)
    assert.ok(call.includes('load'), '订的不是自己的 load')
    assert.ok(/load\(\{\s*silent:\s*true\s*\}\)/.test(call), '这一刀不是静默的（遮罩会吃掉用户的点击）')
  })
}

// ---- 明细账：不订这一刀（用户 2026-11-23）----
//
// 「明细账页面是高频使用页面，现在每一次进入都要刷新……我要求，这个页面不自动刷新，
//   单次查询的数据信息缓存到本地，只有变更筛选条件、或手动点击……刷新按钮时，
//   才向后端请求最新的数据」。
//
// 「切回前台就重取」对那一页就是「每次进页面都刷一遍」—— 正是要改掉的毛病。
// 它要最新数据就点顶栏那个刷新按钮（见 tests/detail_ledger_cache.test.mjs）。
t('明细账：不订「切回前台重取」', () => {
  const src = read('../src/views/ledger/DetailLedger.vue')
  assert.ok(!src.includes('useForegroundRefresh('), '明细账又订上切回前台重取了')
})

t('明细账：不在「切回前台重取」的白名单里', () => {
  const allow = MAIN_LAYOUT.match(/REFRESH_ON_RETURN_ROUTES = new Set\(\[([\s\S]*?)\]\)/)
  const names = [...allow[1].matchAll(/'([^']+)'/g)].map((m) => m[1])
  assert.ok(!names.includes('detail-ledger'),
    '明细账还在白名单里 —— 壳层会派事件，而它不该收')
})

// ---- 白名单与订阅不许漂 ----
//
// 壳层的白名单（MainLayout.REFRESH_ON_RETURN_ROUTES）决定「要不要派」，
// 页面自己的订阅决定「派来了接不接」。这是**两份清单**：白名单加了路由而
// 页面忘了订阅，结果是「切回前台不刷新」—— 不报错、不白屏，只是数据悄悄不新。
// 下面这条把两份清单绑在一起。
const ROUTER = read('../src/router/index.js')

/** 路由名 → 组件文件（相对 src/）。 */
const ROUTE_FILES = new Map(
  [...ROUTER.matchAll(/name: '([^']+)'[^}]*?import\('@\/([^']+\.vue)'/g)].map((m) => [m[1], m[2]])
)

t('白名单里的每个路由，那个页面都订了切回前台重取', () => {
  const allow = MAIN_LAYOUT.match(/REFRESH_ON_RETURN_ROUTES = new Set\(\[([\s\S]*?)\]\)/)
  assert.ok(allow, '找不到切回前台的白名单')
  const names = [...allow[1].matchAll(/'([^']+)'/g)].map((m) => m[1])
  assert.ok(names.length > 0, '白名单是空的')
  for (const name of names) {
    const file = ROUTE_FILES.get(name)
    assert.ok(file, `路由 ${name} 在 router/index.js 里找不到对应组件`)
    const src = read(`../src/${file}`)
    assert.ok(src.includes('useForegroundRefresh('), `${file}：白名单里有它，它却没订重取`)
  }
})

t('订了重取的页面都在白名单里（别有多余的页面在等一个不会来的事件）', () => {
  const allow = MAIN_LAYOUT.match(/REFRESH_ON_RETURN_ROUTES = new Set\(\[([\s\S]*?)\]\)/)
  const names = new Set([...allow[1].matchAll(/'([^']+)'/g)].map((m) => m[1]))
  for (const [name, file] of ROUTE_FILES) {
    const src = read(`../src/${file}`)
    if (!src.includes('useForegroundRefresh(')) continue
    assert.ok(names.has(name), `${file}（路由 ${name}）订了重取，但它不在白名单里（壳层不会派）`)
  }
})

console.log(`\n通过 ${pass} / 失败 ${fail}`)
process.exit(fail ? 1 : 0)