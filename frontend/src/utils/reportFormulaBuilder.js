/**
 * 报表可视化公式设计器的纯计算逻辑。
 *
 * 把「公式串 ↔ 表单状态」「列口径默认匹配」「公式引用格提取」「可读中文解释」
 * 与「本地口径/语法预检」收拢在一个纯模块里，有两个目的：
 *   1. 让资产负债表/利润表里最常见的多科目加减、带 {{年初}} 期间、以及非连续
 *      多格加减都能直接落入可视化配置，而不是动辄退回高级文本框；
 *   2. 纯函数可以在 Node 单测里把边界组合跑透，不靠人工逐格点测。
 */

export const MEASURE_OPTIONS = [
  { value: '期末余额', label: '期末余额' },
  { value: '期初余额', label: '期初余额' },
  { value: '本期金额', label: '本期金额' },
  { value: '本年累计', label: '本年累计' },
  { value: '本期借方', label: '本期借方' },
  { value: '本期贷方', label: '本期贷方' },
  { value: '借方累计', label: '借方累计' },
  { value: '贷方累计', label: '贷方累计' },
]

export const PERIOD_OPTIONS = [
  { value: '{{本期}}', label: '本期（默认）' },
  { value: '{{年初}}', label: '年初' },
  { value: '{{上期}}', label: '上期' },
  { value: '{{年末}}', label: '年末' },
]

const SUPPORTED_PERIODS = new Set(PERIOD_OPTIONS.map((p) => p.value))

/**
 * 与后端 builtin_reports.py::KIND_FOR 和 evaluate.py::KIND_MEASURES 保持同口径。
 * 点开空单元格或新增取数项时，按当前列口径预填取数项目和期间，避免用户
 * 盲选「期末余额」去填「年初余额 / 本年累计」列，等到点保存才撞后端 400。
 */
export const KIND_DEFAULT_SPEC = {
  BALANCE_CLOSING: { measure: '期末余额', period: '{{本期}}' },
  BALANCE_OPENING: { measure: '期初余额', period: '{{年初}}' },
  PERIOD_AMOUNT: { measure: '本期金额', period: '{{本期}}' },
  YTD_AMOUNT: { measure: '本年累计', period: '{{本期}}' },
  PERIOD_DEBIT: { measure: '本期借方', period: '{{本期}}' },
  PERIOD_CREDIT: { measure: '本期贷方', period: '{{本期}}' },
  FORMULA: { measure: '期末余额', period: '{{本期}}' },
}

export const KIND_ALLOWED_MEASURES = {
  BALANCE_CLOSING: ['期末', '期末余额'],
  BALANCE_OPENING: ['期初', '期初余额'],
  PERIOD_AMOUNT: ['本期金额', '本期余额'],
  YTD_AMOUNT: ['本年累计', '本年余额'],
  PERIOD_DEBIT: ['本期借方'],
  PERIOD_CREDIT: ['本期贷方'],
}

// 与后端 evaluate.py::KNOWN_MEASURES 一致：借方累计/贷方累计不属于任何固定列口径，不拦。
const KNOWN_CALIBER_MEASURES = new Set(Object.values(KIND_ALLOWED_MEASURES).flat())

export function defaultSubjectSpecForKind(colKind) {
  return { ...(KIND_DEFAULT_SPEC[colKind] || KIND_DEFAULT_SPEC.FORMULA) }
}

export function allowedMeasuresForKind(colKind) {
  return KIND_ALLOWED_MEASURES[colKind] || null
}

/** 列字母 <-> 列号（A=1, Z=26, AA=27），用于展开 A1:B5 区域供画布高亮。 */
export function colToNo(letters) {
  let n = 0
  for (const ch of String(letters || '').toUpperCase()) {
    n = n * 26 + (ch.charCodeAt(0) - 64)
  }
  return n
}

export function noToCol(colNo) {
  let n = Number(colNo) || 0
  let s = ''
  while (n > 0) {
    const r = (n - 1) % 26
    s = String.fromCharCode(65 + r) + s
    n = Math.floor((n - 1) / 26)
  }
  return s
}

/**
 * 归一化单格地址或数值字面量（用于条件分支与地址输入）。
 */
