/**
 * 导航的**分类**（2026-11-21 用户提的：顶栏那排模块按钮要分类，
 * 侧栏要摆**全的分类菜单**，别只列当前模块那几项 —— 原来侧栏太空旷）。
 *
 * 三条判据，缺一条这套分类就会悄悄散架：
 *   1. 每个模块都归到某个分类里 —— 漏写 `group` 的模块不许凭空消失；
 *   2. 侧栏那棵树里，一个模块都不许少；
 *   3. 模板真的渲染了那棵树（从**源码**里看，不是写个等价物糊弄过去）。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { source } from './plugin_test_support.mjs'

const { NAV, NAV_GROUPS, navTree, visibleNav } = await source('/src/router/nav.js')
const LAYOUT = fs.readFileSync(new URL('../src/layouts/MainLayout.vue', import.meta.url), 'utf8')

test('每个模块都归到一个分类里', () => {
  const keys = new Set(NAV_GROUPS.map((g) => g.key))
  assert.ok(NAV_GROUPS.length >= 2, '分类只有一个，等于没分')
  assert.equal(keys.size, NAV_GROUPS.length, '分类 key 重复了')
  for (const g of NAV_GROUPS) assert.ok(g.title, '分类没有标题，侧栏会空一段')
  for (const m of NAV) {
    assert.ok(keys.has(m.group), `${m.key} 没归类（group=${m.group}）`)
  }
})

test('侧栏那棵树里，一个模块都不少', () => {
  const nav = visibleNav(true)
  const inTree = navTree(nav).flatMap((g) => g.modules.map((m) => m.key))
  assert.deepEqual(inTree, nav.map((m) => m.key), '树里的模块跟可见模块对不上')
})

test('没归类的模块归到「其他」，不许消失', () => {
  const tree = navTree([
    { key: 'x', title: 'X' },
    { key: 'y', title: 'Y', group: 'daily' },
  ])
  assert.deepEqual(tree.flatMap((g) => g.modules.map((m) => m.key)).sort(), ['x', 'y'])
  assert.ok(tree.some((g) => g.modules.some((m) => m.key === 'x')),
    '漏写 group 的模块从侧栏里不见了 —— 那是最难查的那种坏')
})

test('分类是分段的：日常账务里既有凭证处理也有账簿报表', () => {
  const daily = navTree(visibleNav(true)).find((g) => g.key === 'daily')
  assert.ok(daily, '没有「日常账务」这一段')
  assert.deepEqual(daily.modules.map((m) => m.key), ['voucher', 'ledger'])
})

test('侧栏摆的是全部分类，不是只有当前模块那几项', () => {
  assert.ok(LAYOUT.includes('v-for="g in navGroups"'), '侧栏没按分类分段渲染')
  assert.ok(LAYOUT.includes('v-for="m in g.modules"'), '侧栏没渲染各模块')
  assert.ok(LAYOUT.includes('v-for="it in m.items"'), '侧栏没渲染各模块的菜单项')
})

test('顶栏按分类断开：模块之间插一根分隔线', () => {
  assert.ok(LAYOUT.includes('m.sep'), '顶栏没有分类分隔线')
  assert.ok(LAYOUT.includes('class="module-sep"'), '顶栏分隔线没有 class')
})

test('顶栏与侧栏用的是同一份分类（不是各写各的）', () => {
  assert.ok(LAYOUT.includes('navTree(nav.value)'), '侧栏的树不是从 navTree 出来的')
  assert.ok(LAYOUT.includes('navGroups.value'), '顶栏没跟着侧栏那份分类走')
})
