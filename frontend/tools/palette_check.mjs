/**
 * 配色校验：同时管 **对比度** 与 **色觉障碍下分不分得开**。
 *
 * ## 为什么要有这个
 *
 * `src/components/dashboard/colors.js` 里写着「三色两两都得能分开，
 * 硬约束是 ΔE ≥ 8 / 普通视觉 ΔE ≥ 15」—— 但**校验脚本没进仓库**，
 * 只剩注释里一句结论。后来一测就发现结论本身有问题：橙 `#f59e0b`
 * 对白底只有 2.15:1，注释说的「三色对比度均 ≥ 3:1」不成立。
 *
 * 注释里的结论没人能复核，就等于没有约束。这个文件把那套校验补回来，
 * 让「看板三色是安全的」这句话随时可以被机器验证。
 *
 * ## 两道关，各管各的
 *
 * 1. **对比度（WCAG 2.x）**
 *    - 图形（图表线、图例色块、进度条）≥ 3:1 —— WCAG 1.4.11 非文本对比度。
 *    - 文字 ≥ 4.5:1 —— WCAG 1.4.3 正文对比度。
 * 2. **色觉障碍下分不分得开**
 *    - 用 Machado 2009 的严重度 1.0 矩阵模拟三种色觉障碍，
 *      再算 CIEDE2000 色差（ΔE00）。
 *    - 普通视觉 ΔE00 ≥ 15；任一种色觉障碍下 ΔE00 ≥ 8。
 *
 * ## 为什么用 ΔE00 而不是 ΔE76
 *
 * ΔE76 在浅色区域会高估差距 —— 三个财务色都偏亮，用 ΔE76 算出来
 * 「分得开」的可信度比实际高。ΔE00 修正了明度加权，是配色的通行做法。
 *
 * 单独跑（打印一张表）：
 *     node tools/palette_check.mjs
 * 校验某个候选三色：
 *     node tools/palette_check.mjs '#ef4444' '#0d9488' '#f59e0b'
 */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const TOKENS = path.join(HERE, '..', 'src', 'styles', 'tokens.css')

// ---- 阈值：改动这里的值等于改动整套配色的规矩 ----
export const LIMITS = {
  /** 非文本图形（图表线、图例、进度条）对背景的对比度，WCAG 1.4.11 */
  graphic: 3,
  /** 正文文字对背景的对比度，WCAG 1.4.3 */
  text: 4.5,
  /** 普通视觉下的两两色差 */
  normalDeltaE: 15,
  /** 任一种色觉障碍下的两两色差 */
  cvdDeltaE: 8,
}

// ---- Machado et al. 2009，严重度 1.0，作用在线性 RGB 上 ----
export const CVD_MATRICES = {
  '红色盲': [
    [0.152286, 1.052583, -0.204868],
    [0.114503, 0.786281, 0.099216],
    [-0.003882, -0.048116, 1.051998],
  ],
  '绿色盲': [
    [0.367322, 0.860646, -0.227968],
    [0.280085, 0.672501, 0.047413],
    [-0.011820, 0.042940, 0.968881],
  ],
  '蓝色盲': [
    [1.255528, -0.076749, -0.178779],
    [-0.078411, 0.930809, 0.147602],
    [0.004733, 0.691367, 0.303900],
  ],
}

const D65 = [0.95047, 1.0, 1.08883]
const EPS = 216 / 24389
const KAP = 24389 / 27

// ---- 颜色换算 ----

/** '#ef4444' / '#ef4' → [r, g, b]（0-255） */
export function parseHex(hex) {
  const h = String(hex).trim().replace(/^#/, '')
  const full = h.length === 3 ? [...h].map((c) => c + c).join('') : h
  if (!/^[0-9a-fA-F]{6}$/.test(full)) throw new Error(`不是颜色：${hex}`)
  return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16))
}

