/**
 * 导航结构：顶部模块 → 左侧二级菜单。
 *
 * 这里只描述「菜单长什么样」，路由仍然是 router/index.js 里那份。
 * 两边用 route name 对齐 —— 加页面时两边都要加，漏了一边菜单就少一项，
 * 路由仍然能直接敲地址栏进得去，所以那种漏网很难在测试里被发现。
 */
import {
  Collection, Connection, DataAnalysis, DataBoard, Document, Files, Folder, Grid, List,
  Notebook, Printer, Setting, Sort, Tickets, TrendCharts, Upload, User, Coin,
  CopyDocument,
  CircleCheck, Lock, Calendar, Bell, Tools, Stamp,
} from '@element-plus/icons-vue'

/**
 * 模块的**分类**。顶栏那排模块按钮按它分段，侧栏也按它分段 ——
 * 两边共用这一份，分类名各写各的就会漂（「日常账务」在一处叫「日常」，
 * 另一处叫「记账」，人还以为是两个模块）。
 */
export const NAV_GROUPS = [
  { key: 'daily', title: '日常账务' },
  { key: 'setup', title: '基础设置' },
  { key: 'admin', title: '管理与扩展' },
]

export const NAV = [
  {
    key: 'voucher',
    title: '凭证处理',
    icon: Tickets,
    group: 'daily',
    // 点顶部模块就落到这一页：凭证处理 → 凭证，账簿报表 → 明细账，
    // 基础资料 → 账套管理。没写 landing 的取第一项。
    landing: 'vouchers',
    items: [
      // 「凭证」改叫「填制凭证」：这一项是**手工一张张填**凭证，
      // 而下面还有「发票导入」与「流水对账」两个**从外部单据生成**凭证的入口。
      // 三个都叫「凭证」的话，侧栏上分不清哪个是手工、哪个是导入。
      { name: 'vouchers', title: '填制凭证', icon: Document },
      // 这两个是偶尔才用一次的批量工具，不占侧栏常驻位置。路由照旧，
      // 菜单里拿 hidden 过滤掉；title 仍留在 NAV 里，标签页标题才认得出。
      { name: 'voucher-organize', title: '整理凭证', icon: Sort, hidden: true },
      { name: 'voucher-import', title: '凭证导入', icon: Upload, hidden: true },
      { name: 'invoice-import', title: '发票导入', icon: Tickets },
      // 流水对账与发票导入是**同级**的两个功能：一个读发票，一个读银行对账单，
      // 两者通过「发票的结算科目」互相配合（发票按金额+收支方向命中流水后，
      // 结算科目自动跟到那个账户上）。放在发票导入与期末结账之间 ——
      // 它的产出（凭证）也归到「填制凭证」那一条线上。
      { name: 'flow-reconciliation', title: '流水对账', icon: Coin },
      // 结账是录完凭证之后的下一步，跟着「凭证」这一条线走最顺；
      // 原来它跟打印模板混在一个「期末与输出」模块里，两件事互不相干。
      { name: 'periods', title: '期末结账', icon: CircleCheck },
      // 批量打印：结完账之后要把一整年的凭证印出来，按一个月一个月点
      // 「打印」太慢（用户 2026-11-21 批注）。它跟「打印模板」是平级的两件事，
      // 所以图标用 CopyDocument，不用那边已经在用的 Printer。
      { name: 'batch-print', title: '批量打印', icon: CopyDocument },
    ],
  },
  {
    key: 'ledger',
    title: '账簿报表',
    icon: DataAnalysis,
    group: 'daily',
    // 落地页改成**数据看板**：这一模块是「看数」，看板是看数的那一屏总览，
    // 明细账、总账、报表是它的展开。落地页与侧栏第一项必须是同一个
    // （liftLanding 会把落地页顶到第一位），两处指着不同的地方，
    // 读者点顶栏模块时得先在侧栏里找一下自己到了哪。
    landing: 'dashboard',
    items: [
      // 这一页叫「数据看板」（用户 2026-11-24 改名，原叫「工作台」）：
      // 一屏看完这本账的收入、费用、构成与同比。
      // 排在最前是因为它是这一模块的入口；明细账之类是往深里看。
      { name: 'dashboard', title: '数据看板', icon: DataBoard },
      // 明细账排第二（用户 2026-11-24）：这一模块最常看的是「一笔一笔的明细」，
      // 紧跟在总览后面 —— 数据看板先给形状，明细账再给逐笔。
      { name: 'detail-ledger', title: '明细账', icon: List },
      // 菜单里只叫「余额表」（用户 2026-11-21：「去掉科目」）——
      // 页内标题、打印与导出文件名仍是「科目余额表」，那是报表的正式名字。
      { name: 'balance', title: '余额表', icon: Grid },
      { name: 'general-ledger', title: '总账', icon: Notebook },
      { name: 'reports', title: '报表', icon: TrendCharts },
    ],
  },
  {
    key: 'master',
    title: '基础资料',
    icon: Files,
    group: 'setup',
    landing: 'books',
    items: [
      { name: 'subjects', title: '科目表', icon: Collection },
      { name: 'books', title: '账套管理', icon: Folder },
      { name: 'openings', title: '期初余额', icon: Coin },
      { name: 'print-templates', title: '打印模板', icon: Printer },
    ],
  },
  {
    // 拓展功能：**管理员逐个授权**才看得见的那些能力。它们不是记账流程的
    // 一环（所以不放在「凭证处理」里 —— 用户 2026-11-22 明确要求挪出来），
    // 也不只有管理员能用（所以不并进「系统管理」）。
    //
    // 整个模块在没授权的人那里会被 ``visibleNav`` 过滤掉 —— 一个空模块不会
    // 在侧栏里留一段孤零零的标题。
    key: 'extensions',
    title: '拓展功能',
    icon: Tools,
    group: 'admin',
    landing: 'sharedcard',
    items: [
      // 共享卡对账：**同一个银行账户在两本账里记成两个科目**时，
      // 靠这一页把它们接成一张卡（卡只有一份对账单）。
      //
      // `requires` 是**逐功能授权**（授权名单在「系统管理 → 用户与授权」里
      // 逐个点名）：没授权的人侧栏里不摆这一项 —— 那时它点进去也只会得到
      // 一句「共享卡对账不可用」。
      { name: 'sharedcard', title: '共享卡对账', icon: DataAnalysis, requires: 'sharedcard' },
      // 周期记账：每月固定支出与跨期摊销。同样逐个授权：没点名的人看不见，
      // 接口也一律 404。
      { name: 'periodic', title: '周期记账', icon: Calendar, requires: 'periodic' },
      // 税务申报比对：看申报给税局的数与账上差在哪。**不设逐人授权** ——
      // 它就是这本账的底稿，有这本账的权限就能看。
      { name: 'taxdecl', title: '税务申报比对', icon: Stamp },
    ],
  },
  {
    key: 'system',
    title: '系统管理',
    icon: Setting,
    group: 'admin',
    items: [
      { name: 'audit', title: '操作日志', icon: Document, adminOnly: true },
      { name: 'users', title: '用户与授权', icon: User, adminOnly: true },
      // 下面两项都排最后，别插在前面：这个模块没写 landing，点顶部「系统管理」
      // 落到第一项，插到首位会把落地页从「操作日志」悄悄换成这个低频页面。
      { name: 'ocr-settings', title: '外部服务', icon: Connection, adminOnly: true },
      { name: 'notify-settings', title: '邮件通知', icon: Bell, adminOnly: true },
      { name: 'data-security', title: '数据安全', icon: Lock, adminOnly: true },
      { name: 'mfa-settings', title: '二次验证', icon: Lock, adminOnly: true },
      { name: 'scheduler-tasks', title: '计划任务', icon: Calendar, adminOnly: true },
    ],
  },
]

