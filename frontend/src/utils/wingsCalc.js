/**
 * 可拖动财会计算器：高精度十进制四则运算、人民币大写转换与浮窗位置约束（纯函数，无浮点误差）。
 */
import { reportNumber } from './format.js'

const MAX_DISPLAY_DIGITS = 15
const DIV_SCALE = 6
const MAX_HISTORY = 5

const OP_SYMBOLS = {
  '+': '+',
  '-': '−',
  '*': '×',
  '/': '÷',
}

/**
 * 将十进制字符串解析为 `{ coeff: bigint, scale: number }`。
 * @param {string} raw
 */
export function parseDecimal(raw) {
  const s = String(raw ?? '').trim().replace(/,/g, '')
  if (!/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(s)) return null
  const neg = s.startsWith('-')
  const body = s.replace(/^[+-]/, '')
  const [intPart = '0', fracPart = ''] = body.split('.')
  const digits = `${intPart || '0'}${fracPart}`.replace(/^0+(?=\d)/, '') || '0'
  const coeff = BigInt(digits)
  return {
    coeff: neg && coeff !== 0n ? -coeff : coeff,
    scale: fracPart.length,
  }
}

/**
 * 将 `{ coeff, scale }` 格式化为规范的十进制字符串（去掉末尾多余 0）。
 * @param {bigint} coeff
 * @param {number} scale
 */
export function formatDecimal(coeff, scale) {
  if (coeff === 0n) return '0'
  const neg = coeff < 0n
  const abs = neg ? -coeff : coeff
  let str = abs.toString()
  if (scale <= 0) {
    return `${neg ? '-' : ''}${str}`
  }
  if (str.length <= scale) {
    str = str.padStart(scale + 1, '0')
  }
  const intPart = str.slice(0, str.length - scale)
  const fracPart = str.slice(str.length - scale).replace(/0+$/, '')
  return `${neg ? '-' : ''}${intPart}${fracPart ? `.${fracPart}` : ''}`
}

function alignPair(a, b) {
  const scale = Math.max(a.scale, b.scale)
  const ca = a.coeff * (10n ** BigInt(scale - a.scale))
  const cb = b.coeff * (10n ** BigInt(scale - b.scale))
  return { ca, cb, scale }
}

/**
 * 精确四则运算（全程 BigInt，不经过 IEEE-754 浮点）。
 * @param {string} leftStr
 * @param {'+'|'-'|'*'|'/'} op
 * @param {string} rightStr
 * @returns {{ ok: boolean, value?: string, error?: string }}
 */
export function computeDecimal(leftStr, op, rightStr) {
  const a = parseDecimal(leftStr)
  const b = parseDecimal(rightStr)
  if (!a || !b) return { ok: false, error: '数值无效' }

  if (op === '+' || op === '-') {
    const { ca, cb, scale } = alignPair(a, b)
    const res = op === '+' ? ca + cb : ca - cb
    return { ok: true, value: formatDecimal(res, scale) }
  }

  if (op === '*') {
    const res = a.coeff * b.coeff
    return { ok: true, value: formatDecimal(res, a.scale + b.scale) }
  }

  if (op === '/') {
    if (b.coeff === 0n) return { ok: false, error: '除数不能为 0' }
    const neg = (a.coeff < 0n) !== (b.coeff < 0n)
    const absA = a.coeff < 0n ? -a.coeff : a.coeff
    const absB = b.coeff < 0n ? -b.coeff : b.coeff
    // 目标保留 DIV_SCALE 位小数：先缩放，再半入五舍
    const shift = DIV_SCALE + b.scale - a.scale
    const factor = 10n ** BigInt(Math.abs(shift))
    const numerator = shift >= 0 ? absA * factor : absA
    const denominator = shift >= 0 ? absB : absB * factor
    let q = numerator / denominator
    const r = numerator % denominator
    if (r * 2n >= denominator) q += 1n
    const signedQ = neg && q !== 0n ? -q : q
    return { ok: true, value: formatDecimal(signedQ, DIV_SCALE) }
  }

  return { ok: false, error: '未知运算' }
}

