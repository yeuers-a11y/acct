import { createRouter, createWebHashHistory } from 'vue-router'
import { useSessionStore } from '@/stores/session'
import { needsBookRedirect } from '@/utils/bookGuard'
import { rememberReviewRedirect } from '@/utils/reviewRedirect'

const routes = [
  // 登录页。这里注册的是 **hash 路由里的路径段**（'/login'），
  // 浏览器上的完整地址是 '#/login' —— 那一份字符串住在 api/client.js 的
  // LOGIN_HASH 常量里（令牌失效时用它跳回来）。
  // **改这一处就要改那一处**：以前两边各写一份，改了一处忘了另一处，
  // 令牌一失效就跳到一个不存在的地址，页面上只剩一片白。
  { path: '/login', name: 'login', component: () => import('@/views/LoginView.vue'), meta: { public: true } },
  // AI 修改提案的审核页。
  //
  // **顶层、受登录保护、不经过 MainLayout**：审核页不依赖全局账套选择器，
  // 也不改变用户原工作页的账套（账套来自链接上的 book_id 与提案行本身）。
  // 它**不是**免登录页面 —— 链接只定位对象，不是授权凭据。
  // 登录 / 二次验证 / 401 重登后的回跳由 utils/reviewRedirect.js 负责。
  { path: '/mcp-review/:id', name: 'mcp-review', component: () => import('@/views/McpReviewView.vue'), meta: { title: 'AI 修改审核' } },
  {
    path: '/',
    name: 'workspace',
    component: () => import('@/layouts/MainLayout.vue'),
    redirect: '/books',
    children: [
      // 共享卡对账从前是插件页（`/plugin/com.cwq.sharedcard`）。它内化进宿主
      // 之后，老书签、老链接要落到新页面上去 —— 落到「扩展暂不可用」那一屏
      // 等于告诉用户「你那个功能没了」，其实只是搬家了。
      { path: 'plugin/com.cwq.sharedcard/:rest(.*)*', redirect: '/sharedcard' },
      { path: 'plugin/com.cwq.periodic/:rest(.*)*', redirect: '/periodic' },
      { path: 'scheduler-tasks', name: 'scheduler-tasks', component: () => import('@/views/system/SchedulerTasks.vue'), meta: { title: '计划任务', adminOnly: true } },
      { path: 'books', name: 'books', component: () => import('@/views/book/BookManager.vue'), meta: { title: '账套管理' } },
      // 功能文档：给使用者看的说明书。**不标 requiresBook** —— 刚登录还没建账
      // 的人也该能先看说明书；也不占侧栏模块，入口在侧栏最底部。
      { path: 'docs', name: 'feature-docs', component: () => import('@/views/docs/FeatureDocsView.vue'), meta: { title: '功能文档' } },
      { path: 'openings', name: 'openings', component: () => import('@/views/book/OpeningBalance.vue'), meta: { title: '期初余额', requiresBook: true } },
      { path: 'vouchers', name: 'vouchers', component: () => import('@/views/voucher/VoucherList.vue'), meta: { title: '凭证', requiresBook: true } },
      { path: 'vouchers/new', name: 'voucher-new', component: () => import('@/views/voucher/VoucherEdit.vue'), meta: { title: '新增凭证', requiresBook: true } },
      { path: 'vouchers/:id', name: 'voucher-edit', component: () => import('@/views/voucher/VoucherEdit.vue'), meta: { title: '修改凭证', requiresBook: true } },
      { path: 'dashboard', name: 'dashboard', component: () => import('@/views/dashboard/DashboardView.vue'), meta: { title: '数据看板', requiresBook: true } },
      { path: 'balance', name: 'balance', component: () => import('@/views/ledger/BalanceSheet.vue'), meta: { title: '科目余额表', requiresBook: true } },
      { path: 'general-ledger', name: 'general-ledger', component: () => import('@/views/ledger/GeneralLedger.vue'), meta: { title: '总账', requiresBook: true } },
      { path: 'detail-ledger', name: 'detail-ledger', component: () => import('@/views/ledger/DetailLedger.vue'), meta: { title: '明细账', requiresBook: true } },
      { path: 'reports', name: 'reports', component: () => import('@/views/report/ReportList.vue'), meta: { title: '报表', requiresBook: true } },
      { path: 'reports/:templateId', name: 'report-view', component: () => import('@/views/report/ReportView.vue'), meta: { title: '报表', requiresBook: true } },
      { path: 'periods', name: 'periods', component: () => import('@/views/period/PeriodPanel.vue'), meta: { title: '期末结账', requiresBook: true } },
      { path: 'batch-print', name: 'batch-print', component: () => import('@/views/print/BatchPrint.vue'), meta: { title: '批量打印', requiresBook: true } },
      { path: 'subjects', name: 'subjects', component: () => import('@/views/subject/SubjectTree.vue'), meta: { title: '科目表', requiresBook: true } },
      { path: 'audit', name: 'audit', component: () => import('@/views/system/AuditLog.vue'), meta: { title: '操作日志', adminOnly: true, requiresBook: true } },
      { path: 'vouchers/organize', name: 'voucher-organize', component: () => import('@/views/voucher/VoucherOrganize.vue'), meta: { title: '整理凭证', requiresBook: true } },
      { path: 'vouchers/import', name: 'voucher-import', component: () => import('@/views/voucher/VoucherImport.vue'), meta: { title: '凭证导入', requiresBook: true } },
      { path: 'vouchers/invoices', name: 'invoice-import', component: () => import('@/views/voucher/InvoiceImport.vue'), meta: { title: '发票导入', requiresBook: true } },
      // 流水对账：与「发票导入」**同级**的独立功能（不是发票导入的附属）。
      { path: 'vouchers/reconciliation', name: 'flow-reconciliation', component: () => import('@/views/bank/FlowReconciliation.vue'), meta: { title: '流水对账', requiresBook: true } },
      // 共享卡对账：**从前是插件页**（`/plugin/com.cwq.sharedcard`），
      // 内化进宿主之后是宿主自己的路由。子路径与页面代码都没变 ——
      // 变的只有前缀（`/api/sharedcard`）与这条路由本身。
      { path: 'sharedcard', name: 'sharedcard', component: () => import('@/sharedcard'), meta: { title: '共享卡对账' } },
      // 周期记账：**从前是插件页**（`/plugin/com.cwq.periodic`），内化之后是
      // 宿主自己的路由。子路径与页面代码都没变，变的只有前缀（`/api/periodic`）。
      { path: 'periodic', name: 'periodic', component: () => import('@/periodic'), meta: { title: '周期记账' } },
      // 税务申报比对：申报表与账面数对差异，再查申报表之间对不对得上。
      // 它读的是**这本账**的科目与凭证，所以带 requiresBook。
      { path: 'tax-declaration', name: 'taxdecl', component: () => import('@/views/tax/TaxDeclarationView.vue'), meta: { title: '税务申报比对', requiresBook: true } },
      { path: 'print-templates', name: 'print-templates', component: () => import('@/views/print/PrintTemplate.vue'), meta: { title: '打印模板', requiresBook: true } },
      { path: 'users', name: 'users', component: () => import('@/views/system/UserAdmin.vue'), meta: { title: '用户与授权', adminOnly: true } },
      // 个人资料：**不占侧栏**，入口在右上角的账号菜单里。
      //
      // 它不属于任何一个模块（不是「凭证处理」，也不是「系统管理」——那一模块
      // 是管理员的），所以侧栏里没有它的位置；放进去反而会让「这一页属于哪个
      // 模块」这件事变得说不清。
      //
      // **不标 requiresBook**：改自己的名字与口令跟账套无关 —— 管理员自己
      // 未必有账套，标了就把这条路堵死。
      { path: 'profile', name: 'profile', component: () => import('@/views/ProfileView.vue'), meta: { title: '个人资料' } },
      // 外部 agent 的 MCP 密钥单独成页：凭据管理与个人资料不是同一件事。
      { path: 'external-extensions', name: 'external-extensions', component: () => import('@/views/ExternalExtensionsView.vue'), meta: { title: '外部拓展' } },
      { path: 'ocr-settings', name: 'ocr-settings', component: () => import('@/views/system/OcrSettings.vue'), meta: { title: '外部服务', adminOnly: true } },
      { path: 'notify-settings', name: 'notify-settings', component: () => import('@/views/system/NotifySettings.vue'), meta: { title: '邮件通知', adminOnly: true } },
      { path: 'data-security', name: 'data-security', component: () => import('@/views/system/DataSecurity.vue'), meta: { title: '数据安全', adminOnly: true } },
      { path: 'mfa-settings', name: 'mfa-settings', component: () => import('@/views/system/MfaSettings.vue'), meta: { title: '二次验证', adminOnly: true } }
    ]
  },
  { path: '/:pathMatch(.*)*', redirect: '/books' }
]