export function normalizeFormulaToken(value) {
  const text = String(value ?? '').trim()
  if (!text) return ''
  if (/^-?(?:\d+(?:\.\d+)?|\.\d+)$/.test(text)) return text
  if (/^\$?[A-Za-z]{1,3}\$?\d+$/.test(text)) return text.toUpperCase()
  return text
}

/** 构造空白的表单状态，供切换单元格或重置表单时复用。 */
export function createEmptyBuilderState(colKind = 'FORMULA') {
  const spec = defaultSubjectSpecForKind(colKind)
  return {
    subjectItems: [{ sign: '+', code: '', measure: spec.measure, period: spec.period }],
    rangeStart: '',
    rangeEnd: '',
    cellsSubMode: 'addsub',
    cellItems: [{ sign: '+', addr: '' }],
    leftRef: '',
    operator: '*',
    rightRef: '',
    conditionRef: '',
    conditionOp: '>',
    conditionValue: '0',
    whenTrue: '',
    whenFalse: '',
    advancedFormula: '',
  }
}

/**
 * 尝试把整条公式解析成「一个或多个科目取数项的加减组合」。
 * 容忍 `科目("1001","期末余额")` 与省函数名简写 `("1001","期末余额")`，
 * 也容忍第 3 参数的常用期间占位符（带或不带引号均识别，统一回标准占位符）。
 * 遇到自定义年份（如 2025 / "2025-12"）或混杂其它运算时返回 null，
 * 交由高级模式保留原公式，绝不悄悄丢失参数。
 */
