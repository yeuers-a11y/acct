/**
 * 设计令牌护栏。
 *
 * ## 为什么要有这个测试
 *
 * 2026-11-25 那一轮把 625 处裸色值收敛进了令牌层（`src/styles/tokens.css`）。
 * 但收敛本身**不是一次性工作** —— 半年后有人写一句 ``color: #409eff``，
 * 界面就多一块「不是这个系统做的」颜色，而且没人会发现。
 *
 * 所以把规则写进测试：**新代码不许出现裸色值**。
 * 已经收敛掉的部分不许回来。
 *
 * ## 规则
 *
 * 1. `src/` 下除 tokens.css 外，**不许出现裸十六进制颜色**。
 *    - 例外一：打印排版（纸面字号与色，随纸张尺寸走，不是界面色）。
 *    - 例外二：看板那三个已校验的财务色 —— 但它们现在也是令牌引用，
 *      所以实际上不需要例外了。
 * 2. 令牌层里必须**同时**定义亮色与暗色两套（``@media (prefers-color-scheme: dark)``）。
 * 3. Element Plus 必须被主题化 —— 主色不能是它自己的默认青蓝 ``#409eff``。
 * 4. 财务色与状态色**不得共用同一个原始色值**（红色的语义重载）。
 *
 * 这些不是审美意见，是**会静默出错**的地方：
 * 第 4 条在 2026-11-25 那一轮真的发生过 —— 收入色被指向了危险红的
 * ``#dc2626``，看板的 ΔE 校验就此作废，而构建与测试全绿。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const SRC = fileURLToPath(new URL('../src/', import.meta.url))
const TOKENS = fs.readFileSync(path.join(SRC, 'styles/tokens.css'), 'utf8')

/** 打印排版：字号与色跟着纸张走，不属于界面色板。 */
const PRINT_EXEMPT = [
  'components/print/PrintDialog.vue',
  'components/print/PrintPreview.vue',
  'components/print/PrintStage.vue',
  'components/print/VoucherCanvasLayer.vue',
  'components/print/PaperGuides.vue',
]

function sourceFiles(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const file = path.join(dir, entry.name)
    if (entry.isDirectory()) return sourceFiles(file)
    return /\.(vue|js|css)$/.test(entry.name) ? [file] : []
  })
}

/** 去掉 var(--x, #hex) 的**整个** var() 调用 —— 回退值不算裸色值。 */
function stripVarCalls(text) {
  return text.replace(/var\(\s*--[\w-]+\s*(?:,[^()]*)?\)/g, 'var()')
}

/**
 * 去掉注释。
 *
 * 注释里的十六进制**到不了屏幕** —— 写「上一版是 #ef4444」这种说明
 * 不该被当成违规，那会逼着人把历史色值也写成令牌名。
 *
 * `//` 只在「行首或前面是空白」时才当注释，这样 `https://…` 这种
 * URL 里的 `//` 不会被吃掉。
 */
function stripComments(text) {
  return text
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/<!--[\s\S]*?-->/g, ' ')
    .replace(/(?:^|(?<=\s))\/\/[^\n]*/gm, ' ')
}

/** 取出该文件里所有「不在 var() 里、也不在注释里」的十六进制颜色。 */
function rawColors(text) {
  const found = []
  for (const [i, line] of stripVarCalls(stripComments(text)).split('\n').entries()) {
    for (const m of line.matchAll(/#[0-9a-fA-F]{3,8}\b/g)) {
      found.push({ line: i + 1, color: m[0] })
    }
  }
  return found
}

test('src 下不再有裸色值（颜色一律走令牌）', () => {
  const offenders = []
  for (const file of sourceFiles(SRC)) {
    const rel = path.relative(SRC, file)
    // 令牌层自己就是「色值的家」，不算违规
    if (rel === path.join('styles', 'tokens.css')) continue
    if (PRINT_EXEMPT.includes(rel)) continue
    const hits = rawColors(fs.readFileSync(file, 'utf8'))
    for (const h of hits) {
      offenders.push(`${rel}:${h.line} ${h.color}`)
    }
  }
  assert.deepEqual(
    offenders, [],
    `这些地方还在写死颜色，请换成 tokens.css 里的语义令牌：\n  ${offenders.join('\n  ')}`
  )
})

test('令牌层同时定义了亮色与暗色两套', () => {
  assert.match(TOKENS, /color-scheme:\s*light/, '亮色模式没声明')
  assert.match(
    TOKENS, /@media\s*\(prefers-color-scheme:\s*dark\)/,
    '没有暗色主题段 —— 暗色下会有一半颜色没换'
  )
})

test('Element Plus 被主题化，主色不再是它自己的默认青蓝', () => {
  // EP 默认主色 #409eff。页面外壳用 #2563eb，两者并排一眼就看出不同源。
  assert.match(TOKENS, /--el-color-primary:\s*var\(--cwq-primary\)/,
    'Element 主色没有指向令牌层')
  assert.doesNotMatch(TOKENS, /--el-color-primary:\s*#409eff/,
    'Element 主色被写死成 EP 默认的青蓝')
  // 文字、边框、填充三族也得跟上
  assert.match(TOKENS, /--el-text-color-primary:\s*var\(--cwq-text\)/)
  assert.match(TOKENS, /--el-border-color:\s*var\(--cwq-border\)/)
  assert.match(TOKENS, /--el-fill-color-blank:\s*var\(--cwq-surface\)/)
})

test('财务色与状态色不共用同一个原始色值', () => {
  /** 取令牌声明里 var() 指向的那个原始色值名。 */
  const resolvesTo = (token) => {
    const m = TOKENS.match(new RegExp(`${token}:\\s*var\\((--cwq-[\\w-]+)\\)`))
    return m ? m[1] : null
  }
  const income = resolvesTo('--cwq-data-income')
  const danger = resolvesTo('--cwq-danger')
  const expense = resolvesTo('--cwq-data-expense')
  const ok = resolvesTo('--cwq-ok')

  // 事故（2026-11-25）：收入色被指向了危险红的 --cwq-p-red-500，
  // 看板那三个已校验的 ΔE 就此作废，而构建与测试全绿 —— 没有任何东西会报错。
  assert.notEqual(income, danger,
    '收入色与危险色共用同一个原始色值 —— 看板的色觉障碍校验会失效')
  assert.notEqual(expense, ok,
    '费用色与成功色共用同一个原始色值 —— 「亏损」会被读成「通过」')
})

test('令牌层给每个语义令牌都留了「角色名」而不是「长相名」', () => {
  // 这条查的是「有没有人在令牌层里偷偷加一个用途不明的颜色」。
  // 允许的三种前缀：原始色阶（-p-）、语义名、以及它们的组合。
  const semantic = [...TOKENS.matchAll(/^\s*(--cwq-[a-z0-9-]+):\s*(?![a-z]+\()/gm)]
    .map(m => m[1])
    .filter(n => !n.startsWith('--cwq-p-'))
  // 语义令牌名里不该出现具体色相词（red/blue/green…）——
  // 那是「按长相命名」，正是这一轮要消灭的东西。
  const colorWords = ['red', 'blue', 'green', 'gray', 'grey', 'amber', 'orange', 'teal', 'yellow']
  const bad = semantic.filter(n => {
    const tail = n.replace(/^--cwq-(p|data|text|surface|border|status)-/, '')
    return colorWords.some(w => new RegExp(`(^|-)${w}($|-)`).test(tail))
  })
  assert.deepEqual(bad, [],
    `这些语义令牌名里带着色相词 —— 按长相命名会让人以为「红色 = 危险」：\n  ${bad.join('\n  ')}`)
})
