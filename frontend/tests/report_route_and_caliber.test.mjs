/**
 * 报表页两处前端协议（审计 F63 / F07）—— 源码级回归。
 *
 * 这两条都是「后端/路由已经对了，页面没接上」的缺陷，行为测试要跑整页
 * 成本太高，所以沿用仓内既有的源码级写法：把**线上那份源码**读出来，
 * 钉住关键判据与顺序。
 *
 * ① F63 地址栏/标签指向另一张报表时，页面必须跟着换（以前同一个路由
 *    router-view 不重挂，页面还显示原来那张，打印与写操作跟着错的表走）。
 * ② F07 改列口径被后端拒绝时，必须把原因摆到人眼前并保持原口径
 *    （不能悄悄弹个红字就走，那会让人以为改成功了）。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/report/ReportView.vue', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

/** 从 `function name(` 起截到函数体闭合（够用的花括号配平，跳过字符串）。 */
function grabFn(name, src) {
  const m = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(src)
  assert.ok(m, `源码里找不到 function ${name}(`)
  let i = src.indexOf('{', src.indexOf('(', m.index))
  assert.ok(i !== -1, `${name} 没有函数体`)
  let depth = 0, quote = null
  for (let k = i; k < src.length; k++) {
    const c = src[k]
    if (quote) {
      if (c === '\\') { k++; continue }
      if (c === quote) quote = null
      continue
    }
    if (c === "'" || c === '"' || c === '`') { quote = c; continue }
    if (c === '{') depth++
    else if (c === '}') { depth--; if (depth === 0) return src.slice(m.index, k + 1) }
  }
  throw new Error(`${name} 的函数体没配平`)
}

console.log('== F63 报表页跟路由参数走 ==')

const WATCH = /watch\(\(\) => route\.params\.templateId,[\s\S]*?\n\}\)/.exec(SRC)
t('有监听 route.params.templateId 的 watch', () => {
  assert.ok(WATCH, 'ReportView.vue 里没有 route.params.templateId 的 watch')
})
t('只有 id 真的变了才重载（防自己触发的重载循环）', () => {
  assert.ok(WATCH, 'watch 不存在')
  assert.match(WATCH[0], /Number\(id \|\| 0\)/)
  assert.match(WATCH[0], /if \(n === templateId\.value\) return/)
  assert.doesNotMatch(WATCH[0], /router\.replace/, 'watch 里改路由会形成重载循环')
})
t('切换模板时清掉脏公式并重新取数', () => {
  assert.ok(WATCH, 'watch 不存在')
  assert.match(WATCH[0], /dirtyKeysReset\(\)/)
  assert.match(WATCH[0], /load\(\)/)
})
t('load() 仍走 useLatestLoad 守卫（旧响应不许覆盖新模板）', () => {
  const load = grabFn('load', SRC)
  assert.match(load, /await run\(/)
  assert.match(load, /isStale\(res\)/)
})

console.log('== F07 改列口径失败要说清原因 ==')

const CHANGE = grabFn('changeColKind', SRC)
t('后端拒绝时走 catch 并弹窗说明，而不是抛成未处理拒绝', () => {
  assert.match(CHANGE, /try \{/)
  assert.match(CHANGE, /catch \(e\)/)
  assert.match(CHANGE, /ElMessageBox\.alert/)
  assert.match(CHANGE, /e\?\.response\?\.data\?\.detail/)
})
t('失败时不改本地 col.kind（界面保持原口径）', () => {
  const failPath = CHANGE.slice(CHANGE.indexOf('catch (e)'))
  assert.ok(failPath.includes('return'), 'catch 分支没有 return，会继续改 col.kind')
  const beforeReturn = failPath.slice(0, failPath.indexOf('return'))
  assert.doesNotMatch(beforeReturn, /col\.kind\s*=/,
    'catch 分支在 return 之前改了 col.kind')
})
t('saveAll 把后端的整批拒绝原因摆到人眼前', () => {
  const save = grabFn('saveAll', SRC)
  assert.match(save, /e\?\.response\?\.data\?\.detail/)
  assert.match(save, /ElMessageBox\.alert/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  report_route_and_caliber: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
