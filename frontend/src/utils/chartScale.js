/**
 * 图表的坐标计算：刻度、路径、柱形几何。
 *
 * **为什么单独一个模块。** 这些是纯算术，没有 Vue、没有 DOM —— 于是
 * 「刻度对不对」「柱子画歪了没有」可以在单测里直接断言。画图这件事
 * 最难查的错是**看起来差不多但差一点**：坐标算错半个像素，图照样渲染，
 * 只有把某个刻度对上账里的数才会发现不对。纯函数是唯一能让这件事
 * 在测试里被抓住的形状。
 *
 * **金额在画图前会被转成 Number，这里不碰显示口径。** 账上的金额是两位
 * 小数的字符串（后端 money_str 出的），显示一律走 `reportNumber`；
 * 转成 Number 只为了算像素 —— 坐标不需要精确到分，而显示再转回去
 * 就把「屏幕与账是同一个数」这件事弄丢了。
 */

/** 一条线段/柱形的数据端圆角半径。4px 是「数据端圆、基线端方」那套规格的默认值。 */
export const DATA_END_RADIUS = 4

/**
 * 轴刻度：把 [min, max] 切成整齐的一段一段。
 *
 * **步长取 1 / 2 / 5 × 10ⁿ**，不取「随便一个数」：0.37、0.74、1.11 这种刻度
 * 读者没法在心里换算 —— 刻度的价值在于「一眼看出这一格是多少」。
 *
 * @param {number} min 数据最小值
 * @param {number} max 数据最大值
 * @param {number} count 想要几段（返回值会落在它附近，不保证正好）
 * @returns {{min:number,max:number,step:number,ticks:number[]}}
 */
export function niceScale(min, max, count = 5) {
  if (!Number.isFinite(min) || !Number.isFinite(max)) {
    return { min: 0, max: 1, step: 1, ticks: [0, 1] }
  }
  if (min === max) {
    // 全部一样（常见于「这个月一张凭证都没有」）：
    // 不给点余量的话图会画成一条贴着顶/底的线，看不出「这里本该是零线」。
    if (min === 0) return { min: 0, max: 1, step: 0.5, ticks: [0, 0.5, 1] }
    const pad = Math.abs(min) * 0.5
    min -= pad
    max += pad
  }
  const raw = (max - min) / Math.max(1, count)
  const mag = 10 ** Math.floor(Math.log10(raw))
  const norm = raw / mag
  const step = (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10) * mag
  const niceMin = Math.floor(min / step) * step
  const niceMax = Math.ceil(max / step) * step
  // 刻度用「起点 + i × 步长」算，不用累加 —— 累加会把 0.1+0.2 的误差
  // 一路带进最后一个刻度，最后一格对不上数。
  const ticks = []
  const span = Math.round((niceMax - niceMin) / step)
  for (let i = 0; i <= span; i++) ticks.push(round12(niceMin + i * step))
  return { min: niceMin, max: niceMax, step, ticks }
}

/**
 * 抹掉浮点尾巴（0.30000000000000004 → 0.3）。
 *
 * 只在**刻度值**上用：刻度是给人读的，0.30000000000000004 这种数字印在轴上
 * 是事故；而账上的金额另有 reportNumber 那一套（全程按字符串处理）。
 */
export function round12(n) {
  return Math.round(n * 1e12) / 1e12
}

/**
 * 轴上的金额标签：**万 / 亿** 计数，单位跟着数走。
 *
 * 为什么轴上不写完整金额：轴标签的位置是算出来的，字再长也会挤；
 * 而「这一格是 25 万」比「这一格是 250,000」更容易在脑子里换算。
 * 完整的金额在 tooltip 与表格视图里都有，一个数都不少。
 */
export function axisAmount(n) {
  if (!Number.isFinite(n)) return ''
  const abs = Math.abs(n)
  if (abs >= 1e8) return trimZeros(n / 1e8) + '亿'
  if (abs >= 1e4) return trimZeros(n / 1e4) + '万'
  return trimZeros(n)
}

/** 去掉小数尾零：2.50 → 2.5，2.00 → 2，0 → 0 */
function trimZeros(n) {
  const r = round12(n)
  return Number.isInteger(r) ? String(r) : String(r)
}

/**
 * 折线：直线段，不用平滑曲线。
 *
 * **平滑贝塞尔会造出数据里没有的值** —— 曲线在两点之间会过冲，
 * 收入从 10 万掉到 8 万的那一段，过冲的曲线可能先冲到 12 万再下来。
 * 财务图上的每一个像素都得能指回一个数，所以这里走直线段。
 *
 * @param {{x:number,y:number}[]} points
 * @returns {string} SVG path 的 d
 */
export function polylinePath(points) {
  if (!points || !points.length) return ''
  return points.map((p, i) => `${i ? 'L' : 'M'}${round12(p.x)},${round12(p.y)}`).join(' ')
}

/**
 * 面积：折线 + 闭合到基线。
 *
 * @param {{x:number,y:number}[]} points
 * @param {number} baselineY 基线（通常是零线）
 */
