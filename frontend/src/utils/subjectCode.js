/** 科目编码规则 + 自动接号。跟柠檬云的「科目编码规则：4-3-2-2」同一套想法。 */

/* 拼音字典有 300KB（gzip 后 138 KB，是全站最大的单个资源），
   只有真的要用拼音首字母搜「kcxj」时才需要它。
   所以它既不挂在首屏的关键路径上，也**不在「打开面板」时就加载** ——
   2026-10-24 性能审计：原来只要点进任意一个科目格就动态 import 整个
   pinyin-pro，于是「进凭证页点一行」就等于强制下发 138 KB + 解析 306 KB JS。
   而绝大多数人根本不用拼音首字母搜索（他们按编码或中文名找）。
   现在改成**打字打到字母才拉**：见 needsPinyin()。 */

/**
 * 这串输入**可能**要用到拼音首字母吗？
 *
 * 判据是「含 ASCII 字母」：
 *   * 「kcxj」「zh」这类首字母缩写 → 需要 → 拉字典；
 *   * 「1001」「2202」这类编码 → **不需要**（编码是直接前缀匹配，
 *     走的是 ``code.includes(k)`` 那条路，与拼音无关）；
 *   * 「库存」「现金」这类中文 → 不需要（走 ``name.includes(k)``）。
 *
 * 编码里带字母的情形（「5a01」）会误判成「需要」—— 代价只是多下一次
 * 字典，不影响正确性。而反过来「用纯数字拼音首字母搜索」是不存在的用法，
 * 所以这个方向上的误判代价为零。
 */
export function needsPinyin(keyword) {
  return /[a-zA-Z]/.test(String(keyword || ''))
}


/** '4-2-2-2' -> [4, 2, 2, 2]；写坏了就退回 4-2-2-2，别让新增科目整个卡住。 */
export function parseRule(rule) {
  const parts = String(rule || '').split('-').map((n) => {
    const text = n.trim()
    return /^\d+$/.test(text) ? Number(text) : NaN
  })
  return parts.length && parts.every((n) => n > 0 && n <= 8) ? parts : [4, 2, 2, 2]
}

/** 第几级该占几位：超出规则长度就按最后一段算（允许继续往下加细） */
export function segmentOf(rule, level) {
  const seg = parseRule(rule)
  return seg[Math.min(level, seg.length) - 1]
}

/**
 * 接下一个编码：父编码 + 递增序号，序号按本级该占的位数补零。
 *   规则 4-2-2-2、父 1002、已有 100201/100202/100203 → 100204
 * 没有父科目就在一级里接下一个空号（1001、1002…）。
 *
 * 序号不是「子节点个数 + 1」，而是**在现有子编码里找最大号再加一**：
 * 中间删过一个科目时，按个数接号会直接撞上已存在的编码。
 *
 * 注意 children 要用树上的嵌套结构，不能按 parent_id 过滤 ——
 * /subjects 返回的树节点里没有 parent_id，按它过滤会一个子节点都找不到，
 * 每次新增都从 01 重新开始。
 *
 * 当前段排满后返回空串，像连续接号一样交给用户自己敲；不能截掉最高位再
 * 回绕到 00。
 */
export function nextCode(rule, parent, tree) {
  const level = parent ? (parent.level || 1) + 1 : 1
  const width = segmentOf(rule, level)
  const pad = (n) => {
    const text = String(n)
    return text.length <= width ? text.padStart(width, '0') : ''
  }

  if (!parent) {
    let max = 0
    for (const t of tree || []) {
      const c = String(t.code)
      // **只看一级科目**：传进来的树是摊平的，里头还有 1122040206 这种十位的号，
      // 拿它接号会接出 '0602' 这种废号（用户 2026-11-08 在弹窗里见到的就是这个）。
      // 有 level 就认 level，没有才按「本级该占几位」数位数。
      const isRoot = t.level != null ? Number(t.level) === 1 : c.length === width
      if (isRoot && /^\d+$/.test(c)) max = Math.max(max, parseInt(c, 10))
    }
    return pad(Math.max(max + 1, 1001))
  }

  let max = 0
  for (const c of parent.children || []) {
    const tail = String(c.code).slice(String(parent.code).length)
    if (/^\d+$/.test(tail)) max = Math.max(max, parseInt(tail, 10))
  }
  const tail = pad(Math.max(max + 1, 1))
  return tail ? String(parent.code) + tail : ''
}

/**
 * 连续建科目时的「下一个编码」：**同级最大的那个号加一**。
 *
 *   1101 底下已经有 110110、110111 → 下一个 110112
 *
 * 为什么不按「刚建好的那个 + 1」：人跳号建了 110105（110110 还在），
 * 按 110105 + 1 接着接，下一个就是 110106 —— 那一号可能早就有了。
 *
 * 位数跟着**刚建好的那个号**走（110111 → 末段两位 → 110112）：
 * 规则只管「第几级占几位」，人自己也能改编码；接号要接得跟人刚用的那一串同形。
 * 末段排满了（同级最大 110199 → 110200 越了位）就接不了：返回空串，
 * 让人自己敲。
 *
 * @param parent      上级科目；新建一级科目时传 null
 * @param siblings    同级科目（父的 children；一级科目传根节点数组）
 * @param createdCode 刚建好的那个编码
 */