/** 落地页是模块的哪一项：取 ``landing``；没写、或那一项被权限/隐藏过滤掉了，
 *  就退到第一项 —— 第一项本来就是这个模块最常用的入口。 */
function resolveLanding(module) {
  const names = module.items.map((i) => i.name)
  return [module.landing, ...names].find((n) => n && names.includes(n)) || names[0]
}

/**
 * 把落地页顶到侧栏第一位。
 *
 * 点顶部模块就落到这一页，那它就该是侧栏的第一项 —— 否则切一次模块要先在
 * 侧栏里扫一眼才知道自己到了哪（明细账原本排第三、账套管理排第二）。
 *
 * **排序在这里做，而不是把 NAV 的数组重排一次**：以后谁再往落地页前面插一项，
 * 顺序会重新漂回去，而「点顶部落到的那一页」和「侧栏第一项」必须永远一致。
 * 取哪一项仍由 :func:`resolveLanding` 决定 —— 与点顶部模块用的是同一个函数，
 * 两边算不出两个答案。
 */
function liftLanding(module) {
  const landing = resolveLanding(module)
  const first = landing && module.items.find((i) => i.name === landing)
  return first
    ? { ...module, items: [first, ...module.items.filter((i) => i !== first)] }
    : module
}

/** 菜单按当前身份过滤：非管理员看不到系统管理里那两项，hidden 的也不进菜单。
 *
 * `grants` 是**逐功能授权**（如共享卡对账）：从前这类菜单靠插件 manifest
 * 逐用户下发，没授权的人压根看不见那一项；内化之后菜单是宿主自己的，
 * 这一层过滤得由宿主自己做。
 */
