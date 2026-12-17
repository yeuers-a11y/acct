/**
 * 税务申报比对页的**纯展示逻辑**（不碰 DOM、不碰接口）。
 *
 * 页面本身只负责摆；哪些行归到哪一期、哪一组、怎么排序，放在这里，
 * 是想让「刷新之后顺序变了 / 分组跑了」这类问题能被单测钉住。
 */
import { reportNumber } from '../../utils/format.js'

/** 分组的固定顺序：先看账，再看表，最后看表内勾稽。 */
export const GROUP_ORDER = ['申报与账面', '税额', '申报表之间', '年度与季度', '表内勾稽']

const FORM_SHORT = {
  VAT_SME: '增值税',
  CIT_PREPAY: '所得税',
  CIT_ANNUAL: '所得税年报',
}

/**
 * 科目树摊平成多选下拉的选项：一行一个科目，带缩进。
 *
 * **汇总级科目也能选**（不是只给末级）：增值税那一项常常就挂在
 * 「应交增值税」底下，让人只能选末级等于逼他选到明细上 —— 而他要的是
 * 「这一项看哪棵子树」。
 */
export function subjectOptions(tree, depth = 0, out = []) {
  for (const node of tree || []) {
    out.push({
      code: node.code,
      name: node.name,
      // label 会被选中后原样贴到 tag 上，不能带缩进 —— 那会在 tag 前面
      // 空出一块全角空格，看着像缺了字。缩进只放 display（下拉列表里看）。
      label: `${node.code} ${node.name}`,
      display: `${'　'.repeat(depth)}${node.code} ${node.name}`,
    })
    if (node.children && node.children.length) subjectOptions(node.children, depth + 1, out)
  }
  return out
}

/**
 * 科目设置的编辑草稿。
 *
 * **原始值要留着。** 保存时只提交**改过的项**：把没动过的项也提交一遍，
 * 等于把当前生效值（多半是内置默认）写成一档「覆盖」，以后改了默认也
 * 不生效了 —— 而用户明明什么都没碰。
 */
export function settingsDraft(payload) {
  const items = (payload && payload.items) || []
  return items.map(item => ({
    key: item.key,
    name: item.name,
    hint: item.hint || '',
    caliber: item.caliber || 'net',
    codes: [...(item.codes || [])],
    original: [...(item.codes || [])],
    defaultCodes: [...(item.default_codes || [])],
    source: item.source || 'default',
  }))
}

/** 草稿里改过的项：``{key: [科目编码…]}``，没改的项不在里面。 */
export function changedItems(draft) {
  const out = {}
  for (const item of draft || []) {
    const before = [...(item.original || [])].sort().join('|')
    const after = [...(item.codes || [])].sort().join('|')
    if (before !== after) out[item.key] = [...(item.codes || [])]
  }
  return out
}

/** 设置页的年度选项：各年 + 「所有年度（通用）」那一档。 */
export function settingsYearOptions(payload) {
  const years = (payload && payload.years) || []
  return [
    { value: 0, label: '所有年度（通用）' },
    ...years.map(year => ({ value: year, label: `${year} 年` })),
  ]
}

/** 税额项：增值税取科目余额、附加税取计提数，和损益项的净额不是一回事。 */
const TAX_ITEM_KEYS = new Set(['vat', 'surcharge'])

// 口径徽章文案：科目余额（增值税）、计提（附加税）与净额（损益项）。
export function caliberLabel(caliber) {
  if (caliber === 'balance') return '余额口径'
  return caliber === 'accrual' ? '计提口径' : '净额口径'
}

/**
 * 科目设置按组排：**税额项在前，损益项在后**。
 *
 * **为什么分组**：11 项平铺一条长龙，扫一遍分不清哪些是算税的、哪些是算利润的
 * —— 而这两类项的口径根本不同（计提 vs 净额），混在一起最容易配错。
 */
