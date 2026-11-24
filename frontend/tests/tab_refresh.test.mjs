/**
 * 顶栏左侧的「刷新当前页」按钮（**线上那份源码**）。
 *
 * 用户 2026-10-23 点名：原来那两支「关闭上一页 / 关闭下一页」按钮去掉，
 * 换成一个刷新按钮。2026-11-21 又点名「去掉标签栏」——
 * 标签栏整条没了，刷新按钮搬到顶栏右侧，必须还在。
 *
 * 只看源码就下断言：它说的都是「界面上有没有这个东西」，
 * 真跑起来点一遍只能证明点得动，证明不了它没被换成一个别的控件。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const LAYOUT = fs.readFileSync(
  new URL('../src/layouts/MainLayout.vue', import.meta.url), 'utf8')

/** MainLayout 的**模板段**。「界面上有没有这个东西」只跟模板有关 ——
 *  注释里提到那两支按钮的名字是正常的（解释为什么去掉），不该被当成还在。 */
const LAYOUT_TPL = LAYOUT.slice(
  LAYOUT.indexOf('<template>'), LAYOUT.indexOf('</template>'))
/** 顶栏那一段。上面的 LAYOUT_TPL 在第一个 </template> 就被截断了（顶栏里
 *  还有账号菜单的 #dropdown 模板），定位顶栏得从整份源码上切。 */
const TOPBAR = LAYOUT.slice(
  LAYOUT.indexOf('<header class="topbar'), LAYOUT.indexOf('</header>'))

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', e.message); fail++ }
}

console.log('== 顶栏右侧：刷新当前页 ==')

t('有一支「刷新当前页」按钮，且在顶栏左侧、挨着折叠按钮', () => {
  assert.match(LAYOUT, /:title="refreshing \? '正在刷新' : '刷新当前页'"/)
  assert.match(LAYOUT, /@click="refreshView"/)
  // 住在顶栏，而且排在模块菜单之前（用户 2026-11-21：「按钮挪到左边，
  // 和收起按钮一起」）—— 挂到右边去就会和账套/期间那几个下拉抢位置
  assert.match(TOPBAR, /@click="refreshView"/)
  assert.match(TOPBAR, /@click="onHomeClick"/)
  assert.ok(TOPBAR.indexOf('@click="refreshView"') < TOPBAR.indexOf('<nav class="modules"'),
    '刷新按钮跑到了模块菜单右边')
})

t('标签栏与「关闭上一页 / 关闭下一页」按钮都不在了', () => {
  // 用户 2026-11-21：「去掉这个」。整条标签栏连样式一起拿走，
  // 不然模板删了、CSS 还留着，下次有人照着样式又摆回来。
  assert.doesNotMatch(LAYOUT_TPL, /class="tabbar/)
  assert.doesNotMatch(LAYOUT_TPL, /tb-tab/)
  assert.doesNotMatch(LAYOUT_TPL, /关闭上一页/)
  assert.doesNotMatch(LAYOUT_TPL, /关闭下一页/)
  // 连着处理它们的两个函数一起走 —— 留着没人调的死函数更难查
  assert.doesNotMatch(LAYOUT, /function closePrev\(/)
  assert.doesNotMatch(LAYOUT, /function closeNext\(/)
  assert.doesNotMatch(LAYOUT, /function closeTab\(/)
  assert.doesNotMatch(LAYOUT, /function onTabCommand\(/)
})

t('刷新是真的重挂当前页：viewKey 带上刷新计数', () => {
  // 只是调一次接口不算刷新 —— 页面得重新取数，而取数是在组件挂载时做的，
  // 所以要让 key 变一变、让当前页重挂。
  assert.match(LAYOUT, /refreshKey\.value \+= 1/)
  assert.match(LAYOUT, /\$\{scope\}-\$\{refreshKey\.value\}/)
  // 刷新前先后台校验账套/期间：顶栏的月份下拉是全局上下文
  assert.match(LAYOUT, /await store\.bootstrap\(\{ force: true \}\)/)
})

t('切回前台只重取只读页：编辑页里没保存的输入不能被扔掉', () => {
  // **重取，不是重挂**（2026-11-10 改）：以前这里是「整页重挂」——
  // 组件连同 DOM 一起销毁重建，表格先空后满，而用户刚点下去的那一下正好
  // 落在重挂里被吞掉（「点一下，整页刷新，动作没发生」）。
  // 现在只读页自己订了切回前台重取（见 tests/foreground_refresh.test.mjs），
  // 页面不重建；编辑页一律不订 —— 它们的输入不能被刷新冲掉。
  const allow = LAYOUT.match(/REFRESH_ON_RETURN_ROUTES = new Set\(\[([\s\S]*?)\]\)/)
  assert.ok(allow, '找不到切回前台的重取白名单')
  const names = [...allow[1].matchAll(/'([^']+)'/g)].map((m) => m[1]).sort()
  // **明细账不在名单里**（用户 2026-11-23）：那一页进页面用本地副本、
  // 不发请求，「切回前台就重取」等于把它变回每次进页面都刷一遍 ——
  // 正是用户点名要改掉的毛病。要最新数据就点顶栏那个刷新按钮。
  //
  // **数据看板在名单里**（2026-11-24）：那一屏是收支与利润的业务数，
  // 进页面就发请求，切回前台没道理让它留着旧数 —— 与「业务数据不许
  // 显示过期内容」那条一致。
  assert.deepEqual(names,
    ['audit', 'balance', 'dashboard', 'general-ledger', 'vouchers'])
  assert.match(LAYOUT, /addEventListener\('focus', onWindowFocus\)/)
  // 这个入口仍然只重取只读页（授权重取是附带的，不重挂任何页面）。
  assert.match(LAYOUT, /function onWindowFocus\(\) \{[\s\S]*?refreshReadOnlyRoute\(\)/)
  assert.match(LAYOUT, /addEventListener\('visibilitychange', onVisibilityChange\)/)
  assert.match(LAYOUT, /removeEventListener\('focus', onWindowFocus\)/)
  // 切页签回来 focus 与 visibilitychange 都会来一次：去重，别重取两遍
  assert.match(LAYOUT, /now - lastReturnRefresh < 1000/)
})

console.log('')
console.log(fail ? `通过 ${pass} / 失败 ${fail}` : `通过 ${pass} / 失败 0`)
process.exit(fail ? 1 : 0)