/** 创建计算器初始状态。 */
export function createCalcState() {
  return {
    display: '0',
    expression: '',
    pendingOp: null,
    accumulator: null,
    overwrite: true,
    error: '',
    history: [],
    lastResult: '',
  }
}

function digitCount(str) {
  return String(str).replace(/[^0-9]/g, '').length
}

function pushHistory(history, expr, result) {
  return [{ expr, result }, ...history].slice(0, MAX_HISTORY)
}

/**
 * 响应计算器按键并推进不可变状态（内部实现）。
 * @param {ReturnType<typeof createCalcState>} state
 * @param {string} token '0'-'9' | '.' | '+' | '-' | '*' | '/' | '=' | 'C' | 'BACKSPACE' | 'NEGATE' | 'PERCENT'
 */
function applyCalcInputStep(state, token) {
  if (token === 'C') {
    return {
      ...createCalcState(),
      history: state.history,
    }
  }

  // 出错状态只接受数字、小数点或清零，输入数字时自动复位
  if (state.error) {
    if (/^[0-9]$/.test(token) || token === '.') {
      const fresh = { ...createCalcState(), history: state.history }
      return applyCalcInput(fresh, token)
    }
    return state
  }

  if (/^[0-9]$/.test(token)) {
    if (state.overwrite) {
      return {
        ...state,
        display: token,
        overwrite: false,
        expression: state.pendingOp ? state.expression : '',
      }
    }
    if (digitCount(state.display) >= MAX_DISPLAY_DIGITS) return state
    const nextDisplay = state.display === '0' ? token
      : state.display === '-0' ? `-${token}`
        : `${state.display}${token}`
    return { ...state, display: nextDisplay }
  }

  if (token === '.') {
    if (state.overwrite) {
      return {
        ...state,
        display: '0.',
        overwrite: false,
        expression: state.pendingOp ? state.expression : '',
      }
    }
    if (state.display.includes('.')) return state
    return { ...state, display: `${state.display}.` }
  }

  if (token === 'BACKSPACE') {
    if (state.pendingOp && state.display === '' && state.accumulator !== null) {
      return {
        ...state,
        display: state.accumulator,
        pendingOp: null,
        accumulator: null,
        expression: '',
        overwrite: false,
      }
    }
    if (state.overwrite) return state
    const next = state.display.slice(0, -1)
    if (!next || next === '-') {
      return { ...state, display: '0', overwrite: true }
    }
    return { ...state, display: next }
  }

  if (token === 'NEGATE') {
    if (state.display === '' || state.display === '0' || state.display === '0.') return state
    const next = state.display.startsWith('-')
      ? state.display.slice(1)
      : `-${state.display}`
    return { ...state, display: next }
  }

  if (token === 'PERCENT') {
    if (state.display === '') return state
    let res
    if ((state.pendingOp === '+' || state.pendingOp === '-') && state.accumulator !== null) {
      // 200 + 10% -> 右操作数变成 200 * 10 / 100 = 20
      const base = computeDecimal(state.accumulator, '*', state.display)
      res = base.ok ? computeDecimal(base.value, '/', '100') : base
    } else {
      res = computeDecimal(state.display, '/', '100')
    }
    if (!res.ok) return { ...state, error: res.error, overwrite: true }
    return { ...state, display: res.value, overwrite: true, lastResult: res.value }
  }

  if (token in OP_SYMBOLS) {
    // 刚点过运算符、还在等第二个数：只切换运算符，不重复计算
    if (state.pendingOp && state.display === '' && state.accumulator !== null) {
      return {
        ...state,
        pendingOp: token,
        expression: `${formatCalcDisplay(state.accumulator)} ${OP_SYMBOLS[token]}`,
      }
    }
    const cleanDisplay = state.display.endsWith('.') ? state.display.slice(0, -1) : state.display
    if (state.pendingOp && state.display !== '' && !state.overwrite && state.accumulator !== null) {
      const res = computeDecimal(state.accumulator, state.pendingOp, cleanDisplay)
      if (!res.ok) {
        return {
          ...state,
          display: '0',
          expression: `${formatCalcDisplay(state.accumulator)} ${OP_SYMBOLS[state.pendingOp]} ${formatCalcDisplay(cleanDisplay)} =`,
          pendingOp: null,
          accumulator: null,
          overwrite: true,
          error: res.error,
        }
      }
      return {
        ...state,
        display: '',
        accumulator: res.value,
        pendingOp: token,
        expression: `${formatCalcDisplay(res.value)} ${OP_SYMBOLS[token]}`,
        overwrite: true,
        lastResult: res.value,
      }
    }
    return {
      ...state,
      display: '',
      accumulator: cleanDisplay,
      pendingOp: token,
      expression: `${formatCalcDisplay(cleanDisplay)} ${OP_SYMBOLS[token]}`,
      overwrite: true,
    }
  }

  if (token === '=') {
    if (!state.pendingOp || state.accumulator === null || state.display === '') return state
    const cleanDisplay = state.display.endsWith('.') ? state.display.slice(0, -1) : state.display
    const exprText = `${formatCalcDisplay(state.accumulator)} ${OP_SYMBOLS[state.pendingOp]} ${formatCalcDisplay(cleanDisplay)}`
    const res = computeDecimal(state.accumulator, state.pendingOp, cleanDisplay)
    if (!res.ok) {
      return {
        ...state,
        display: '0',
        expression: `${exprText} =`,
        pendingOp: null,
        accumulator: null,
        overwrite: true,
        error: res.error,
      }
    }
    return {
      ...state,
      display: res.value,
      expression: `${exprText} =`,
      pendingOp: null,
      accumulator: null,
      overwrite: true,
      error: '',
      history: pushHistory(state.history, exprText, res.value),
      lastResult: res.value,
    }
  }

  return state
}