export function settingsGroups(items) {
  const list = items || []
  const out = []
  const tax = list.filter(item => TAX_ITEM_KEYS.has(item.key))
  const profit = list.filter(item => !TAX_ITEM_KEYS.has(item.key))
  if (tax.length) {
    out.push({
      key: 'tax',
      title: '税额项',
      desc: '增值税取科目余额，附加税取计提数',
      items: tax,
    })
  }
  if (profit.length) {
    out.push({
      key: 'profit',
      title: '损益项',
      desc: '与申报表逐项对账的收入、成本与费用',
      items: profit,
    })
  }
  return out
}

/** 档案里那张表叫什么（只用于列表标签，完整名称在 form_name 里）。 */
export function formShort(form) {
  return FORM_SHORT[form] || '其他'
}

/** 属期文案。`year=0` 是服务端「没认出属期」的记号。 */
export function periodText(row) {
  if (!row || !row.year) return '属期不明'
  return row.quarter ? `${row.year} 年第 ${row.quarter} 季度` : `${row.year} 年度`
}

/**
 * 比对提示分两类：
 *
 * * **账面/申报表之间的比对受阻**（缺期间、缺季度）—— 必须常驻，因为读者
 *   据此知道「这一项为什么没比」；
 * * **单份 PDF 的解析提示**（某一行没读到金额）—— 档案里逐份能看，页面上
 *   只报条数，别让九行同类灰字把差异清单顶下去。
 */
export function isFilingNotice(text) {
  return /\.pdf[)）]?：/.test(String(text || ''))
}

export function splitNotices(notices = []) {
  const blockers = []
  let filingCount = 0
  for (const text of notices) {
    if (isFilingNotice(text)) filingCount += 1
    else blockers.push(text)
  }
  return { blockers, filingCount }
}

/**
 * 一行比对的三种状态。**不能只看 diff**：
 *
 * * `diff` —— 两边都有数且不等；
 * * `same` —— 两边都有数且相等；
 * * `gap`  —— 有一边的数没读到（缺数）。缺数**不是 0**，必须单独说；
 * * `single` —— 只有一边有数，且空的那边没有标签：这种行本来就不参与差额计算。
 */
export function rowState(row) {
  const empty = (value) => value === null || value === undefined || value === ''
  const leftEmpty = empty(row?.left)
  const rightEmpty = empty(row?.right)
  if (leftEmpty !== rightEmpty) {
    const missingLabel = leftEmpty ? row.left_label : row.right_label
    return missingLabel ? 'gap' : 'single'
  }
  if (leftEmpty) return 'gap'
  return row.is_diff ? 'diff' : 'same'
}

/**
 * 是否该进「只看需核对」：有差额，**或者**有一侧没读到金额。
 *
 * 只看 `is_diff` 会把缺数行一起藏掉 —— 那等于把「没读到数」伪装成「对上了」，
 * 是这张表最不能犯的错。单边行本来就不参与差额，不算需核对。
 */
export function needsAttention(row) {
  const state = rowState(row)
  return state === 'diff' || state === 'gap'
}

/** 差额的正号。负号在数字里，零不带号。 */
export function diffSign(value) {
  if (value === null || value === undefined || value === '') return ''
  const number = Number(value)
  return Number.isFinite(number) && number > 0 ? '+' : ''
}

/**
 * 金额文案：千分位 + **补足两位小数**。
 *
 * 后端 `_money(Decimal("0"))` 会给出 `"0"`，和同一列里的 `"1,234.56"` 参差；
 * 这里只补 0 到两位，**不截断**多于两位的精度（账上真有三位的，原样露出）。
 */
export function moneyText(value) {
  if (value === null || value === undefined || value === '') return '—'
  const text = String(value).trim()
  if (!/^-?\d+(\.\d+)?$/.test(text)) return text
  if (Number(text) === 0) return '0.00'
  const [int, frac = ''] = text.split('.')
  if (frac.length >= 2) return reportNumber(text)
  return reportNumber(`${int}.${(frac + '00').slice(0, 2)}`)
}