export function nextSiblingCode(parent, siblings, createdCode) {
  const prefix = parent ? String(parent.code) : ''
  const code = String(createdCode ?? '')
  if (!code.startsWith(prefix)) return ''
  const tail = code.slice(prefix.length)
  if (!tail || !/^\d+$/.test(tail)) return ''

  let max = 0
  const take = (c) => {
    const s = String(c ?? '')
    if (!s.startsWith(prefix)) return
    const t = s.slice(prefix.length)
    if (/^\d+$/.test(t)) max = Math.max(max, parseInt(t, 10))
  }
  for (const s of siblings || []) take(s.code)
  take(code)

  const next = String(max + 1)
  if (next.length > tail.length) return ''      // 这一段排满了，接不了下一号
  return prefix + next.padStart(tail.length, '0')
}

/**
 * 新增科目时，人**指着**的那个**已有**科目是哪个。
 *
 * 「指着」有两种来法：
 *   · 敲进去的号**已经存在**（11220402 就是一个已有的下级科目）
 *   · 什么都没敲，但在面板里点了那一行
 *
 * 判出来的那个科目当**上级**，新科目的编码由系统另接一个没用过的 ——
 * 人指的号已经存在，拿它当新科目的编码，保存必被服务端拒（编码重复）。
 *
 * 敲了号就以号为准：那个号**不存在**时，它是「我要照这个新号建一个」，
 * 不是上级（返回 null，弹窗照旧把号留在编码格里）。
 *
 * @param subjects 全量科目（摊平的也行，认 code 就行）
 * @param typed    人敲进去的那串字
 * @param contextCode 人在面板里点过的那一行的编码
 */
export function pointedSubject(subjects, typed, contextCode) {
  const hit = (code) =>
    (subjects || []).find((s) => String(s.code) === String(code ?? '').trim()) || null
  const t = String(typed ?? '').trim()
  const c = String(contextCode ?? '').trim()
  if (t && /^\d+$/.test(t)) return hit(t)
  return c ? hit(c) : null
}

const _py = new Map()
/** 科目名 → 拼音首字母（库存现金 → kcxj）。搜「kcxj」就能搜到。
 *  字典还没加载完就先按「没有首字母」处理，等它到位后同一串输入照样出结果。 */
export function initials(name) {
  const key = String(name || '')
  if (_py.has(key)) return _py.get(key)
  let out = ''
  try {
    out = _loaded?.(key, { pattern: 'first', toneType: 'none', type: 'array' })
      ?.map((c) => (/[a-zA-Z]/.test(c) ? c.toLowerCase() : '')).join('') || ''
  } catch {
    out = ''
  }
  _py.set(key, out)
  return out
}
let _loaded = null
export function ensurePinyin() {
  if (_loaded) return Promise.resolve(_loaded)
  return import('pinyin-pro').then((m) => {
    _loaded = m.pinyin
    _py.clear()          // 字典到位后把之前「查不到首字母」的缓存作废
    return _loaded
  }).catch(() => null)
}

/** 名称 / 编码 / 拼音首字母，三样都能搜到 —— 柠檬云搜索框里写的就是这三样。 */
export function matchSubject(s, kw) {
  if (!kw) return true
  const k = kw.trim().toLowerCase()
  if (!k) return true
  return String(s.code).toLowerCase().includes(k)
    || String(s.name).toLowerCase().includes(k)
    || initials(s.name).includes(k)
}

/**
 * 科目类别的**唯一**中文名。
 *
 * 五个类别用的是**简称**（EQUITY → 「权益」），不是准则里的正式表述
 * 「所有者权益」。它们只出现在科目选择器页签、科目树/导入表的类别列、
 * 新增科目的类别下拉和期初分组上 —— 全是页面上空间紧张的地方，
 * 「所有者权益」四个字会把页签撑得比别的宽一大截。
 *
 * **正式表述另有其人，别在这里统一。** 资产负债表里的
 * 「负债和所有者权益（或股东权益）总计」是《小企业会计准则》的行次名称，
 * 由 `reports/builtin_reports.py` 写死，走的是另一套文案（见 ReportView
 * 的注释）。所以同一个类别在「选科目的页签」上叫权益、在「报表的行次」
 * 上叫所有者权益，是**有意如此**，不是没统一的漏网之鱼。
 *
 * 这里曾经反过来统一成「所有者权益」（就为了消掉上面那个「两个名字」），
 * 结果是页签变宽、ui_subject.mjs 里按「权益」断言的那条验收一直是红的。
 * 代价选小的那个：要窄就窄，报表里的正式名称一个字不动。
 */
export const CATEGORY_LABEL = {
  ASSET: '资产', LIABILITY: '负债', EQUITY: '权益', COST: '成本', PROFIT: '损益'
}
/** 类别在页面上出现的顺序（会计恒等式：资产 = 负债 + 所有者权益 + 损益） */
export const CATEGORY_ORDER = ['ASSET', 'LIABILITY', 'EQUITY', 'COST', 'PROFIT']
/** 类别 → 该类科目的常规余额方向，顶层新增科目时给个默认值 */
export const CATEGORY_DEFAULT_DIRECTION = {
  ASSET: 'DEBIT', COST: 'DEBIT', LIABILITY: 'CREDIT', EQUITY: 'CREDIT', PROFIT: 'CREDIT'
}