/**
 * 响应计算器按键并推进不可变状态。
 *
 * **lastResult 是「这一步新算出来的结果」**（算出即自动复制要用）。
 *
 * 它只在产生结果的那一帧存在：下一次按键就被清掉。所以组件比对前后两帧的
 * lastResult，就知道「这一步是不是算出了东西」—— 不用去猜 display 变没变
 * （退格、改符号都会改 display，但那些不是「算出了结果」）。
 *
 * 算不出结果时（除数为 0 等）它保持为空：出错的那一步不复制。
 *
 * @param {ReturnType<typeof createCalcState>} state
 * @param {string} token '0'-'9' | '.' | '+' | '-' | '*' | '/' | '=' | 'C' | 'BACKSPACE' | 'NEGATE' | 'PERCENT'
 */
export function applyCalcInput(state, token) {
  const next = applyCalcInputStep(state, token)
  if (next.lastResult === state.lastResult) {
    return next.lastResult ? { ...next, lastResult: '' } : next
  }
  return next
}

/** 点击历史记录条目，将其结果填回屏幕。 */
export function applyHistoryValue(state, value) {
  const parsed = parseDecimal(value)
  if (!parsed) return state
  const normalized = formatDecimal(parsed.coeff, parsed.scale)
  return {
    ...state,
    display: normalized,
    error: '',
    overwrite: !state.pendingOp,
    expression: state.pendingOp ? state.expression : '',
  }
}

/** 给计算器屏幕数字加上千分位逗号，保留负号、小数点输入态和尾随小数零（复用权威 reportNumber）。 */
export function formatCalcDisplay(raw) {
  if (raw === '') return ''
  const s = String(raw ?? '0')
  if (!/^-?\d*(?:\.\d*)?$/.test(s)) return s
  const neg = s.startsWith('-')
  const body = neg ? s.slice(1) : s
  const dotIdx = body.indexOf('.')
  const intPart = (dotIdx === -1 ? body : body.slice(0, dotIdx)) || '0'
  const grouped = reportNumber(intPart)
  if (dotIdx === -1) return `${neg ? '-' : ''}${grouped}`
  const fracPart = body.slice(dotIdx + 1)
  return `${neg ? '-' : ''}${grouped}.${fracPart}`
}