export function areaPath(points, baselineY) {
  if (!points || !points.length) return ''
  const first = points[0]
  const last = points[points.length - 1]
  return `${polylinePath(points)} L${round12(last.x)},${round12(baselineY)} L${round12(first.x)},${round12(baselineY)} Z`
}

/**
 * 柱形：**数据端圆角、基线端方角**。
 *
 * 为什么要一头圆一头方：圆角那头是「这个数到哪儿了」，所以给它圆角；
 * 基线那头连着零线，圆角会在基线上留一道缺口，看着像柱子没坐实。
 *
 * @param {number} x 左边界
 * @param {number} baselineY 基线的 y
 * @param {number} w 柱宽
 * @param {number} h 有符号高度（**向上为负**，SVG 的 y 向下）
 * @param {number} r 数据端圆角
 */
export function columnPath(x, baselineY, w, h, r = DATA_END_RADIUS) {
  const top = baselineY + h
  const rr = Math.max(0, Math.min(r, w / 2, Math.abs(h)))
  const X = round12(x)
  const W = round12(w)
  const B = round12(baselineY)
  const T = round12(top)
  if (h < 0) {
    // 数据端在上：柱顶两个角圆
    return `M${X},${B} V${round12(T + rr)} Q${X},${T} ${round12(X + rr)},${T} H${round12(X + W - rr)} Q${round12(X + W)},${T} ${round12(X + W)},${round12(T + rr)} V${B} Z`
  }
  // 数据端在下：柱底两个角圆（净值为负的柱子）
  return `M${X},${B} V${round12(T - rr)} Q${X},${T} ${round12(X + rr)},${T} H${round12(X + W - rr)} Q${round12(X + W)},${T} ${round12(X + W)},${round12(T - rr)} V${B} Z`
}

/**
 * 横向条形（排行图）：**右端圆角、基线端方角**。
 *
 * @param {number} y 上边界
 * @param {number} baselineX 基线的 x（通常是 0）
 * @param {number} h 条高
 * @param {number} w 有符号长度（向右为正）
 * @param {number} r 数据端圆角
 */
export function barPath(y, baselineX, h, w, r = DATA_END_RADIUS) {
  const rr = Math.max(0, Math.min(r, h / 2, Math.abs(w)))
  const Y = round12(y)
  const H = round12(h)
  const B = round12(baselineX)
  const E = round12(baselineX + w)
  if (w < 0) {
    // 向左的条：数据端在左
    return `M${B},${Y} H${round12(E + rr)} Q${E},${Y} ${E},${round12(Y + rr)} V${round12(Y + H - rr)} Q${E},${round12(Y + H)} ${round12(E + rr)},${round12(Y + H)} H${B} Z`
  }
  return `M${B},${Y} H${round12(E - rr)} Q${E},${Y} ${E},${round12(Y + rr)} V${round12(Y + H - rr)} Q${E},${round12(Y + H)} ${round12(E - rr)},${round12(Y + H)} H${B} Z`
}

/**
 * 账上的金额字符串 → 画图用的数字。
 *
 * **只在算坐标时用。** 显示一律回原始字符串（reportNumber），不在这里做
 * 四舍五入 —— 这里一改，屏幕上的数就跟账不一样了。
 *
 * @param {string|number|null|undefined} v
 * @returns {number} 不是数字时给 0（图上按「没有发生额」画）
 */
export function toNumber(v) {
  if (v === null || v === undefined || v === '') return 0
  const n = Number(v)
  return Number.isFinite(n) ? n : 0
}

/**
 * 找离指针最近的那个数据位置（折线图的 crosshair 用）。
 *
 * **指针瞄的是「哪一期」，不是那条 2px 的线** —— 所以按 x 距离取最近的，
 * 取不到就直接给 null（点到了绘图区外面）。
 *
 * @param {{x:number}[]} points
 * @param {number} px 指针的 x
 * @returns {number|null} 索引
 */
export function nearestIndex(points, px) {
  if (!points || !points.length) return null
  let best = null
  let bestD = Infinity
  for (let i = 0; i < points.length; i++) {
    const d = Math.abs(points[i].x - px)
    if (d < bestD) { bestD = d; best = i }
  }
  return best
}

/**
 * 图表画布的宽度：**取整后的 CSS 像素**。
 *
 * 图表的 `viewBox` 必须用这个数，1 个用户单位才等于 1 个 CSS 像素。
 * 写死一个 viewBox（比如 360）再靠 `width: 100%` 拉伸，SVG 就被整体缩放了：
 * 在 2× 屏上只是略微发虚，在 1× 屏上 11px 的字被画成 9px、1px 的网格线
 * 被画成 0.82px —— 整张图糊成一片。用户 2026-11-24 在另一台电脑上看到的
 * 就是这个。
 *
 * @param {number} cssWidth 量出来的容器宽度
 * @returns {number} 至少 1（0 会让坐标全变成 NaN）
 */
export function plotWidth(cssWidth) {
  const n = Math.round(Number(cssWidth) || 0)
  return n > 0 ? n : 1
}
