/**
 * 打印模板设计器用的一组小图标（16×16 线框）。
 *
 * Element Plus 的图标库里没有「文字对齐」「元素对齐」「纸张横竖」这几类，
 * 用文字按钮代替（「靠左」「水平居中」……）六个一排在 300px 的左栏里会折成两行。
 * 这里用 render 函数画最简单的几何，跟 <el-icon> 一起用，颜色跟随 currentColor。
 */
import { h } from 'vue'

function icon(name, shapes) {
  return {
    name,
    render: () => h('svg', {
      viewBox: '0 0 16 16', width: '1em', height: '1em', fill: 'none',
      stroke: 'currentColor', 'stroke-width': 1.4, 'stroke-linecap': 'round', 'stroke-linejoin': 'round',
      'aria-hidden': 'true',
    }, shapes.map(([tag, attrs]) => h(tag, attrs))),
  }
}

const p = (d) => ['path', { d }]
const r = (x, y, width, height, extra = {}) => ['rect', { x, y, width, height, rx: 0.8, ...extra }]

// 文字对齐（元素内的文字）
export const IconTextLeft = icon('IconTextLeft', [p('M2.5 4h11M2.5 8h7M2.5 12h9.5')])
export const IconTextCenter = icon('IconTextCenter', [p('M2.5 4h11M4.5 8h7M3.5 12h9')])
export const IconTextRight = icon('IconTextRight', [p('M2.5 4h11M6.5 8h7M4 12h9.5')])

// 元素在凭证格里的对齐
export const IconAlignLeft = icon('IconAlignLeft', [p('M2 2v12'), r(4.5, 4, 8, 3), r(4.5, 9, 5, 3)])
export const IconAlignHCenter = icon('IconAlignHCenter', [p('M8 2v12'), r(3, 4, 10, 3), r(5, 9, 6, 3)])
export const IconAlignRight = icon('IconAlignRight', [p('M14 2v12'), r(3.5, 4, 8, 3), r(6.5, 9, 5, 3)])
export const IconAlignTop = icon('IconAlignTop', [p('M2 2h12'), r(4, 4.5, 3, 8), r(9, 4.5, 3, 5)])
export const IconAlignVMiddle = icon('IconAlignVMiddle', [p('M2 8h12'), r(4, 3, 3, 10), r(9, 5, 3, 6)])
export const IconAlignBottom = icon('IconAlignBottom', [p('M2 14h12'), r(4, 3.5, 3, 8), r(9, 6.5, 3, 5)])

// 纸张方向 / 每页几张
export const IconPortrait = icon('IconPortrait', [r(4, 1.5, 8, 13)])
export const IconLandscape = icon('IconLandscape', [r(1.5, 4, 13, 8)])
export const IconSlots1 = icon('IconSlots1', [r(4, 1.5, 8, 13), r(5.5, 3, 5, 4.5, { fill: 'currentColor', stroke: 'none' })])
export const IconSlots2 = icon('IconSlots2', [r(4, 1.5, 8, 13), r(5.5, 3, 5, 4, { fill: 'currentColor', stroke: 'none' }),
  r(5.5, 9, 5, 4, { fill: 'currentColor', stroke: 'none' })])

// 页边距「四边一致」的链环
export const IconLink = icon('IconLink', [p('M6.5 9.5l3-3'), p('M7 4.8l1.2-1.2a2.6 2.6 0 0 1 3.7 3.7L10.7 8.5'),
  p('M9 11.2l-1.2 1.2a2.6 2.6 0 0 1-3.7-3.7L5.3 7.5')])
