/**
 * 明细账页不许留下「僵尸实例」。
 *
 * ## 生产实测（2026-12-10，acct.xins.live）
 *
 * 用户报「有时候莫名其妙弹『会计期间不存在』」。后端留痕（api.err.log）：
 *
 *   18:00:21  场景="GET /api/books/30/ledger/detail"  说明=会计期间不存在
 *   nginx: GET /api/books/30/ledger/detail
 *            ?subject_id=35311&from_period_id=965&period_id=965&...
 *
 * 18:00—19:21 这么 32 次（nginx 口径），全是 `ledger/detail` 这一个接口；
 * 账套 29 也中过一次（同样带着 965）。
 *
 * ## 根因：**卸载之后才挂上的 window 监听**
 *
 * 明细账的 `onMounted` 是 **async** 的，而三个 `window.addEventListener`
 * 原来挂在**最后两个 await 之后**：
 *
 *   onMounted(async () => {
 *     ...
 *     await loadSubjects()
 *     ...
 *     await ensureData()
 *     window.addEventListener(FOREGROUND_REFRESH_EVENT, onDataChanged)  ← 挂在这儿
 *   })
 *
 * Vue **不等** async 的 onMounted（它返回的 promise 没人管）。
 * 组件在这两个 await 期间被卸载（切账套 → viewKey 变 → 整页重挂；
 * 切走明细账页；刷新），onUnmounted 早就跑过 ——
 * 后面这段代码**照样往下跑**，监听就挂到了一个**已经没了的组件**上，
 * 而且**永远摘不掉**（removeEventListener 不会再跑第二次）。
 *
 * 这个僵尸实例每 30 秒被版本轮询（useDataVersionWatch）叫醒一次：
 *   - `store.bookId` 是**当前**账套（30）→ 请求打到账套 30；
 *   - 科目树被 onExternalChange 重拉成**当前账套**的 → 科目 id 是账套 30 的；
 *   - 期间 id 是它自己**攥着的上一个账套的 965**（watch 随卸载销毁，没人再校正）。
 * → 后端按 book_id 一查就不是这本账的期间 → 404「会计期间不存在」。
 *
 * ## 三半都要钉住
 *
 *   1. **监听同步挂**：onMounted 一进来就挂，onUnmounted 才一定摘得掉。
 *   2. **卸载即判死**：`alive` 标志，await 之后与发请求之前都要看。
 *   3. **发请求前查归属**：起止期间必须属于当前账套（期间的属性是账套）。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const SRC = path.join(ROOT, 'src')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

/** 把注释与字符串挖成空格（长度不变）—— 扫代码时它们当空白看。 */
function blankOut(src) {
  const out = src.split('')
  let i = 0
  while (i < src.length) {
    const c = src[i]
    if (c === '/' && src[i + 1] === '/') {
      while (i < src.length && src[i] !== '\n') { out[i] = ' '; i++ }
      continue
    }
    if (c === '/' && src[i + 1] === '*') {
      while (i < src.length && !(src[i] === '*' && src[i + 1] === '/')) {
        if (src[i] !== '\n') out[i] = ' '
        i++
      }
      out[i] = ' '; out[i + 1] = ' '; i += 2
      continue
    }
    if (c === '"' || c === "'" || c === '`') {
      const quote = c
      out[i] = ' '; i++
      while (i < src.length) {
        if (src[i] === '\\') { out[i] = ' '; out[i + 1] = ' '; i += 2; continue }
        if (src[i] === quote) { out[i] = ' '; i++; break }
        if (src[i] !== '\n') out[i] = ' '
        i++
      }
      continue
    }
    i++
  }
  return out.join('')
}

/** 配平的括号：从 openIdx（开括号）找到**同一种**括号的闭括号。 */
function matchBracket(src, openIdx) {
  const open = src[openIdx]
  const close = open === '(' ? ')' : open === '{' ? '}' : ']'
  let depth = 0
  for (let i = openIdx; i < src.length; i++) {
    if (src[i] === open) depth++
    else if (src[i] === close) {
      depth--
      if (depth === 0) return i
    }
  }
  return -1
}

/**
 * 一个 `onMounted(...)` 的函数体里，**顶层**（不在更深的括号里）出现的
 * `await` 与 `addEventListener` 的相对位置。
 *
 * 顶层才算数：写在某个回调里的监听（比如 `setTimeout` 里的）是另一回事，
 * 挂在 onMounted 自己的语句里的才是「这一页的监听」。
 */
function onMountedListenerOrder(src) {
  const code = blankOut(src)
  const found = []
  const re = /onMounted\s*\(/g
  let m
  while ((m = re.exec(code))) {
    const parenOpen = m.index + m[0].length - 1
    const parenClose = matchBracket(code, parenOpen)
    if (parenClose < 0) continue
    // 箭头函数 ``async () => { ... }``：函数体的大括号在**闭括号之前**。
    // 写成 ``onMounted(function () { ... })`` 的话，函数体紧跟开括号。
    const arrow = code.indexOf('=>', parenOpen)
    const braceOpen = (arrow >= 0 && arrow < parenClose)
      ? code.indexOf('{', arrow)
      : code.indexOf('{', parenOpen)
    if (braceOpen < 0) continue
    const braceClose = matchBracket(code, braceOpen)
    if (braceClose < 0) continue
    // 顶层语句：深度为 0（相对函数体的花括号）
    let depth = 0
    let firstAwait = -1
    let firstListener = -1
    for (let i = braceOpen + 1; i < braceClose; i++) {
      const c = code[i]
      if (c === '(' || c === '{' || c === '[') depth++
      else if (c === ')' || c === '}' || c === ']') depth--
      else if (depth === 0) {
        if (firstAwait < 0 && code.startsWith('await', i) && !/[\w$]/.test(code[i - 1] || '')) {
          firstAwait = i
        }
        if (firstListener < 0 && code.startsWith('addEventListener', i)) firstListener = i
      }
    }
    found.push({ firstAwait, firstListener })
    re.lastIndex = braceClose
  }
  return found
}

/** 递归列出源码目录下的 .vue 文件。 */
function vueFiles(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = path.join(dir, e.name)
    if (e.isDirectory()) return vueFiles(p)
    return e.name.endsWith('.vue') ? [p] : []
  })
}

