/**
 * 年度结转的「科目改名二次确认」。
 *
 * 用户报的那件事：第二年对应科目的**科目名变了**，编码没变，但代表的内容不同。
 * 年度结转按**科目编码**把本年期末余额搬到下一年 —— 同一编码在新年度可能是
 * 完全不同的科目，于是那笔钱会挂到「同名不同义」的新科目上，而且**全程不报错**
 * （借贷仍然平衡、期初连续性也过，系统自检一个都查不出来）。
 *
 * 所以这里要求**用户二次确认**：后端先把差异清单退回来，人看过、点了确认，
 * 再带着这份清单提一次。
 *
 * 这些断言读的是**真实源码** —— 页面行为（确认后重提、取消不报错）由浏览器
 * 探针守着，这里守住的是「结构别被改没了」。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PANEL = fs.readFileSync(
  new URL('../src/views/period/PeriodPanel.vue', import.meta.url), 'utf8')
const API = fs.readFileSync(
  new URL('../src/api/book.js', import.meta.url), 'utf8')
const DIALOG = fs.readFileSync(
  new URL('../src/components/SubjectChangeDialog.vue', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

console.log('== api 层：确认过的科目编码要带得回去 ==')

t('yearEnd 接受「已确认的科目编码」并按契约发出去', () => {
  assert.ok(/export const yearEnd = \(id, fromYear, newYear, confirmedCodes = \[\]\)/.test(API),
    'yearEnd 没有接收 confirmedCodes')
  assert.ok(/confirmed_subject_codes: confirmedCodes \|\| \[\]/.test(API),
    'yearEnd 没有把 confirmed_subject_codes 发出去')
})

t('api 层的字段名与后端一致', () => {
  assert.ok(/confirmed_subject_codes/.test(API), 'api 层没有 confirmed_subject_codes')
})

console.log('== 页面：遇到「要确认」弹差异清单，确认后带清单重提 ==')

t('页面挂了「科目改名」的确认弹窗', () => {
  assert.ok(/SubjectChangeDialog/.test(PANEL), '页面没有用 SubjectChangeDialog')
  assert.ok(/import SubjectChangeDialog from '\@\/components\/SubjectChangeDialog\.vue'/.test(PANEL),
    'SubjectChangeDialog 没有被引进来')
})

t('遇到 requires_confirmation 时弹清单，而不是直接报错', () => {
  assert.ok(/requires_confirmation/.test(PANEL), '页面没有认 requires_confirmation')
  assert.ok(/askSubjectChanges/.test(PANEL), '页面没有摆差异清单的那一步')
})

t('确认之后把清单里的「编码 + 新名字」原样带回去重提', () => {
  // 确认键是 **(编码, 新名字)**（审查 F77）：只带编码时，同一编码在两次
  // 点击之间被再改成第三个名字，旧确认照样有效 —— 钱会搬到用户没看过的
  // 科目上，而借贷仍然平、系统自检不报错。
  assert.ok(PANEL.includes("codes = (data.subject_changes || []).map(c => `${c.code}\\t${c.new_name || ''}`)"),
    '确认之后没有把清单里的「编码 + 新名字」收集起来')
  assert.ok(/api\.yearEnd\(bookId, from, from \+ 1, codes\)/.test(PANEL),
    '重提时没有把确认清单与发起账套带回去')
})

t('确认可以再问一轮（清单变了就重新问，而不是拿旧确认无限重试）', () => {
  assert.ok(/for \(let round = 0; round < 3; round\+\+\)/.test(PANEL),
    '没有「再问一轮」的循环 —— 清单变了就放行新差异了')
})

t('用户在差异清单上点取消 = 不是错误，不弹红字', () => {
  assert.ok(/if \(!await askSubjectChanges\(data\)\) return null/.test(PANEL),
    '取消没有被当成「不是错误」')
  assert.ok(/if \(!r\) return/.test(PANEL),
    '外层没把 null 当成「用户取消了」')
})

t('年度结转从确认到重提都固定发起时的账套', () => {
  assert.ok(/async function submitYearEnd\(from, bookId = store\.bookId\)/.test(PANEL),
    '结转重提没有固定发起账套')
  assert.ok(/if \(!alive \|\| store\.bookId !== bookId\) return null/.test(PANEL),
    '确认框打开期间换账套后仍会继续重提')
  assert.ok(/const r = await submitYearEnd\(from, bookId\)/.test(PANEL),
    '年度结转入口没有把发起账套交给重提函数')
})

t('年度结转成功后的刷新只在原账套原年度继续', () => {
  assert.ok(/年度结转已完成，但页面刷新失败；请刷新后再查看新年度/.test(PANEL),
    '服务端已结转成功、仅刷新失败时仍会被外层 catch 说成「年度结转失败」')
  assert.ok(/const sameContext = \(\) => store\.bookId === bookId && store\.currentYear === from/.test(PANEL),
    '年度结转没有固定发起年度')
  assert.ok(/await store\.loadBooks\(\)[\s\S]{0,220}if \(!sameContext\(\)\) return[\s\S]{0,220}await store\.loadPeriods\(\)[\s\S]{0,220}if \(!sameContext\(\)\) return[\s\S]{0,160}store\.setYear\(r\.new_year\)/.test(PANEL),
    '切换账套/年度后仍把旧账套的新年度写到当前页面')
})

console.log('== 弹窗：并排摆出新旧科目名与要搬的钱 ==')

t('弹窗摆的是并排对照（新旧两个名字 + 金额）', () => {
  assert.ok(/old_name/.test(DIALOG), '弹窗没有摆原科目名')
  assert.ok(/new_name/.test(DIALOG), '弹窗没有摆新科目名')
  assert.ok(/c\.amount/.test(DIALOG), '弹窗没有摆要搬的金额')
  assert.ok(/c\.direction/.test(DIALOG), '弹窗没有摆余额所在的方（借/贷）')
})

t('弹窗说清了「按编码搬」这件事与「不报错」的后果', () => {
  assert.ok(/科目编码/.test(DIALOG), '弹窗没说清结转是按科目编码对应的')
  assert.ok(/不会报错/.test(DIALOG), '弹窗没说清「不会报错」这件事')
  assert.ok(/确认结转/.test(DIALOG), '弹窗的确认按钮没写明做什么')
})

t('金额按字符串排版，不转 Number（精度不能在这儿再掉一次）', () => {
  assert.ok(/function money\(v\) \{\s*return reportNumber\(v\)\s*\}/.test(DIALOG),
    '金额没有原样走 reportNumber')
  // 去掉注释再查浮点转换 —— 注释里出现「Number」这几个字是正常的
  // （说得正是「不转 Number」），拿全文查会误报。
  const code = DIALOG.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')
  assert.ok(!/(?<![A-Za-z])Number\(|parseFloat|toFixed|Math\./.test(code),
    '金额被转成了浮点 —— 大额（999999999999999999.99）会失真')
})

console.log(`\n${pass} passed, ${fail} failed`)
if (fail) process.exit(1)