export function visibleNav(isAdmin, grants = {}) {
  const source = [...NAV]
  return source
    .map((m) => liftLanding({ ...m, items: m.items.filter((it) => (!it.adminOnly || isAdmin) && !it.hidden && (!it.requires || grants[it.requires])) }))
    // 整个模块被过滤空了（理论上只有非管理员才会发生）就不占顶部位置
    .filter((m) => m.items.length)
}

/**
 * 把模块按分类分段 —— 侧栏那棵「分类 → 模块 → 菜单项」的树用它。
 *
 * **没写 `group` 的模块不许凭空消失**：归到末尾的「其他」段里。
 * 新加模块忘了写 group 时，它得**出现在侧栏里**、只是位置不对；
 * 悄悄不见了才是最难查的那种坏。
 */
export function navTree(modules) {
  const known = new Set(NAV_GROUPS.map((g) => g.key))
  const groups = NAV_GROUPS
    .map((g) => ({ ...g, modules: modules.filter((m) => m.group === g.key) }))
    .filter((g) => g.modules.length)
  const rest = modules.filter((m) => !known.has(m.group))
  if (rest.length) groups.push({ key: 'other', title: '其他', modules: rest })
  return groups
}

/**
 * 点顶部模块落到哪一页。
 *
 * **传入的必须是 visibleNav 里的模块** —— 里面的 items 已经过滤过，
 * 落地页一定在侧栏里找得到。
 */
export function landingOf(module) {
  return resolveLanding(module)
}

/**
 * 有些路由不直接对应菜单项，指回它所属的那一项。
 *
 * 凭证列表 / 新增凭证 / 某张凭证详情共用「凭证」这一个入口 —— 连着翻凭证是
 * 这个系统最高频的动作，每翻一张就多一个标签的话，标签栏很快就撑爆了，
 * 「我刚才看的是哪张」也就找不回来了。报表详情同理，它属于「报表」。
 *
 * 菜单高亮、侧栏归属、标签页 key 三处都用它，免得各算各的算出三个答案。
 */
const ROUTE_MENU = {
  'voucher-new': 'vouchers',
  'voucher-edit': 'vouchers',
  'report-view': 'reports',
}

export function menuKeyOf(routeName) {
  return ROUTE_MENU[routeName] || routeName
}