function parseSubjectChain(src) {
  const itemPattern = /([+-])?\s*(?:科目)?\(\s*["']([^"']+)["']\s*,\s*["']([^"']+)["']\s*(?:,\s*([^(),]+?)\s*)?\)/gy
  const items = []
  let pos = 0
  const len = src.length
  while (pos < len) {
    while (pos < len && /\s/.test(src[pos])) pos++
    if (pos >= len) break
    itemPattern.lastIndex = pos
    const match = itemPattern.exec(src)
    if (!match) return null
    const sign = match[1] || '+'
    // 第 2 项起必须显式有 + 或 - 连接，避免把两个紧挨着的括号误当成加法
    if (items.length > 0 && !match[1]) return null
    const code = match[2].trim()
    const measure = match[3].trim()
    const rawPeriod = (match[4] || '').trim().replace(/^["']|["']$/g, '')
    const period = rawPeriod || '{{本期}}'
    if (!SUPPORTED_PERIODS.has(period)) return null
    items.push({ sign, code, measure, period })
    pos = itemPattern.lastIndex
  }
  return items.length ? items : null
}

/**
 * 尝试把整条公式解析成「单格引用或多格加减链」（如 C20、C2+C3-C4、$C$2+$C$3）。
 */
function parseCellAddSubChain(src) {
  const tokenPattern = /([+-])?\s*(\$?[A-Za-z]{1,3}\$?\d+)(?![A-Za-z0-9_\u4e00-\u9fff])/gy
  const items = []
  let pos = 0
  const len = src.length
  while (pos < len) {
    while (pos < len && /\s/.test(src[pos])) pos++
    if (pos >= len) break
    tokenPattern.lastIndex = pos
    const match = tokenPattern.exec(src)
    if (!match) return null
    if (items.length > 0 && !match[1]) return null
    items.push({
      sign: match[1] || '+',
      addr: match[2].toUpperCase(),
    })
    pos = tokenPattern.lastIndex
  }
  return items.length ? items : null
}

/**
 * 把公式字符串解析为可视化设计器模式与状态。
 * @returns {{ mode: 'subject'|'sum'|'cells'|'condition'|'advanced', state: object }}
 */
export function parseFormulaToBuilder(formula, colKind = 'FORMULA') {
  const state = createEmptyBuilderState(colKind)
  const src = String(formula || '').trim()
  if (!src) {
    return { mode: 'subject', state }
  }

  const subjects = parseSubjectChain(src)
  if (subjects) {
    state.subjectItems = subjects
    return { mode: 'subject', state }
  }

  const sumMatch = src.match(/^(?:合计|SUM)\(\s*(\$?[A-Za-z]{1,3}\$?\d+)\s*:\s*(\$?[A-Za-z]{1,3}\$?\d+)\s*\)$/i)
  if (sumMatch) {
    state.rangeStart = sumMatch[1].toUpperCase()
    state.rangeEnd = sumMatch[2].toUpperCase()
    return { mode: 'sum', state }
  }

  const mulDivMatch = src.match(/^(\$?[A-Za-z]{1,3}\$?\d+)\s*([*/])\s*(\$?[A-Za-z]{1,3}\$?\d+)$/i)
  if (mulDivMatch) {
    state.cellsSubMode = 'muldiv'
    state.leftRef = mulDivMatch[1].toUpperCase()
    state.operator = mulDivMatch[2]
    state.rightRef = mulDivMatch[3].toUpperCase()
    return { mode: 'cells', state }
  }

  const cellChain = parseCellAddSubChain(src)
  if (cellChain) {
    state.cellsSubMode = 'addsub'
    state.cellItems = cellChain
    return { mode: 'cells', state }
  }

  const condMatch = src.match(
    /^IF\(\s*(\$?[A-Za-z]{1,3}\$?\d+)\s*(<=|>=|<>|!=|=|<|>)\s*(-?(?:\d+(?:\.\d+)?|\.\d+))\s*,\s*([^,()]+?)\s*,\s*([^,()]+?)\s*\)$/i
  )
  if (condMatch) {
    state.conditionRef = condMatch[1].toUpperCase()
    state.conditionOp = condMatch[2] === '!=' ? '<>' : condMatch[2]
    state.conditionValue = condMatch[3]
    state.whenTrue = condMatch[4].trim()
    state.whenFalse = condMatch[5].trim()
    return { mode: 'condition', state }
  }

  state.advancedFormula = src
  return { mode: 'advanced', state }
}

/**
 * 由可视化设计器状态生成标准公式字符串。
 * 规则与后端 formula.py / builtin_reports.py 完全一致：
 *   · 科目取数在期间为 {{本期}} 时省略第 3 参数，其它期间输出无引号占位符（如 {{年初}}）；
 *   · 链式加减首项为 + 时省去前导 +，首项为 - 时保留 -。
 */
export function buildFormulaFromState(mode, state) {
  if (mode === 'subject') {
    const valid = (state.subjectItems || []).filter((item) => String(item.code || '').trim())
    if (!valid.length) return ''
    return valid.map((item, idx) => {
      const code = String(item.code).trim()
      const measure = String(item.measure || '期末余额').trim()
      const period = String(item.period || '{{本期}}').trim()
      const call = !period || period === '{{本期}}'
        ? `("${code}","${measure}")`
        : `("${code}","${measure}",${period})`
      const sign = item.sign === '-' ? '-' : '+'
      if (idx === 0) return sign === '-' ? `-${call}` : call
      return `${sign}${call}`
    }).join('')
  }

  if (mode === 'sum') {
    const start = normalizeFormulaToken(state.rangeStart)
    const end = normalizeFormulaToken(state.rangeEnd)
    if (!start || !end) return ''
    return `合计(${start}:${end})`
  }

  if (mode === 'cells') {
    if (state.cellsSubMode === 'muldiv') {
      const left = normalizeFormulaToken(state.leftRef)
      const right = normalizeFormulaToken(state.rightRef)
      if (!left || !right) return ''
      return `${left}${state.operator || '*'}${right}`
    }
    const valid = (state.cellItems || [])
      .map((item) => ({ sign: item.sign === '-' ? '-' : '+', addr: normalizeFormulaToken(item.addr) }))
      .filter((item) => item.addr)
    if (!valid.length) return ''
    return valid.map((item, idx) => {
      if (idx === 0) return item.sign === '-' ? `-${item.addr}` : item.addr
      return `${item.sign}${item.addr}`
    }).join('')
  }

  if (mode === 'condition') {
    const ref = normalizeFormulaToken(state.conditionRef)
    const val = normalizeFormulaToken(state.conditionValue)
    const whenTrue = normalizeFormulaToken(state.whenTrue)
    const whenFalse = normalizeFormulaToken(state.whenFalse)
    if (!ref || !val || !whenTrue || !whenFalse) return ''
    return `IF(${ref}${state.conditionOp || '>'}${val},${whenTrue},${whenFalse})`
  }

  return String(state.advancedFormula || '').trim()
}

/**
 * 去掉字符串字面量，防止引号内的内容（例如科目名称里恰巧出现 A1）被误识别成单元格地址。
 */
function stripStringLiterals(src) {
  let out = ''
  let quote = null
  for (let i = 0; i < src.length; i++) {
    const ch = src[i]
    if (quote) {
      if (ch === quote) quote = null
      out += ' '
      continue
    }
    if (ch === '"' || ch === "'") {
      quote = ch
      out += ' '
      continue
    }
    out += ch
  }
  return out
}

const MAX_HIGHLIGHT_RANGE_CELLS = 500

/**
 * 提取公式引用的所有单元格地址（归一化为无 $ 大写坐标，如 C2），
 * 用于在画布上实时高亮来源单元格。
 */
export function extractReferencedAddrs(formula) {
  const src = String(formula || '').trim()
  if (!src) return []
  const cleaned = stripStringLiterals(src)
  const addrs = new Set()

  // 先提取区域 A1:B5，展开出矩形范围内的每个坐标
  const rangeRe = /(\$?[A-Za-z]{1,3}\$?\d+)\s*:\s*(\$?[A-Za-z]{1,3}\$?\d+)/g
  let withoutRanges = cleaned
  let m
  while ((m = rangeRe.exec(cleaned)) !== null) {
    const p1 = m[1].replace(/\$/g, '').toUpperCase().match(/^([A-Z]+)(\d+)$/)
    const p2 = m[2].replace(/\$/g, '').toUpperCase().match(/^([A-Z]+)(\d+)$/)
    if (!p1 || !p2) continue
    const c1 = Math.min(colToNo(p1[1]), colToNo(p2[1]))
    const c2 = Math.max(colToNo(p1[1]), colToNo(p2[1]))
    const r1 = Math.min(Number(p1[2]), Number(p2[2]))
    const r2 = Math.max(Number(p1[2]), Number(p2[2]))
    const count = (c2 - c1 + 1) * (r2 - r1 + 1)
    if (count > 0 && count <= MAX_HIGHLIGHT_RANGE_CELLS) {
      for (let r = r1; r <= r2; r++) {
        for (let c = c1; c <= c2; c++) {
          addrs.add(`${noToCol(c)}${r}`)
        }
      }
    } else {
      // 超大区域只标起止两格，避免卡死渲染
      addrs.add(`${p1[1]}${p1[2]}`)
      addrs.add(`${p2[1]}${p2[2]}`)
    }
  }
  withoutRanges = cleaned.replace(rangeRe, ' ')

  // 再提取单个单元格地址（负前瞻避开函数名或标识符粘连）
  const cellRe = /(?<![A-Za-z0-9_\u4e00-\u9fff])\$?([A-Za-z]{1,3})\$?(\d+)(?![A-Za-z0-9_\u4e00-\u9fff])/g
  while ((m = cellRe.exec(withoutRanges)) !== null) {
    addrs.add(`${m[1].toUpperCase()}${m[2]}`)
  }
  return [...addrs]
}

const PERIOD_SHORT = {
  '{{本期}}': '',
  '{{年初}}': '年初',
  '{{上期}}': '上期',
  '{{年末}}': '年末',
}

/**
 * 把公式翻译成财务一眼能看懂的中文摘要。
 * subjectMap: Map<code, { code, name }>
 * addrMap: Map<addr, { addr, rowLabel, colLabel }>
 */
export function describeFormula(formula, { subjectMap = new Map(), addrMap = new Map() } = {}) {
  const src = String(formula || '').trim()
  if (!src) return '未配置公式（留空）'

  const parsed = parseFormulaToBuilder(src)
  if (parsed.mode === 'subject') {
    const parts = parsed.state.subjectItems.map((item, idx) => {
      const subj = subjectMap.get(item.code)
      const name = subj ? `${item.code} ${subj.name}` : item.code
      const periodTag = PERIOD_SHORT[item.period] ? `·${PERIOD_SHORT[item.period]}` : ''
      const body = `${name}（${item.measure}${periodTag}）`
      if (idx === 0) return item.sign === '-' ? `− ${body}` : body
      return item.sign === '-' ? ` − ${body}` : ` + ${body}`
    })
    return `取科目：${parts.join('')}`
  }

  if (parsed.mode === 'sum') {
    const startKey = parsed.state.rangeStart.replace(/\$/g, '')
    const endKey = parsed.state.rangeEnd.replace(/\$/g, '')
    const startInfo = addrMap.get(startKey)
    const endInfo = addrMap.get(endKey)
    const startText = startInfo?.rowLabel ? `${startKey}（${startInfo.rowLabel}）` : startKey
    const endText = endInfo?.rowLabel ? `${endKey}（${endInfo.rowLabel}）` : endKey
    return `区域合计：${startText} 至 ${endText}`
  }

  if (parsed.mode === 'cells') {
    if (parsed.state.cellsSubMode === 'muldiv') {
      const l = parsed.state.leftRef.replace(/\$/g, '')
      const r = parsed.state.rightRef.replace(/\$/g, '')
      const op = parsed.state.operator === '*' ? '×' : '÷'
      const lName = addrMap.get(l)?.rowLabel ? `${l}（${addrMap.get(l).rowLabel}）` : l
      const rName = addrMap.get(r)?.rowLabel ? `${r}（${addrMap.get(r).rowLabel}）` : r
      return `单元格计算：${lName} ${op} ${rName}`
    }
    const items = parsed.state.cellItems
    if (items.length === 1 && items[0].sign === '+') {
      const k = items[0].addr.replace(/\$/g, '')
      const label = addrMap.get(k)?.rowLabel
      return label ? `引用单元格：${k}（${label}）` : `引用单元格：${k}`
    }
    const shown = items.slice(0, 4).map((item, idx) => {
      const k = item.addr.replace(/\$/g, '')
      const label = addrMap.get(k)?.rowLabel
      const text = label ? `${k}(${label})` : k
      if (idx === 0) return item.sign === '-' ? `−${text}` : text
      return item.sign === '-' ? ` − ${text}` : ` + ${text}`
    }).join('')
    const extra = items.length > 4 ? ` …共 ${items.length} 格` : ''
    return `多格加减：${shown}${extra}`
  }

  if (parsed.mode === 'condition') {
    const s = parsed.state
    return `条件判断：若 ${s.conditionRef} ${s.conditionOp} ${s.conditionValue}，则取 ${s.whenTrue}，否则取 ${s.whenFalse}`
  }

  const refs = extractReferencedAddrs(src)
  return refs.length ? `自定义公式（引用 ${refs.length} 个单元格）` : '自定义公式'
}

/**
 * 保存前本地快速预检：检查括号/引号配平与列口径一致性。
 * 只做实时提示辅助，最终合法性仍以后端保存接口为准。
 * @returns {Array<{ level: 'error'|'warning', text: string }>}
 */
export function checkFormulaIssues(formula, colKind = 'FORMULA') {
  const src = String(formula || '').trim()
  if (!src) return []
  const issues = []

  // 1. 引号与括号配平检查
  let quote = null
  let depth = 0
  let parenBroken = false
  for (let i = 0; i < src.length; i++) {
    const ch = src[i]
    if (quote) {
      if (ch === quote) quote = null
      continue
    }
    if (ch === '"' || ch === "'") {
      quote = ch
      continue
    }
    if (ch === '(') depth++
    else if (ch === ')') {
      depth--
      if (depth < 0) parenBroken = true
    }
  }
  if (quote) {
    issues.push({ level: 'error', text: '公式中的引号未闭合，保存时会被拦截。' })
  }
  if (parenBroken || depth !== 0) {
    issues.push({ level: 'error', text: '公式中的括号未配平，请检查左右括号数量。' })
  }

  // 2. 科目取数口径与列口径一致性预检（与后端 caliber_conflicts 同口径）
  const allowed = allowedMeasuresForKind(colKind)
  if (allowed) {
    const callRe = /(?:科目)?\(\s*["'][^"']+["']\s*,\s*["']([^"']+)["']/g
    const conflicts = new Set()
    let m
    while ((m = callRe.exec(src)) !== null) {
      const measure = m[1].trim()
      if (KNOWN_CALIBER_MEASURES.has(measure) && !allowed.includes(measure)) {
        conflicts.add(measure)
      }
    }
    if (conflicts.size) {
      issues.push({
        level: 'warning',
        text: `公式用了「${[...conflicts].join('、')}」，与当前列口径（允许：${allowed.join(' / ')}）不一致；保存时会被拒绝。请改取数项目，或先将列口径设为「按单元格公式」。`,
      })
    }
  }

  return issues
}
