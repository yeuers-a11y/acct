/**
 * 焦点环护栏：整个项目不许出现焦点环。
 *
 * ## 为什么
 *
 * 2026-11-25 用户明确要求：「不要焦点环，整个项目不要出现焦点环」。
 *
 * 那天之前，全局给 `:focus-visible` 套了一层「内白外蓝」的双层环。
 * 它落在 Element 的**内层 `<input>`** 上，而输入框外壳自己还有一圈
 * 聚焦边框 —— 两者圆角还不一样（4px vs 6px），叠出来就是登录页那个
 * 密码框的样子：**两个对不上的蓝框套在一起**，像渲染坏了。
 *
 * 「整个项目不许出现」这种话，光靠人记不住 —— 半年后写一个
 * `:focus-visible` 的 outline 就回来了。所以写成测试。
 *
 * ## 判据
 *
 * 选择器里带焦点伪类（`:focus` / `:focus-visible` / `:focus-within`）
 * 的规则，其声明里**不许**出现非 `none` 的 `outline` 或 `box-shadow`。
 *
 * 「聚焦状态用边框变色表达」是允许的 —— 那是状态，不是环。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const SRC = fileURLToPath(new URL('../src/', import.meta.url))

function sourceFiles(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const file = path.join(dir, entry.name)
    if (entry.isDirectory()) return sourceFiles(file)
    return /\.(vue|css)$/.test(entry.name) ? [file] : []
  })
}

/** 把 .vue 里的 <style> 段抠出来（模板与脚本里也可能写着 outline，不算样式）。 */
function styleBlocks(text) {
  const out = []
  const re = /<style[^>]*>([\s\S]*?)<\/style>/g
  let m
  while ((m = re.exec(text))) out.push(m[1])
  return out
}

/**
 * 拆出「选择器 → 声明体」。
 *
 * `@media` 里还套着规则，所以遇到 @ 开头就往里再拆一层。
 * 拆不干净不要紧 —— 判据只需要知道选择器里有没有焦点伪类。
 */
function collectRules(css) {
  const out = []
  let i = 0
  while (i < css.length) {
    const open = css.indexOf('{', i)
    if (open < 0) break
    const sel = css.slice(i, open).trim()
    let depth = 1
    let j = open + 1
    while (j < css.length && depth > 0) {
      if (css[j] === '{') depth += 1
      else if (css[j] === '}') depth -= 1
      j += 1
    }
    const body = css.slice(open + 1, j - 1)
    if (sel.startsWith('@')) out.push(...collectRules(body))
    else out.push({ sel, body })
    i = j
  }
  return out
}

/** 声明里有没有「不是 none 的 outline / box-shadow」。 */
function ringDeclarations(body) {
  const hits = []
  for (const m of body.matchAll(/(outline|box-shadow)\s*:\s*([^;}]+)/g)) {
    const value = m[2].trim()
    if (value === 'none' || value === '0') continue
    hits.push(`${m[1]}: ${value}`)
  }
  return hits
}

test('任何选择器都不许在聚焦时画环', () => {
  const offenders = []
  for (const file of sourceFiles(SRC)) {
    const rel = path.relative(SRC, file)
    const text = fs.readFileSync(file, 'utf8')
    const blocks = file.endsWith('.vue') ? styleBlocks(text) : [text]
    for (const block of blocks) {
      for (const { sel, body } of collectRules(block)) {
        // 只看选择器里**自己**带焦点伪类的规则：
        // `.a:hover` 里带 focus 词只是巧合，不算。
        if (!/:focus(?:-visible|-within)?\b/.test(sel)) continue
        const hits = ringDeclarations(body)
        if (hits.length) offenders.push(`${rel}  ${sel.trim()}  →  ${hits.join(' / ')}`)
      }
    }
  }
  assert.deepEqual(
    offenders, [],
    `这些规则在聚焦时画了环（整个项目不许出现焦点环）：\n  ${offenders.join('\n  ')}`
  )
})

test('全局把浏览器自带的焦点圈关掉', () => {
  // 只写「不画环」的规则不够 —— 浏览器 UA 样式表默认会给
  // 键盘聚焦的元素画一圈 outline，:focus-visible 不显式关掉的话
  // 它会自己冒出来。
  const main = fs.readFileSync(path.join(SRC, 'styles', 'main.css'), 'utf8')
  const rules = collectRules(main)
  const suppressed = rules.some(
    ({ sel, body }) => /:focus-visible\b/.test(sel) && /outline\s*:\s*none/.test(body)
  )
  assert.ok(suppressed, '没有关掉浏览器默认的 focus 圈')
})
