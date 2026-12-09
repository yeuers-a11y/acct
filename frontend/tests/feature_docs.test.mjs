/**
 * 功能文档页（`/docs`）—— 路由、侧栏入口与正文配图。
 *
 * 这三样都是「坏了也没人报错、只是文档悄悄不好用」的地方：
 *  · 路由没注册 → 侧栏那个按钮点了没反应；
 *  · 标了 requiresBook → 刚建完账、还没选账套的人点进去被踢回账套管理；
 *  · 正文引用的截图被删了 → 文档里一片裂图，而构建照样成功。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const read = (p) => fs.readFileSync(new URL(p, import.meta.url), 'utf8')

const ROUTER = read('../src/router/index.js')
const LAYOUT = read('../src/layouts/MainLayout.vue')
const DOC = read('../src/docs/功能文档.md')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

console.log('== 路由 ==')

t('功能文档路由注册了', () => {
  assert.match(ROUTER, /name: 'feature-docs'/, '路由没注册 —— 侧栏按钮点了没反应')
})

t('功能文档不要求有账套（刚建完账的人也得能看说明书）', () => {
  const line = ROUTER.match(/name: 'feature-docs'[^\n]*/)
  assert.ok(line, '找不到 feature-docs 那一行')
  assert.doesNotMatch(line[0], /requiresBook/,
    '标了 requiresBook —— 没有账套的人点进说明书会被踢回账套管理')
})

console.log('')
console.log('== 侧栏入口 ==')

t('侧栏底部有「功能文档」按钮', () => {
  assert.match(LAYOUT, /sb-doc-btn/, '侧栏没有这个按钮')
  assert.match(LAYOUT, /功能文档/, '按钮上没有「功能文档」这几个字')
})

t('按钮点的是 feature-docs 路由', () => {
  assert.match(LAYOUT, /router\.push\(\{ name: 'feature-docs' \}\)/,
    '按钮跳的不是功能文档页')
})

t('按钮放在侧栏底部（不在菜单树里）', () => {
  const foot = LAYOUT.indexOf('sb-foot')
  const tree = LAYOUT.indexOf('sb-tree')
  assert.ok(foot > 0 && tree > 0, '侧栏结构变了，找不到 sb-foot / sb-tree')
  assert.ok(foot > tree, '功能文档按钮被放进了菜单树里 —— 它不属于任何一个模块')
})

console.log('')
console.log('== 正文与配图 ==')

t('正文是一份完整的说明书（有十几个章节）', () => {
  const chapters = [...DOC.matchAll(/^## /gm)].length
  assert.ok(chapters >= 15, `只有 ${chapters} 个章节 —— 说明书不完整`)
})

t('正文引用的每一张截图都在 public/docs 下', () => {
  const refs = [...DOC.matchAll(/!\[[^\]]*\]\((docs\/[^)]+)\)/g)].map(m => m[1])
  assert.ok(refs.length >= 20, `只引用了 ${refs.length} 张图 —— 说明书写得不够图文并茂`)
  const missing = refs.filter(r => !fs.existsSync(path.join(ROOT, 'public', r)))
  assert.deepEqual(missing, [], '这些图在 public/docs 下不存在，文档里会是裂图')
})

t('public/docs 下没有多余的截图（每张图都有人引用）', () => {
  const refs = new Set([...DOC.matchAll(/!\[[^\]]*\]\((docs\/[^)]+)\)/g)].map(m => m[1]))
  const dir = path.join(ROOT, 'public', 'docs')
  const orphans = fs.readdirSync(dir).filter(f => f.endsWith('.png') && !refs.has('docs/' + f))
  assert.deepEqual(orphans, [], '这些截图没人引用 —— 要么正文漏了图，要么图该删')
})

console.log('')
console.log(`== ${pass} 通过 / ${fail} 失败 ==`)
if (fail) process.exit(1)