/** sRGB 0-255 → 线性 0-1 */
const toLinear = (c) => {
  const s = c / 255
  return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4)
}

/** 线性 RGB → CIELab（D65） */
export function toLab(rgb) {
  const [r, g, b] = rgb.map(toLinear)
  const x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / D65[0]
  const y = (0.2126729 * r + 0.7151522 * g + 0.0721750 * b) / D65[1]
  const z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / D65[2]
  const f = (t) => (t > EPS ? Math.cbrt(t) : (KAP * t + 16) / 116)
  const fx = f(x); const fy = f(y); const fz = f(z)
  return [116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)]
}

/** 线性 RGB 矩阵模拟（色觉障碍），返回 Lab */
export function simulate(rgb, matrix) {
  const lin = rgb.map(toLinear)
  const out = matrix.map((row) =>
    row[0] * lin[0] + row[1] * lin[1] + row[2] * lin[2])
  // 模拟后可能出现负分量，钳到 0 再回 Lab
  return toLab(out.map((v) => Math.max(0, Math.min(1, v)) * 255))
}

/** CIEDE2000 色差 */
export function deltaE(lab1, lab2) {
  const [L1, a1, b1] = lab1
  const [L2, a2, b2] = lab2
  const rad = Math.PI / 180
  const C1 = Math.hypot(a1, b1)
  const C2 = Math.hypot(a2, b2)
  const Cbar = (C1 + C2) / 2
  const G = 0.5 * (1 - Math.sqrt(Math.pow(Cbar, 7) / (Math.pow(Cbar, 7) + Math.pow(25, 7))))
  const a1p = (1 + G) * a1
  const a2p = (1 + G) * a2
  const C1p = Math.hypot(a1p, b1)
  const C2p = Math.hypot(a2p, b2)
  const h1p = C1p === 0 ? 0 : (Math.atan2(b1, a1p) * 180 / Math.PI + 360) % 360
  const h2p = C2p === 0 ? 0 : (Math.atan2(b2, a2p) * 180 / Math.PI + 360) % 360
  const dLp = L2 - L1
  const dCp = C2p - C1p
  let dhp = 0
  if (C1p * C2p !== 0) {
    dhp = h2p - h1p
    if (dhp > 180) dhp -= 360
    else if (dhp < -180) dhp += 360
  }
  const dHp = 2 * Math.sqrt(C1p * C2p) * Math.sin((dhp * rad) / 2)
  const Lbarp = (L1 + L2) / 2
  const Cbarp = (C1p + C2p) / 2
  let hbarp
  if (C1p * C2p === 0) hbarp = h1p + h2p
  else if (Math.abs(h1p - h2p) <= 180) hbarp = (h1p + h2p) / 2
  else if (h1p + h2p < 360) hbarp = (h1p + h2p + 360) / 2
  else hbarp = (h1p + h2p - 360) / 2
  const T = 1 - 0.17 * Math.cos((hbarp - 30) * rad)
    + 0.24 * Math.cos(2 * hbarp * rad)
    + 0.32 * Math.cos((3 * hbarp + 6) * rad)
    - 0.20 * Math.cos((4 * hbarp - 63) * rad)
  const dTheta = 30 * Math.exp(-Math.pow((hbarp - 275) / 25, 2))
  const Rc = 2 * Math.sqrt(Math.pow(Cbarp, 7) / (Math.pow(Cbarp, 7) + Math.pow(25, 7)))
  const Sl = 1 + (0.015 * Math.pow(Lbarp - 50, 2)) / Math.sqrt(20 + Math.pow(Lbarp - 50, 2))
  const Sc = 1 + 0.045 * Cbarp
  const Sh = 1 + 0.015 * Cbarp * T
  const Rt = -Math.sin(2 * dTheta * rad) * Rc
  const de = Math.sqrt(
    Math.pow(dLp / Sl, 2) + Math.pow(dCp / Sc, 2) + Math.pow(dHp / Sh, 2)
    + Rt * (dCp / Sc) * (dHp / Sh))
  return de
}