const CN_DIGITS = ['零', '壹', '贰', '叁', '肆', '伍', '陆', '柒', '捌', '玖']
const CN_RADICES = ['', '拾', '佰', '仟']
const CN_SECTIONS = ['', '万', '亿']

function sectionToChinese(num) {
  // num in [0, 9999]
  let out = ''
  let zeroFlag = false
  const digits = [
    Math.floor(num / 1000),
    Math.floor((num % 1000) / 100),
    Math.floor((num % 100) / 10),
    num % 10,
  ]
  for (let i = 0; i < 4; i++) {
    const d = digits[i]
    if (d === 0) {
      if (out) zeroFlag = true
    } else {
      if (zeroFlag) {
        out += '零'
        zeroFlag = false
      }
      out += CN_DIGITS[d] + CN_RADICES[3 - i]
    }
  }
  return out
}

/**
 * 将数字转为人民币大写（精确到分，四舍五入，绝对值须小于 1 万亿）。
 * @param {string} raw
 * @returns {string}
 */
export function toChineseAmount(raw) {
  const parsed = parseDecimal(raw)
  if (!parsed) return ''

  const neg = parsed.coeff < 0n
  const absCoeff = neg ? -parsed.coeff : parsed.coeff

  // 缩放到「分」（scale = 2），半入五舍
  let cents
  if (parsed.scale <= 2) {
    cents = absCoeff * (10n ** BigInt(2 - parsed.scale))
  } else {
    const div = 10n ** BigInt(parsed.scale - 2)
    cents = absCoeff / div
    if ((absCoeff % div) * 2n >= div) cents += 1n
  }

  // 上限 1 万亿（9999,9999,9999.99 元）
  if (cents >= 100000000000000n) return ''
  if (cents === 0n) return '零元整'

  const yuan = cents / 100n
  const jiao = Number((cents % 100n) / 10n)
  const fen = Number(cents % 10n)

  let intText = ''
  if (yuan === 0n) {
    intText = '零元'
  } else {
    const s = yuan.toString()
    const groups = []
    for (let end = s.length; end > 0; end -= 4) {
      groups.push(Number(s.slice(Math.max(0, end - 4), end)))
    }
    let needZero = false
    for (let i = groups.length - 1; i >= 0; i--) {
      const val = groups[i]
      if (val === 0) {
        if (intText) needZero = true
      } else {
        if (needZero || (intText && val < 1000)) {
          intText += '零'
        }
        intText += sectionToChinese(val) + CN_SECTIONS[i]
        needZero = false
      }
    }
    intText += '元'
  }

  let fracText = ''
  if (jiao === 0 && fen === 0) {
    fracText = '整'
  } else {
    if (jiao > 0) fracText += `${CN_DIGITS[jiao]}角`
    else if (fen > 0) fracText += '零角'
    if (fen > 0) fracText += `${CN_DIGITS[fen]}分`
    else fracText += '整'
  }

  return `${neg ? '负' : ''}${intText}${fracText}`
}

/**
 * 将浮窗坐标限制在当前视口安全边距内，防止拖出屏幕外。
 */
export function clampCalcPosition(x, y, boxW, boxH, viewW, viewH, margin = 8) {
  const maxX = Math.max(margin, Math.round(viewW - boxW - margin))
  const maxY = Math.max(margin, Math.round(viewH - boxH - margin))
  return {
    x: Math.min(maxX, Math.max(margin, Math.round(x))),
    y: Math.min(maxY, Math.max(margin, Math.round(y))),
  }
}

/**
 * 计算器默认位置：紧邻居中 1280px 主壳层的右上外侧（与开关按钮对齐）。
 */
export function defaultCalcPosition(boxW, boxH, viewW, viewH, margin = 12) {
  const rawX = Math.round(viewW / 2 + 640 + margin)
  const rawY = 68
  return clampCalcPosition(rawX, rawY, boxW, boxH, viewW, viewH, margin)
}
