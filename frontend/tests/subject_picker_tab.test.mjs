/**
 * 科目面板的**分类页签**（资产/负债/权益…）在开面板时的初始状态。
 *
 * 用户报的现象（2026-11-03）：「第一行选了『负债』分类，点『增加凭证』接着记下一张，
 * 第一行还留在『负债』分类，而不是初始化成默认的『全部』」。
 *
 * 根因：点「增加凭证」跳的是同一条路由记录（voucher-new，只是 query 变了），
 * 组件**不重挂**；分录行又按**下标**做 key，所以第一行那个 SubjectPicker
 * 还是同一个实例 —— 它身上的页签状态（`tab`）就这么带到了下一张。
 *
 * 规矩：**面板每次打开都从「全部」起步**。
 * 页签留着还有第二个坏处：搜的时候只搜**当前这一类**（可见行从页签下的一级目录起走），
 * 带着上一张的页签去下一张里敲别的类的编码，搜不着 —— 面板上写着「没有找到匹配的科目」。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PICKER = fs.readFileSync(
  new URL('../src/components/SubjectPicker.vue', import.meta.url), 'utf8')

/** 抠出 `function openPanel(…) { … }` 的整段源码（按大括号配平）。 */
function grabFn(name) {
  const at = PICKER.indexOf(`function ${name}(`)
  assert.ok(at !== -1, `源码里找不到 function ${name}(`)
  // 形参里也有花括号（`{ reset = true } = {}`），先找到**形参结束**的那个 ')'
  let paren = 0, j = PICKER.indexOf('(', at)
  for (; j < PICKER.length; j++) {
    if (PICKER[j] === '(') paren++
    else if (PICKER[j] === ')') { paren--; if (paren === 0) break }
  }
  let depth = 0
  for (j = PICKER.indexOf('{', j); j < PICKER.length; j++) {
    if (PICKER[j] === '{') depth++
    else if (PICKER[j] === '}') { depth--; if (depth === 0) break }
  }
  return PICKER.slice(at, j + 1)
}

test('开面板时分类页签回到「全部」', () => {
  const src = grabFn('openPanel')
  assert.match(src, /tab\.value = 'all'/,
    '开面板时没有把分类页签复位到「全部」')
})

test('复位只发生在「面板原来收着」的那一趟，且在收面板之前', () => {
  const src = grabFn('openPanel')
  const guard = src.indexOf('if (!open.value && reset)')
  const reset = src.indexOf("tab.value = 'all'")
  const open = src.indexOf('open.value = true')
  assert.ok(guard !== -1 && reset !== -1 && open !== -1, 'openPanel 的结构变了')
  assert.ok(guard < reset, '复位跑到了「面板已经开着」那一支里 —— 会把人刚翻好的页签抽走')
  assert.ok(reset < open, '复位跑在面板打开之后 —— 画出来还是旧页签')
})

test('这一格的科目被清空时（换凭证/重置），页签当场回到「全部」', () => {
  // 面板正开着的时候换凭证，那一下「开面板复位」够不着 —— 靠科目清空这一下复位。
  assert.match(PICKER,
    /watch\(\(\) => props\.modelValue, \(v\) => \{ if \(v == null\) tab\.value = 'all' \}\)/,
    '科目被清空时没有把分类页签复位到「全部」')
})

test('页签本身还是那个可点的分类（没被改成别的写法）', () => {
  assert.match(PICKER, /const tab = ref\('all'\)/, '页签的初值不是「全部」')
  assert.match(PICKER, /@click="tab = t\.key"/, '分类页签点不动了')
})