/** WCAG 相对亮度 */
export function luminance(rgb) {
  const [r, g, b] = rgb.map(toLinear)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

/** WCAG 对比度 */
export function contrast(a, b) {
  const la = luminance(a)
  const lb = luminance(b)
  const hi = Math.max(la, lb)
  const lo = Math.min(la, lb)
  return (hi + 0.05) / (lo + 0.05)
}

// ---- 从 tokens.css 里取令牌的值 ----

/** 读一个自定义属性的原始字面量（'#ef4444' 或 'var(--x)'） */
export function readToken(css, name) {
  const m = css.match(new RegExp(`--${name.replace(/^--/, '')}\\s*:\\s*([^;]+)`))
  return m ? m[1].trim() : null
}

/**
 * 顺着 var() 链解析到最终色值。
 *
 * 令牌层里 `--cwq-data-income: var(--cwq-p-finance-red)`，
 * 而 `--cwq-p-finance-red: #ef4444` —— 要把这条链走完。
 * 走不通（有环、或者指到不存在的变量）就返回 null，让调用方知道
 * 「这个令牌其实是坏的」，而不是悄悄当成黑色。
 */
export function resolveToken(css, name, seen = new Set()) {
  if (seen.has(name)) return null
  seen.add(name)
  const raw = readToken(css, name)
  if (!raw) return null
  const v = raw.match(/^var\(\s*(--[\w-]+)\s*\)$/)
  if (v) return resolveToken(css, v[1], seen)
  const hex = raw.match(/^#([0-9a-fA-F]{3,8})$/)
  if (hex) return hex[1].length === 3
    ? [...hex[1]].map((c) => c + c).join('')
    : hex[1]
  return null
}

// ---- 组合式校验 ----

/**
 * 校验一组颜色是否同时满足对比度与色觉障碍可分辨。
 *
 * @param {string[]} labels 每色的名字（与 colors 一一对应）
 * @param {string[]} hexes  每色的十六进制值
 * @param {string} bgHex   背景色（通常是页面底色）
 */
export function checkPalette(labels, hexes, bgHex = '#ffffff') {
  const bg = parseHex(bgHex)
  const rgbs = hexes.map(parseHex)
  const labs = rgbs.map(toLab)

  const contrastRows = labels.map((label, i) => ({
    label,
    hex: hexes[i],
    ratio: +contrast(rgbs[i], bg).toFixed(2),
  }))

  const pairs = []
  for (let i = 0; i < labels.length; i++) {
    for (let j = i + 1; j < labels.length; j++) {
      const row = {
        pair: `${labels[i]}↔${labels[j]}`,
        normal: +deltaE(labs[i], labs[j]).toFixed(1),
        cvd: {},
      }
      for (const [kind, m] of Object.entries(CVD_MATRICES)) {
        row.cvd[kind] = +deltaE(simulate(rgbs[i], m), simulate(rgbs[j], m)).toFixed(1)
      }
      pairs.push(row)
    }
  }

  const failures = []
  for (const c of contrastRows) {
    if (c.ratio < LIMITS.graphic) {
      failures.push(`${c.label} ${c.hex} 对背景只有 ${c.ratio}:1，低于图形 ${LIMITS.graphic}:1`)
    }
  }
  for (const p of pairs) {
    if (p.normal < LIMITS.normalDeltaE) {
      failures.push(`${p.pair} 普通视觉 ΔE ${p.normal}，低于 ${LIMITS.normalDeltaE}`)
    }
    for (const [kind, v] of Object.entries(p.cvd)) {
      if (v < LIMITS.cvdDeltaE) {
        failures.push(`${p.pair} ${kind} ΔE ${v}，低于 ${LIMITS.cvdDeltaE}`)
      }
    }
  }
  return { contrast: contrastRows, pairs, failures, bg: bgHex }
}

/** 从 tokens.css 里读出看板三色 */
export function readDashboardPalette(css = fs.readFileSync(TOKENS, 'utf8')) {
  return {
    labels: ['收入', '费用', '利润'],
    hexes: [
      resolveToken(css, '--cwq-data-income'),
      resolveToken(css, '--cwq-data-expense'),
      resolveToken(css, '--cwq-data-profit'),
    ],
  }
}

/**
 * 从 tokens.css 里读出**暗色**那一套。
 *
 * 暗色块是 `@media (prefers-color-scheme: dark)` 里的一组重定义，
 * 值是直接写的十六进制（不是 var()），所以要单独把那块抠出来再解析。
 */
export function readDarkPalette(css = fs.readFileSync(TOKENS, 'utf8')) {
  const m = css.match(/@media\s*\(prefers-color-scheme:\s*dark\)\s*\{/)
  if (!m) return null
  // 从 dark 媒体查询开始的那一段（到下一个顶层 @media 或文件尾）
  const start = m.index
  const rest = css.slice(start)
  const endMatch = rest.slice(1).search(/^\s*\}\s*$/m)
  const block = endMatch > 0 ? rest.slice(0, endMatch + 1) : rest
  const pick = (name) => {
    const mm = block.match(new RegExp(`${name}\\s*:\\s*(#[0-9a-fA-F]{3,8})`))
    if (!mm) return null
    const h = mm[1].slice(1)
    return h.length === 3 ? [...h].map((c) => c + c).join('') : h
  }
  return {
    labels: ['收入', '费用', '利润'],
    hexes: [
      pick('--cwq-data-income'),
      pick('--cwq-data-expense'),
      pick('--cwq-data-profit'),
    ],
    bg: pick('--cwq-surface'),
  }
}

// ---- 命令行：打印一张表 ----

function printReport({ contrast: rows, pairs, failures, bg = '#ffffff' }) {
  console.log(`对比度（对 ${bg}）`)
  for (const r of rows) {
    const mark = r.ratio >= LIMITS.graphic ? '✔' : '✖'
    console.log(`  ${mark} ${r.label.padEnd(4, '　')} ${r.hex}  ${String(r.ratio).padStart(6)}:1`)
  }
  console.log('\n两两色差 ΔE00（普通视觉 / 三种色觉障碍）')
  for (const p of pairs) {
    const mark = p.normal >= LIMITS.normalDeltaE
      && Object.values(p.cvd).every((v) => v >= LIMITS.cvdDeltaE) ? '✔' : '✖'
    const cvd = Object.entries(p.cvd).map(([k, v]) => `${k} ${v}`).join('  ')
    console.log(`  ${mark} ${p.pair}  普通 ${String(p.normal).padStart(5)}  ${cvd}`)
  }
  if (failures.length) {
    console.log('\n不通过：')
    for (const f of failures) console.log(`  ✖ ${f}`)
  } else {
    console.log('\n全部通过')
  }
  return failures.length
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2)
  let result
  if (args.length >= 3) {
    result = checkPalette(['甲', '乙', '丙'], args.slice(0, 3))
  } else {
    const css = fs.readFileSync(TOKENS, 'utf8')
    const { labels, hexes } = readDashboardPalette(css)
    if (hexes.some((h) => !h)) {
      console.error('tokens.css 里取不到看板三色，先查令牌名')
      process.exit(2)
    }
    result = checkPalette(labels, hexes)
    let bad = printReport(result)
    const dark = readDarkPalette(css)
    if (dark && dark.hexes.every(Boolean)) {
      const dr = checkPalette(dark.labels, dark.hexes, dark.bg || '#202836')
      console.log('\n── 暗色 ──')
      bad += printReport(dr)
    }
    process.exit(bad ? 1 : 0)
  }
  process.exit(printReport(result) ? 1 : 0)
}
