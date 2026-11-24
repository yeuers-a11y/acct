/**
 * 图表坐标计算（utils/chartScale.js）。
 *
 * 测的是「算出来的刻度能不能对上数」：刻度步长必须是整齐的 1/2/5×10ⁿ，
 * 柱形的数据端必须是圆角而基线端是方角。这类错画出来「看着像那么回事」，
 * 只有断言坐标本身才抓得住。
 *
 * 末尾还有一组**画布分辨率**的钉子：viewBox 必须等于量出来的 CSS 宽度
 * （1 用户单位 = 1 像素），否则整张图在 1× 屏上会发糊。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const server = await createServer({
  root: ROOT, logLevel: 'error', server: { middlewareMode: true }
})
const {
  niceScale, round12, axisAmount, polylinePath, areaPath,
  columnPath, barPath, toNumber, nearestIndex, plotWidth,
} = await server.ssrLoadModule('/src/utils/chartScale.js')

let pass = 0, fail = 0
const t = (name, fn) => { try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ } }

t('刻度步长落在 1/2/5×10ⁿ 上', () => {
  // 0~87000 要 5 段：raw=17400 → mag=10⁴, norm=1.74 → 步长 2×10⁴
  const s = niceScale(0, 87000, 5)
  assert.equal(s.step, 20000)
  assert.deepEqual(s.ticks, [0, 20000, 40000, 60000, 80000, 100000])
  assert.equal(s.max, 100000)
})

t('刻度不会因浮点累加而出现 0.30000000000000004', () => {
  const s = niceScale(0, 1, 10)
  assert.ok(s.ticks.every((t) => String(t).length <= 4), s.ticks.join(','))
  assert.equal(s.ticks[3], 0.3)
})

t('全零（这个区间一张凭证都没有）：刻度也要有零线', () => {
  const s = niceScale(0, 0)
  assert.equal(s.min, 0)
  assert.ok(s.max > 0)
  assert.ok(s.ticks.includes(0))
})

t('全平但不是零（每期都一样）：上下留余量', () => {
  const s = niceScale(5000, 5000)
  assert.ok(s.min < 5000 && s.max > 5000)
})

t('非有限输入不炸：给一条能画的轴', () => {
  const s = niceScale(NaN, Infinity)
  assert.ok(s.ticks.length >= 2)
  assert.ok(s.ticks.every((t) => Number.isFinite(t)))
})

t('轴标签用万/亿计数', () => {
  assert.equal(axisAmount(0), '0')
  assert.equal(axisAmount(999), '999')
  assert.equal(axisAmount(10000), '1万')
  assert.equal(axisAmount(25000), '2.5万')
  assert.equal(axisAmount(-25000), '-2.5万')
  assert.equal(axisAmount(1e8), '1亿')
  assert.equal(axisAmount(123456789), '1.23456789亿')
})

t('折线是直线段（M 命令 + L 命令），不用平滑曲线', () => {
  const d = polylinePath([{ x: 0, y: 10 }, { x: 10, y: 20 }, { x: 20, y: 5 }])
  assert.equal(d, 'M0,10 L10,20 L20,5')
  assert.ok(!d.includes('C'), '不应出现贝塞尔曲线命令')
  assert.equal(polylinePath([]), '')
})

t('面积闭合到基线', () => {
  const d = areaPath([{ x: 0, y: 10 }, { x: 10, y: 20 }], 100)
  assert.equal(d, 'M0,10 L10,20 L10,100 L0,100 Z')
})

t('柱形：数据端圆角、基线端方角', () => {
  // 柱子在基线之上（h 为负，SVG 的 y 向下）：顶部两个 Q 圆角，底部是直线
  const up = columnPath(10, 100, 20, -60, 4)
  assert.ok(up.startsWith('M10,100 V'), up)
  assert.ok(up.includes('Q'), '数据端应有圆角')
  assert.ok(up.endsWith('Z'))
  // 圆角只出现在靠数据端那一头：竖边出现两次（两角），底边不带 Q
  const qCount = (up.match(/Q/g) || []).length
  assert.equal(qCount, 2, up)
  assert.ok(!up.includes('Q10,100'), '基线端不该圆角')
})

t('柱形高度为 0 时不崩', () => {
  const d = columnPath(10, 100, 20, 0, 4)
  assert.ok(typeof d === 'string' && d.length > 0)
  assert.ok(!d.includes('NaN'), d)
})

t('横向条形：右端圆角', () => {
  const d = barPath(10, 0, 16, 120, 4)
  assert.ok(d.includes('Q'), d)
  assert.ok(!d.includes('NaN'))
})

t('金额字符串转数字只用于算坐标', () => {
  assert.equal(toNumber('1234.56'), 1234.56)
  assert.equal(toNumber('-0.01'), -0.01)
  assert.equal(toNumber(''), 0)
  assert.equal(toNumber(null), 0)
  assert.equal(toNumber('abc'), 0)
})

t('找最近的数据点：指针瞄的是哪一期，不是那条线', () => {
  const pts = [{ x: 0 }, { x: 10 }, { x: 20 }]
  assert.equal(nearestIndex(pts, 9), 1)
  assert.equal(nearestIndex(pts, 25), 2)
  assert.equal(nearestIndex(pts, -5), 0)
  assert.equal(nearestIndex([], 5), null)
})

t('round12 抹掉浮点尾巴', () => {
  assert.equal(round12(0.1 + 0.2), 0.3)
  assert.equal(round12(1.005), 1.005)
})

// ---- 画布分辨率：1 用户单位 = 1 CSS 像素 ----
//
// 用户 2026-11-24：「这个图在我其他电脑上看起来非常糊」。根子是 viewBox 写死
// 360、靠 `width: 100%` 拉到 295px —— 1× 屏上 11px 的字被画成 9px。
// 这条契约只有一处判据：viewBox 用的是量出来的宽度。

t('画布宽度取整，不做别的加工', () => {
  assert.equal(plotWidth(295.336), 295)
  assert.equal(plotWidth(642.7), 643)
  assert.equal(plotWidth(295), 295)
})

t('量不到宽度时给 1，不给 0（0 会让每个坐标都变成 NaN）', () => {
  assert.equal(plotWidth(0), 1)
  assert.equal(plotWidth(-5), 1)
  assert.equal(plotWidth(null), 1)
  assert.equal(plotWidth(undefined), 1)
  assert.equal(plotWidth('abc'), 1)
  assert.equal(plotWidth('295.4'), 295)
})

t('两张图表都按量出来的宽度画，没有再写死一个 viewBox 去拉伸', () => {
  for (const f of ['NetBars.vue', 'TrendChart.vue']) {
    const src = fs.readFileSync(new URL(`../src/components/dashboard/${f}`, import.meta.url), 'utf8')
    assert.match(src, /usePlotWidth\(wrapRef,/, `${f} 没走 usePlotWidth`)
    assert.match(src, /:viewBox="`0 0 \$\{W\} \$\{H\}`"/, `${f} 的 viewBox 不是从量出来的 W 拼的`)
    assert.match(src, /ref="wrapRef" class="plot-wrap"/, `${f} 没有把 wrapRef 挂到容器上`)
    // 写死的常量还在的话，缩放就回来了 —— 它必须只剩 fallback 那一个参数。
    assert.doesNotMatch(src, /^const W = \d+$/m, `${f} 又写死了画布宽度`)
  }
})

// **必须关掉 vite 再退出**：middlewareMode 的服务器会一直占着事件循环，
// 不关的话这个进程永远不退出 —— 整趟 `node --test` 会卡在这一张上，
// 后面的文件一个都跑不到（CI 上也是）。
await server.close()
console.log(`\n${pass} passed, ${fail} failed`)
process.exit(fail ? 1 : 0)
