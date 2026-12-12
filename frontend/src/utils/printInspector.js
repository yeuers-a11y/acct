/**
 * 打印模板检查器（components/print/TemplateInspector.vue、TokenInput.vue）里的纯逻辑。
 *
 * 放在这里而不是留在组件里，是为了**能被直接调用来测**：组件里的函数只能对着
 * 源码做正则断言，那种断言守得住「这行代码还在」，守不住「填 20 是不是真的得到 20」。
 */

const round4 = (n) => Math.round(n * 10000) / 10000

/**
 * 改第 ``i`` 列的宽度为 ``value``（百分比），其余各列按原比例分掉剩下的宽度。
 *
 * - 填多少就是多少：原来改完把全部列一起摊回 100%，填 20 回车变 19.4118。
 * - 每列至少留 1%，所以 value 最多是 ``100 - (列数 - 1)``。
 * - 其余列原宽度全是 0 时平分剩下的宽度。
 *
 * 就地改 ``cols``，返回 true 表示改了（参数不合法时返回 false、什么都不动）。
 */
export function redistributeWidths(cols, i, value) {
  const n = Number(value)
  if (!Array.isArray(cols) || !cols[i] || value === null || value === '' || !Number.isFinite(n)) return false
  if (cols.length === 1) { cols[0].width = 100; return true }
  const val = Math.max(1, Math.min(100 - (cols.length - 1), n))
  // 按比例分剩下的宽度；按比例会被挤到 1% 以下的列钉在 1%，
  // 其余的再按比例分剩下的 —— 最多循环列数次就稳定。
  let free = cols.filter((_, j) => j !== i)
  let rest = 100 - val
  const out = new Map()
  for (let guard = 0; guard <= cols.length && free.length; guard++) {
    const sum = free.reduce((s, c) => s + (Number(c.width) || 0), 0)
    const share = (c) => (sum > 0 ? (Number(c.width) || 0) / sum * rest : rest / free.length)
    const tooThin = free.filter((c) => share(c) < 1)
    if (!tooThin.length) { free.forEach((c) => out.set(c, share(c))); break }
    tooThin.forEach((c) => out.set(c, 1))
    rest -= tooThin.length
    free = free.filter((c) => !tooThin.includes(c))
  }
  out.forEach((w, c) => { c.width = round4(w) })
  cols[i].width = val
  return true
}

/** 比较表头时忽略空白（凭证默认表头是「摘　要」这种带全角空格的写法）。 */
const squash = (v) => String(v ?? '').replace(/[\s　]/g, '')

/**
 * 列换字段后表头该是什么。
 *
 * 表头若还是上一个字段的默认名（或空着、或是「新列」），就跟着换成新字段的中文名；
 * 用户自己改过的表头原样保留。
 *
 * @param {string} label 现在的表头
 * @param {string} oldKey 换之前的字段
 * @param {string} newKey 换之后的字段
 * @param {(k: string) => string} keyLabel 字段 → 中文名
 */
export function labelAfterKeyChange(label, oldKey, newKey, keyLabel) {
  const cur = squash(label)
  const isDefault = !cur || cur === '新列' || cur === squash(keyLabel(oldKey))
  return isDefault ? keyLabel(newKey) : label
}

/**
 * 在 ``[start, end)`` 处插入 ``{key}``（有选区就替换选区），返回新文本与插入后的光标位置。
 * start / end 不是整数时（输入框从没拿到过焦点）插在末尾。
 */
export function insertToken(text, start, end, key) {
  const cur = String(text ?? '')
  const token = `{${key}}`
  const s = Number.isInteger(start) ? Math.max(0, Math.min(cur.length, start)) : cur.length
  const e = Number.isInteger(end) ? Math.max(s, Math.min(cur.length, end)) : s
  return { value: cur.slice(0, s) + token + cur.slice(e), caret: s + token.length }
}

/** 元素坐标（占凭证格的百分比）→ 毫米，保留一位小数。 */
export function pctToMm(pct, dimMm) {
  return Math.round((Number(pct) || 0) * (Number(dimMm) || 0) / 100 * 10) / 10
}

/** 毫米 → 元素坐标（百分比）。尺寸不合法时返回 null，调用方据此不改。 */
export function mmToPct(mm, dimMm) {
  const n = Number(mm)
  const d = Number(dimMm)
  if (mm === null || mm === '' || !Number.isFinite(n) || !(d > 0)) return null
  return n / d * 100
}

/**
 * 页边距「四边一致」时改一边：四边都变成这个值；不联动时只改这一边。
 * 夹在 0–100mm（与输入框、后端 MARGIN_RANGE 一致）。清空输入框（null）不算改成 0。
 * 就地改 ``margins``，返回 true 表示改了。
 */
export function applyMargin(margins, side, value, linked) {
  const n = Number(value)
  if (!margins || value === null || value === undefined || value === '' || !Number.isFinite(n)) return false
  const v = Math.max(0, Math.min(100, n))
  if (linked) for (const k of ['top', 'right', 'bottom', 'left']) margins[k] = v
  else margins[side] = v
  return true
}

/** 四边是否本来就一样（载入模板时据此决定「四边一致」按钮的初始状态）。 */
export function marginsEqual(margins) {
  const m = margins || {}
  return ['right', 'bottom', 'left'].every((k) => Number(m[k]) === Number(m.top))
}