/** 同年内：年度（quarter=null）排在四个季度之后。 */
function quarterRank(quarter) {
  return quarter == null ? 0 : quarter
}

/**
 * 比对行 → 按属期、按分组的两层结构。
 *
 * 属期**新的在前**：这张表是拿来核最近几期的；老年度排在后面，但计数仍
 * 在每一节的表头上，不会因为折叠/滚动就看不见。
 *
 * 只传 all rows，内部按 `onlyDiff` 决定每节露几行；每节的 `rowCount` /
 * `diffCount` 始终是**这一期全部行**的计数，切到「只看有差异」时表头还能
 * 说「3 项差异 · 共 5 项」。
 *
 * @param {Array} rows 接口返回的 rows
 * @param {boolean} onlyDiff 只看有差额
 */
export function compareSections(rows = [], onlyDiff = false) {
  const periods = new Map()

  for (const row of rows) {
    const key = `${row.year ?? 0}|${row.quarter ?? ''}`
    let period = periods.get(key)
    if (!period) {
      period = {
        key,
        year: row.year ?? 0,
        quarter: row.quarter ?? null,
        period: row.period || periodText(row),
        rowCount: 0,
        diffCount: 0,
        gapCount: 0,
        rows: [],
        groups: new Map(),
      }
      periods.set(key, period)
    }
    period.rowCount += 1
    period.rows.push(row)
    if (row.is_diff) period.diffCount += 1
    if (rowState(row) === 'gap') period.gapCount += 1

    let group = period.groups.get(row.group)
    if (!group) {
      group = { name: row.group, rowCount: 0, diffCount: 0, gapCount: 0, rows: [] }
      period.groups.set(row.group, group)
    }
    group.rowCount += 1
    group.rows.push(row)
    if (row.is_diff) group.diffCount += 1
    if (rowState(row) === 'gap') group.gapCount += 1
  }

  const groupRank = (name) => {
    const index = GROUP_ORDER.indexOf(name)
    return index < 0 ? GROUP_ORDER.length : index
  }

  return [...periods.values()]
    .sort((a, b) => (b.year - a.year) || (quarterRank(b.quarter) - quarterRank(a.quarter)))
    .map((period) => {
      const groups = [...period.groups.values()]
        .sort((a, b) => groupRank(a.name) - groupRank(b.name))
        .map((group) => (onlyDiff ? { ...group, rows: group.rows.filter(needsAttention) } : group))
        .filter((group) => group.rows.length)
      const visible = onlyDiff ? period.rows.filter(needsAttention) : period.rows
      return { ...period, rows: visible, groups }
    })
    .filter((period) => period.rows.length)
}

/** 页首结论条用到的计数。 */
export function summarize(result, declarations = []) {
  const rows = result?.rows || []
  const states = rows.map(rowState)
  const latest = declarations.reduce(
    (newest, row) => (row.uploaded_at && row.uploaded_at > newest ? row.uploaded_at : newest),
    '',
  )
  return {
    rowCount: rows.length,
    diffCount: Number(result?.diff_count || 0),
    gapCount: states.filter((state) => state === 'gap').length,
    // 「项数 − 差额 − 缺数」不等于「相等数」：税额组每季还有不参与差额的单边行。
    singleCount: states.filter((state) => state === 'single').length,
    periodCount: new Set(rows.map((row) => row.period)).size,
    declarationCount: declarations.length,
    latestUploaded: latest,
  }
}

/** 属期表头右侧的结论：差额优先，其次缺数；都没有才说「无差异」。 */
export function periodBadge(period) {
  const parts = []
  if (period?.diffCount) parts.push(`${period.diffCount} 项差额`)
  if (period?.gapCount) parts.push(`${period.gapCount} 项缺数`)
  return parts.length ? parts.join(' · ') : '无差异'
}
