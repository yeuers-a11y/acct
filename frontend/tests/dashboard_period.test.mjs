/**
 * 工作台跟着**顶栏的月份**走。
 *
 * 用户 2026-11-24 两次提同一件事：选 3 月就该看 3 月的同比环比，
 * 「不然我就只能看到最后一个结账月份的」。改完之后最容易回退的一步是
 * 请求里不带 `period` —— 页面照样能打开、数照样「看着对」，
 * 只是永远停在最后那个有凭证的月份。所以这条钉在源码上。
 *
 * 另两类也是**看着对、其实错**的：
 * - 「截至」写的是选中月，而选中月没参与计算（11 月没凭证时）；
 * - 构成字幕不写区间，读者只能猜它是本月还是全年。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const VIEW = fileURLToPath(
  new URL('../src/views/dashboard/DashboardView.vue', import.meta.url))
const src = fs.readFileSync(VIEW, 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

t('请求里带上顶栏选中的月份', () => {
  // 入口先固定 period 再组装参数（在途切月核对要用同一份快照）
  assert.match(src, /const period = periodCode\.value/, '入口没有固定月份快照')
  assert.match(src, /period \} : \{\}/, '请求没带 period，工作台会一直停在最后有凭证的那个月')
  assert.match(src, /store\.currentPeriod\?\.code/, 'period 应取自顶栏当前期间')
})

t('顶栏换月要触发重取', () => {
  assert.match(src, /watch\(\(\) => store\.periodId, \(\) => load\(\)\)/, '换月没有重新取数')
})

t('「截至」用实际覆盖到的月份，不用选中月', () => {
  // 11 月没有凭证时累计只到 10 月，写「截至 2026-11」就是替它把话说满了
  assert.match(src, /kpi\?\.ytd\?\.through/, '「截至」应当用 ytd.through')
  assert.doesNotMatch(src, /截至 \{\{ kpi\?\.period \}\}/, '「截至」又写回选中月了')
})

t('构成字幕边上写明区间', () => {
  assert.match(src, /data\.breakdown_period/, '收入/费用构成没写区间')
})

t('本期没已记账凭证时显示「—」，不给一个 0 的环比', () => {
  assert.match(src, /kpi\?\.has_vouchers \? amt\(/, '没有凭证的月份应当显示「—」')
  // 只认已记账：录了还没记账的凭证也走这里，不能简写成「无凭证」。
  assert.match(src, /无已记账凭证/, '应当标出「无已记账凭证」')
})

t('累计同比被抑制时，原因写在卡片上', () => {
  // 接口的 notes 页面不渲染：只写在 notes 里等于没写。
  assert.match(src, /kpi\?\.ytd\?\.yoy_gap/, '缺同月数对照时，卡片上没写为什么没有同比')
})

t('迷你柱图注一律说「1 月起」', () => {
  // 首年从启用月起，缺的月份利润按 0 计；起月要是跟着首年走，
  // 后面各年的 1、2 月就被永久剔掉了。
  assert.ok(src.includes('年各年 1-${to} 月利润'), '图注没写「1 月起」')
  assert.doesNotMatch(src, /years_net_from/, '图注还在用各年共同的起月')
})

t('环比要写出基期是哪个月', () => {
  assert.match(src, /环比 \{\{ cnPeriod\(kpi\.mom\.prev_period\) \}\}/, '只说幅度不说跟哪个月比，读者没法核对')
})

t('期间在页面上按中文年月说', () => {
  // 后端传的是 ISO 期间号，页面上写成「2026年10月」——
  // 同一屏里「截至 2026-10」与「2026年1-10月」并排会读成两个期间。
  assert.match(src, /import \{ cnPeriod, reportNumber \} from '@\/utils\/format'/, '没有用共享的年月助手')
  // 图表浮层同样要写年月：数据表写「2026年10月」、浮层写「2026-10」，
  // 一屏里两种写法读起来像两个期间。
  for (const f of ['TrendChart.vue', 'NetBars.vue']) {
    const comp = fs.readFileSync(fileURLToPath(
      new URL(`../src/components/dashboard/${f}`, import.meta.url)), 'utf8')
    assert.match(comp, /cnPeriod\(hover\.period\)/, `${f} 浮层里的期间还是 ISO 写法`)
  }
  assert.match(src, /cnPeriod\(data\.balance\.period\)/, '资产负债的期末还是 ISO 写法')
  assert.match(src, /cnPeriod\(kpi\?\.period\)/, '本期卡片的期间还是 ISO 写法')
})

console.log(`\n${pass} passed, ${fail} failed`)
process.exit(fail ? 1 : 0)