const router = createRouter({ history: createWebHashHistory(), routes })

router.beforeEach(async (to) => {
  const store = useSessionStore()
  if (to.meta.public) return true
  if (!store.isAuthed) {
    // 审核深链接：未登录时记下目标，登录（普通 / 二次验证 / 401 重登）后回到
    // 同一张提案。只认本站审核路由，别的目标记不进去（见 reviewRedirect.js）。
    rememberReviewRedirect(to.fullPath)
    return { name: 'login' }
  }
  // 菜单已经对非管理员隐藏，这里再兜一道：手敲地址栏也不该进来
  if (to.meta.adminOnly && !store.isAdmin) return { name: 'books' }
  // 账套相关的页面：没有账套就回账套管理 —— 那里是唯一能建账套的地方，
  // 而这些页面在没有账套时打开只会得到一张「暂无数据」的空表，看不出所以然。
  //
  // **先问过再判断**：列表还没拉回来时 books 是空的，那是「还没问」不是「没有」。
  // 直接拿空数组去判，会把有账套的用户在打开深链接的那一瞬间也踢回账套管理。
  if (to.meta.requiresBook && !store.booksLoaded) {
    // 路由切换不等待上下文请求；目标页面先挂载自己的骨架，bootstrap 在后台完成。
    void store.bootstrap().then(() => {
      if (store.booksLoaded && !store.books.length
          && router.currentRoute.value.fullPath === to.fullPath) {
        void router.replace({ name: 'books' })
      }
    }).catch(() => {})
  }
  if (needsBookRedirect({
    requiresBook: to.meta.requiresBook,
    booksLoaded: store.booksLoaded,
    bookCount: store.books.length
  })) {
    return { name: 'books' }
  }
  return true
})

export default router