const DETAIL = fs.readFileSync(path.join(SRC, 'views/ledger/DetailLedger.vue'), 'utf8')
const DETAIL_CODE = blankOut(DETAIL)

console.log('== 一、监听不许挂在 await 之后（僵尸实例的由来） ==')

t('明细账：三个 window 监听都在第一个 await 之前挂上', () => {
  const blocks = onMountedListenerOrder(DETAIL)
  const asyncBlock = blocks.find((b) => b.firstAwait >= 0)
  assert.ok(asyncBlock, '明细账的 onMounted 里没有 await —— 那这条就没意义了')
  assert.ok(asyncBlock.firstListener >= 0, '明细账的 onMounted 里没找到 addEventListener')
  assert.ok(asyncBlock.firstListener < asyncBlock.firstAwait,
    '明细账把 window 监听挂在 await 之后 —— 组件在这期间被卸载就摘不掉了')
})

t('全站扫描：没有别的页面在 await 之后才挂 window 监听', () => {
  const bad = []
  for (const file of vueFiles(SRC)) {
    const src = fs.readFileSync(file, 'utf8')
    for (const b of onMountedListenerOrder(src)) {
      if (b.firstAwait >= 0 && b.firstListener > b.firstAwait) {
        bad.push(path.relative(ROOT, file))
      }
    }
  }
  assert.deepEqual(bad, [],
    '这些页面在 await 之后才挂监听，卸载后就成了摘不掉的僵尸：' + bad.join('、'))
})

console.log('== 二、卸载即判死 ==')

t('onUnmounted 里把 alive 置为 false', () => {
  const m = /onUnmounted\s*\(\s*\(\s*\)\s*=>\s*\{/.exec(DETAIL_CODE)
  assert.ok(m, '找不到 onUnmounted')
  const braceOpen = DETAIL_CODE.indexOf('{', m.index)
  const braceClose = matchBracket(DETAIL_CODE, braceOpen)
  const body = DETAIL_CODE.slice(braceOpen, braceClose + 1)
  assert.ok(/alive\s*=\s*false/.test(body),
    '卸载时没判死 —— onMounted 的 await 那一段还会往下跑')
})

t('load() 发请求前先看 alive', () => {
  const i = DETAIL_CODE.indexOf('async function load(')
  assert.ok(i >= 0, '找不到 load()')
  const braceOpen = DETAIL_CODE.indexOf('{', i)
  const braceClose = matchBracket(DETAIL_CODE, braceOpen)
  const body = DETAIL_CODE.slice(braceOpen, braceClose + 1)
  const guard = body.indexOf('if (!alive) return')
  const req = body.indexOf('api.detail(')
  assert.ok(guard >= 0, 'load() 没看 alive —— 僵尸实例照样发请求')
  assert.ok(req > guard, 'alive 那道闸得在发请求之前')
})

t('onMounted 的 await 之后要判一次 alive', () => {
  const blocks = onMountedListenerOrder(DETAIL)
  const asyncBlock = blocks.find((b) => b.firstAwait >= 0)
  assert.ok(asyncBlock, '明细账的 onMounted 里没有 await')
  assert.ok(/if \(!alive\) return/.test(DETAIL_CODE),
    'onMounted 的 await 之后没判活 —— 卸载后仍在复原条件、写 URL')
})

console.log('== 三、发请求前查期间归属（纵深防御） ==')

t('load() 里查起止期间是不是当前账套的', () => {
  const i = DETAIL_CODE.indexOf('async function load(')
  const braceOpen = DETAIL_CODE.indexOf('{', i)
  const braceClose = matchBracket(DETAIL_CODE, braceOpen)
  const body = DETAIL_CODE.slice(braceOpen, braceClose + 1)
  const guard = body.indexOf('periodBelongsToBook(')
  const req = body.indexOf('api.detail(')
  assert.ok(guard >= 0, 'load() 没查期间归属 —— 陈年的 id 会被送出去')
  assert.ok(req > guard, '归属那道闸得在发请求之前')
})

t('periodBelongsToBook 拿的是 store 手上那批期间（当前账套的）', () => {
  const m = /function periodBelongsToBook\s*\(/.exec(DETAIL_CODE)
  assert.ok(m, '找不到 periodBelongsToBook')
  const braceOpen = DETAIL_CODE.indexOf('{', m.index)
  const braceClose = matchBracket(DETAIL_CODE, braceOpen)
  const body = DETAIL_CODE.slice(braceOpen, braceClose + 1)
  assert.ok(/store\.periods\.some/.test(body),
    '判归属要拿 store 手上那批期间（periodsReady 为真时它就是当前账套的）')
})

console.log(`\n通过 ${pass} / 失败 ${fail}`)
if (fail) process.exit(1)
