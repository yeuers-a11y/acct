<template>
  <!-- --sb-w 跟着折叠状态变：侧栏是一整条通栏的固定列，
       顶栏/内容统统从它右边开始，所以这个宽度就是左边那条留白。 -->
  <div class="shell" :class="{ 'sb-off': tabs.sidebarCollapsed }">
    <!-- 收起时不是整条消失，而是收成一条图标带（220px ⇄ 60px）。
         菜单项还在、位置也不跳，只是没了文字；靠 title 提示是什么。

         侧栏摆的是**整棵树**：分类 → 模块 → 菜单项，全部分类都在这儿。
         原来只列当前模块的那几项，一屏里空掉大半（用户 2026-11-21：
         「太空旷了」「完全可以加内容」），而顶栏那排模块按钮在侧栏里
         偏偏没有对应的位置 —— 现在两边用同一份分类（NAV_GROUPS）。 -->
    <aside class="sidebar no-print">
      <div class="sb-head" :title="sbTitle">
        <span class="sb-head-badge" aria-hidden="true">
          <el-icon><component :is="sbIcon" /></el-icon>
        </span>
        <span class="sb-label">{{ sbTitle }}</span>
      </div>
      <nav class="sb-tree" aria-label="功能导航">
        <section v-for="g in navGroups" :key="g.key" class="sb-group">
          <div v-for="m in g.modules" :key="m.key" class="sb-mod" :class="{ 'is-active': m.key === activeModule }">
            <button class="sb-mod-btn" type="button"
                    :class="{ active: m.key === activeModule }"
                    :aria-current="m.key === activeModule ? 'true' : null"
                    :title="m.title"
                    @click="onModuleClick(m)"
                    @mouseenter="prefetch(landingOf(m))"
                    @focus="prefetch(landingOf(m))">
              <el-icon><component :is="m.icon" /></el-icon><span class="sb-label">{{ m.title }}</span>
            </button>
            <ul class="sb-list">
              <!-- role + tabindex + title 三样都要：收起后只剩图标，
                   没有可访问名的话读屏用户会听到一串「图像」，完全不知道是哪个菜单。
                   tabindex 则是让它能靠键盘走到 —— 鼠标能点的，键盘也得能到。 -->
              <li v-for="it in m.items" :key="it.name"
                  role="button" tabindex="0" :aria-label="it.title" :title="it.title"
                  :aria-current="it.name === activeKey ? 'page' : null"
                  :class="{ active: it.name === activeKey }"
                  @click="router.push({ name: it.name })"
                  @keydown.enter="router.push({ name: it.name })"
                  @keydown.space.prevent="router.push({ name: it.name })"
                  @mouseenter="prefetch(it.name)"
                  @focus="prefetch(it.name)">
                <el-icon><component :is="it.icon" /></el-icon><span class="sb-label">{{ it.title }}</span>
              </li>
            </ul>
          </div>
        </section>
      </nav>

      <!-- 功能文档：**贴着侧栏底部**，不占某个模块的菜单位。
           它是给使用者翻的说明书，跟「这本账怎么记」不属于同一类事；
           放进「基础资料」会让「科目表 / 期初余额」那条记账主线多一格。
           折叠态只留图标，靠 title 说明。 -->
      <div class="sb-foot">
        <button
          class="sb-doc-btn"
          type="button"
          title="功能文档"
          :class="{ active: activeKey === 'feature-docs' }"
          :aria-current="activeKey === 'feature-docs' ? 'page' : null"
          @click="router.push({ name: 'feature-docs' })"
        >
          <el-icon><Reading /></el-icon>
          <span class="sb-label">功能文档</span>
        </button>
      </div>
    </aside>

    <div class="main">
    <!-- ── 顶部：折叠按钮 + 模块菜单 + 全局账套/期间 + 账号 ─────────── -->
    <header class="topbar no-print">
      <button type="button" class="icon-btn" :title="tabs.sidebarCollapsed ? '展开菜单' : '收起菜单'" :aria-label="tabs.sidebarCollapsed ? '展开菜单' : '收起菜单'" @click="tabs.toggleSidebar()">
        <el-icon><Fold v-if="!tabs.sidebarCollapsed" /><Expand v-else /></el-icon>
      </button>
      <!-- 刷新与回首页跟折叠按钮并排放在**顶栏左侧**（用户 2026-11-21：
           「去掉标签栏后，刷新按钮得留下来，找个合适位置」→「按钮挪到左边，
           和收起按钮一起」）。它们原来住在标签栏左端，干了同样一件事：
           与「当前页」有关、又和具体页面无关。 -->
      <div class="topbar-actions">
        <button type="button" class="icon-btn" :disabled="refreshing"
                :title="refreshing ? '正在刷新' : '刷新当前页'" :aria-label="refreshing ? '正在刷新' : '刷新当前页'" @click="refreshView">
          <el-icon><Refresh /></el-icon>
        </button>
        <button type="button" class="icon-btn" title="回到首页" aria-label="回到首页" @click="onHomeClick">
          <el-icon><HomeFilled /></el-icon>
        </button>
      </div>

      <!-- 模块按钮按**分类**断开（分隔线来自 NAV_GROUPS 那一份，
           侧栏的分段用的是同一个数组）：一排平铺的按钮看不出哪几个是一类事。 -->
      <nav class="modules">
        <template v-for="m in topModules" :key="m.key">
          <span v-if="m.sep" class="module-sep" aria-hidden="true"></span>
          <button
            v-else
            type="button"
            class="module"
            :class="{ active: m.key === activeModule }"
            @click="onModuleClick(m)"
            @mouseenter="prefetch(landingOf(m))"
            @focus="prefetch(landingOf(m))"
          >
            <el-icon><component :is="m.icon" /></el-icon>{{ m.title }}
          </button>
        </template>
      </nav>

      <div class="spacer" />

      <!-- 账套/期间是全局上下文，跟着顶栏走。菜单挪到左边之后这里成了
           顶栏唯一的「我现在在看哪本账」提示，不能再往侧栏里塞。 -->
      <!-- 账套下拉**按组分段**：组标题就是分组名，选项前面是**组内序号**
           （每组各自从 01 起）。序号与磁贴上那个是**同一份**
           —— 两处各算一套的话，同一本账在磁贴上是 02、在下拉里是 03。
           收起的那一本不在公开列表里，它不参与编号（只是把自己的名字露出来）。 -->
      <el-select v-model="store.bookId" class="ctx-select" @change="onBookChange">
        <el-option-group v-for="g in topBookGroups" :key="g.key" :label="g.name">
          <el-option v-for="b in g.books" :key="b.id" :label="b.name" :value="b.id">
            <span class="book-opt">
              <span class="book-opt-seq">{{ b.seqText }}</span>
              <span class="book-opt-name">{{ b.name }}</span>
            </span>
          </el-option>
        </el-option-group>
      </el-select>
      <span v-if="store.contextRefreshing" class="context-sync" aria-live="polite">同步中</span>
      <span v-if="syncError" class="context-sync context-error" aria-live="polite" :title="syncError">
        同步失败，显示上次数据
      </span>
      <el-select v-model="selYear" class="ctx-select ctx-year" @change="onYearChange">
        <el-option v-for="y in availableYears" :key="y" :label="`${y} 年`" :value="y" />
      </el-select>
      <el-select
        v-model="selMonth"
        class="ctx-select ctx-year"
        popper-class="period-popper"
        @change="onMonthChange"
      >
        <el-option v-for="p in monthsOfYear" :key="p.id" :label="`${p.month} 月`" :value="p.month">
          <span class="period-opt">
            <span>{{ p.month }} 月</span>
            <el-tag v-if="p.locked" size="small" type="success">已结账</el-tag>
          </span>
        </el-option>
      </el-select>

      <el-tag v-if="store.currentBook?.role === 'VIEWER'" type="info" class="ctx-tag">只读</el-tag>
      <el-dropdown @command="onCommand">
        <span class="user">
          <span class="user-avatar" aria-hidden="true">{{ userInitial }}</span>
          <span class="user-name">{{ store.user?.real_name || store.user?.username }}</span>
          <el-icon><ArrowDown /></el-icon>
        </span>
        <template #dropdown>
          <el-dropdown-menu>
            <!-- 「个人资料」排在「退出登录」**上面**：
                 这两件事的先后顺序就是人对「我要走了」的直觉顺序 ——
                 先看看自己的资料，最后才是走。 -->
            <el-dropdown-item command="profile">个人资料</el-dropdown-item>
            <el-dropdown-item command="external-extensions">外部拓展</el-dropdown-item>
            <el-dropdown-item command="logout" divided>退出登录</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </header>

    <main ref="contentEl" class="content">
      <!-- 别的标签页 / 别的浏览器改了这本账：**不重挂页面**（编辑中的稿子不能丢）。
           以前这里挂一条提示条，用户 2026-11-17 说「不要提示」——删了。
           行为一件没少：只读页由「切回前台」那套事件自己原地重取；编辑页保留
           输入，保存时仍按服务端版本校验（409 走原来的冲突提示）。 -->
      <PageSkeleton v-if="showRouteSkeleton" />
      <!-- 数据还在路上时，这一层**不能 display:none**（见 main.css 里 .route-page 的说明）。
           v-show 就是 display:none：那一藏，整棵子树没有布局盒，
           页面里量自己尺寸的地方量到的全是 0 —— 凭证表的列宽塌成 0、
           摘要与科目名塌成 0 高，界面看着像「没数据」，其实是「没盒子」。 -->
      <div class="route-page" :class="{ 'is-pending': showRouteSkeleton }">
        <router-view v-slot="{ Component }">
          <Suspense timeout="0">
            <component :is="Component" :key="viewKey" />
            <template #fallback>
              <PageSkeleton />
            </template>
          </Suspense>
        </router-view>
      </div>
    </main>
    </div>

    <!-- 高危动作撞到「近期二次验证」闸门时的引导（审计 §3.2）。
         挂在壳层而不是各个页面里：闸门管的是**全局**的 13 条受管控写路由，
         哪个页面发起的它不知道，而没有这个对话框，管理员就只看到一句 403
         —— 界面上没有下一步，撞死路。 -->
    <MfaReauthDialog />
    <FloatingCalculator />
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useSessionStore } from '@/stores/session'
import { useTabsStore } from '@/stores/tabs'
import { landingOf, menuKeyOf, navTree, visibleNav } from '@/router/nav'
import { GRANTS_CHANGED_EVENT } from '@/utils/grantsEvent'
import { notifyManualRefresh } from '@/utils/manualRefreshEvent'
import { prefetchRouteChunk } from '@/utils/routePrefetch'
import { bookSelectOptions } from '@/utils/bookListSlot'
import { groupSections } from '@/utils/bookGroups'
import { FOREGROUND_REFRESH_EVENT } from '@/composables/useForegroundRefresh'
import { useDataVersionWatch } from '@/composables/useDataVersionWatch'
import { periodicAccess } from '@/periodic/api'
import { sharedcardAccess } from '@/sharedcard/api'
import MfaReauthDialog from '@/components/MfaReauthDialog.vue'
import PageSkeleton from '@/components/PageSkeleton.vue'
import FloatingCalculator from '@/components/FloatingCalculator.vue'
import queryCache from '@/data/queryCache'
import {
  ArrowDown, Expand, Fold, HomeFilled, Refresh,
  Reading,
} from '@element-plus/icons-vue'

const store = useSessionStore()
const tabs = useTabsStore()
const route = useRoute()
const router = useRouter()

// 顶栏下拉的选项。列表里没有的那一本也补上去（下拉会把当前值显示成裸 id）。
const topBookOptions = computed(() => bookSelectOptions(store.books, store.currentBook))

/**
 * 顶栏下拉**按组分段**。
 *
 *  **序号与磁贴上是同一份**（utils/bookGroups.js）—— 两处各算一套的话，
 *  同一本账在磁贴上是 02、在下拉里是 03，用户会以为是两个功能各自有一套号。
 */
const topBookGroups = computed(() => {
  const publicIds = new Set(store.books.map((b) => b.id))
  return groupSections(topBookOptions.value, store.bookGroups, {
    // 收着的那一本不在公开列表里：它不参与那一段的编号 ——
    // 那一段的序号是按公开列表算的（磁贴上也是这么算的）。
    skipSeq: (b) => !publicIds.has(b.id),
  }).filter((s) => s.books.length)
})
const userInitial = computed(() => {
  const name = String(store.user?.real_name || store.user?.username || '会').trim()
  return (name[0] || '会').toUpperCase()
})

const routeDataLoading = ref(false)
const contentEl = ref(null)
const showRouteSkeleton = computed(() => routeDataLoading.value || store.contextStatus === 'loading')
const syncError = ref('')
const syncErrorKey = ref('')
const pendingInitialQueries = new Map()
let routeLoadGeneration = 0
let routeLoadTimer = null

function settleRouteLoad(generation, delay = 100) {
  clearTimeout(routeLoadTimer)
  routeLoadTimer = setTimeout(() => {
    if (generation !== routeLoadGeneration || pendingInitialQueries.size) return
    if (store.contextStatus === 'loading') return
    routeDataLoading.value = false
  }, delay)
}

function beginRouteLoad() {
  const generation = ++routeLoadGeneration
  clearTimeout(routeLoadTimer)
  pendingInitialQueries.clear()
  syncError.value = ''
  syncErrorKey.value = ''
  routeDataLoading.value = true
  // Let cached requests paint first. A cache miss keeps the skeleton until the
  // shared query emits success/error; requests outside the cache layer get a
  // short fallback window instead of a blank route.
  settleRouteLoad(generation, 40)
}

watch(() => store.contextStatus, (status) => {
  if (status === 'ready' || status === 'error' || status === 'snapshot-error') {
    const generation = routeLoadGeneration
    void nextTick(() => settleRouteLoad(generation, 100))
  }
})

const stopQueryTracking = queryCache.subscribeAll((event) => {
  if (event.type === 'fetching' && !event.background && routeDataLoading.value) {
    // **按「趟数」记账，不按 key**：同一个 key 可以同时有两趟在路上
    // （旧那趟被作废、页面又重取了一趟）。按 key 记的话，旧那趟晚到发来的
    // 'settled' 会把新那趟的登记一起销掉 —— 骨架屏在数据到齐之前就撤下了。
    pendingInitialQueries.set(event.key, (pendingInitialQueries.get(event.key) || 0) + 1)
    clearTimeout(routeLoadTimer)
  } else if ((event.type === 'success' || event.type === 'error' || event.type === 'settled')
      && pendingInitialQueries.has(event.key)) {
    // **'settled' 也算这一趟结束了**（结果被作废丢弃了，但请求确实回来了）。
    // 漏掉它的话：请求在途时被作废 → 缓存层静默结算、不发终止事件 →
    // 这个 key 永远留在 pendingInitialQueries 里 → 骨架屏永久停住、
    // 那一页点不动（见 data/queryCache.js 里 'settled' 那段说明）。
    const left = pendingInitialQueries.get(event.key) - 1
    if (left > 0) pendingInitialQueries.set(event.key, left)
    else {
      pendingInitialQueries.delete(event.key)
      settleRouteLoad(routeLoadGeneration, 100)
    }
  }

  const currentBookTag = store.bookId ? `book:${store.bookId}` : ''
  const tags = event.entry?.tags || []
  const belongsToCurrentContext = !currentBookTag
    || tags.includes(currentBookTag)
    || !tags.some((tag) => /^book:\d+$/.test(tag))
  if (!belongsToCurrentContext) return

  if (event.type === 'error' && event.background) {
    syncError.value = '后台刷新失败，当前页面仍显示上次可用数据'
    syncErrorKey.value = event.key
  } else if (event.type === 'success' && syncErrorKey.value === event.key) {
    syncError.value = ''
    syncErrorKey.value = ''
  }
})

// **共享卡 / 周期记账的授权**：侧栏里那两项只给被授权的人看 —— 从前那是
// 插件 manifest 按用户下发的副作用，内化之后由宿主自己问一句。
// 问不到就当没有（拿不到授权就不摆菜单），页面本身另有后端那道 404。
const grants = ref({ sharedcard: false, periodic: false })
let grantsLoadSeq = 0

/** 切回前台：授权与只读页一起对齐（编辑页不在只读白名单里，输入不受影响）。 */
function onWindowFocus() {
  loadGrants()
  refreshReadOnlyRoute()
}

/** 问一次两项授权。**挂载时问，授权改完（`cwq:grants-changed`）再问** ——
 *  只问一次的话，管理员给自己/正在用这台机器的人改完授权，侧栏要整页刷新
 *  才跟上，看着像没保存。 */
function loadGrants() {
  const seq = ++grantsLoadSeq
  const applyGrant = (key, granted) => {
    if (seq !== grantsLoadSeq) return
    grants.value = { ...grants.value, [key]: !!granted }
  }
  void sharedcardAccess()
    .then((r) => applyGrant('sharedcard', r?.granted))
    .catch(() => {})
  void periodicAccess()
    .then((r) => applyGrant('periodic', r?.granted))
    .catch(() => {})
}

const nav = computed(() => visibleNav(store.isAdmin, grants.value))

/** 侧栏那棵树的分类层：分类 → 模块（模块里再挂它自己的菜单项）。 */
const navGroups = computed(() => navTree(nav.value))

/** 顶栏：模块按分类排成一条，分类之间插一根分隔线。
 *  顺序跟着 navGroups 走 —— 顶栏与侧栏用的是同一份分类与顺序。 */
const topModules = computed(() => {
  const out = []
  navGroups.value.forEach((g, i) => {
    if (i) out.push({ key: `sep-${g.key}`, sep: true })
    g.modules.forEach((m) => out.push(m))
  })
  return out
})

// 宿主页面按账套/期间重新取数。
//
// **期初余额页例外**：它的口径是**年度**，跟月份无关。所以它的 key 用年度
// 而不是期间 —— 否则顶栏切一下月份就重挂整页，用户刚录了一半的数直接没了，
// 而页面上摆的还是同一份数（换了页还得重新拉一次，白白闪一下）。
//
// **末尾那一段是刷新计数**：刷新按钮加一 → key 变 → 当前页重挂 →
// 页面自己按当前账套/期间重新取数。这是「刷新」在本应用里的实现方式，
// 不是整页 reload（理由见 refreshView 的注释）。
const viewKey = computed(() => {
  // 打印模板设计器允许切顶栏期间只刷预览、不销毁整页草稿，因此不把 periodId 拼进 key。
  const scope = route.name === 'openings'
    ? store.currentYear
    : route.name === 'print-templates'
      ? 'all'
      : store.periodId
  return `${route.name}-${store.bookId}-${scope}-${refreshKey.value}`
})

/**
 * 刷新当前页。
 *
 * **重挂当前页，而不是整页 reload。** 整页 reload 要重新走一遍路由守卫、
 * 重新登录态恢复，还会把「停在哪个账套、哪一期」重算一遍 ——
 * 而那套落位规则会把人带回「最早还在用的那个月」，
 * 于是「刷新一下看看」这个动作顺带把位置也挪了。重挂只换当前这一页，
 * 标签、账套、期间都原样不动。
 *
 * **先拉账套/期间，再重挂。** 顶栏的账套与期间是全局上下文：
 * 别人刚把 12 月结账了，月份下拉就该跟着变，而页面自己只认「当前这一期」。
 *
 * **插件页不重挂。** 插件保留它自己选的目标账套和没保存的预览
 * （见上面 viewKey 的注释），重挂等于替用户把没存的东西扔了。
 * 插件页上这个按钮只刷新全局上下文，页面内容由插件自己管。
 */
const refreshKey = ref(0)
const refreshing = ref(false)
// **切回前台重取一遍。** 不做 keep-alive（见 stores/tabs.js），所以切页签回来
// 本来就会重挂重取；但「停在凭证列表上，去别的窗口改完再回来」不会切页签，
// 页面就一直停在离开前那一屏。这里只对只读列表页补这一刀：编辑页（凭证、
// 期初余额、报表设置）重挂会把没保存的输入丢掉，一律不动。
// 切页签回来时 focus 与 visibilitychange 会各来一次，按时间窗去重。
//
// **明细账不在名单里**（用户 2026-11-23）：那一页进页面不发请求，数据用
// 本地副本；「切回前台就重取」等于把它变回每次进页面都刷一遍 —— 那正是
// 用户点名要改掉的毛病。要最新数据就点顶栏那个刷新按钮。
const REFRESH_ON_RETURN_ROUTES = new Set([
  'vouchers', 'balance', 'general-ledger', 'audit', 'dashboard',
])
let lastReturnRefresh = 0

function refreshReadOnlyRoute() {
  if (!store.bookId || !REFRESH_ON_RETURN_ROUTES.has(route.name) || refreshing.value) return
  const now = Date.now()
  if (now - lastReturnRefresh < 1000) return
  lastReturnRefresh = now
  // **派事件让当前页自己重取，不重挂整页**（理由见 composables/useForegroundRefresh.js）。
  //
  // 以前这里是 ``refreshKey.value += 1``：viewKey 变 → ``<component :key="viewKey">``
  // 把整页组件销毁重建 → 表格先空后满、滚动位置与勾选全丢，
  // 而用户刚点下去的那一下会被这一重挂吞掉 —— 「点一下，整页刷新，动作没发生」。
  //
  // 改成就地重取：数据照旧是服务端的新值（不显示过期业务数据这条不变），
  // 但页面不重建，点击照常生效。
  window.dispatchEvent(new CustomEvent(FOREGROUND_REFRESH_EVENT))
}

watch(viewKey, beginRouteLoad, { immediate: true, flush: 'sync' })

// 壳层滚动发生在 .content 容器上，切路由/账套/期间时复位到顶部，
// 避免新页面继承上一页的 scrollTop 把标题栏和错误条滚出视野。
watch(() => [viewKey.value, route.path], () => {
  if (contentEl.value) contentEl.value.scrollTop = 0
})

async function refreshView() {
  if (refreshing.value) return
  const bookId = store.bookId
  const page = `${route.name}|${route.fullPath || route.path}`
  refreshing.value = true
  try {
    queryCache.invalidate({ scope: 'book', bookId })
    await store.bootstrap({ force: true })
  } catch {
    // 拉不到也让页面重挂：它自己取数时会再报一次错。
    // 在这里吞掉、页面却还是旧数据，才是最坏的那种「点了没反应」。
  } finally {
    // **本地副本也要作废**：有一类页面进页面不发请求（明细账用本地那份，
    // 用户 2026-11-23 定的规矩）。用户点了刷新就是要最新的 —— 信号先发出去，
    // 页面自己把本地那份扔掉；壳层不认得哪一页有副本，也不该认得。
    const stillHere = store.bookId === bookId
      && `${route.name}|${route.fullPath || route.path}` === page
    // 刷新在途时用户已经切走：旧刷新不能把新页面再重挂一次，
    // 否则新页刚输入的内容会被这一下冲掉。切走后的页面会按自己的上下文取数。
    if (stillHere) {
      notifyManualRefresh()
      refreshKey.value += 1
    }
    refreshing.value = false
  }
}

/** 当前标签页 / 侧栏高亮的 key —— 凭证三种路由共用一个入口，所以不能直接用 route.name */
const activeKey = computed(() => menuKeyOf(route.name))

/** 当前该亮哪个顶部模块：以当前路由在菜单里的归属为准，而不是记住上次点的那个。
 *  记住会出岔子：手敲地址栏进 /users 时顶部还亮着「凭证处理」，侧栏也跟着空。 */
const activeModuleObj = computed(
  () => nav.value.find((m) => m.items.some((it) => it.name === activeKey.value)) || null
)
const activeModule = ref('')

/** 侧栏显示哪个模块 —— 跟顶部高亮的是同一个。
 *  侧栏如果自己去按 route 推，点了顶部「凭证处理」却还列着「科目余额表」，
 *  顶部亮着一个模块、侧边列着另一个模块的菜单，两处对不上。
 *
 *  **末尾那级兜底**：个人资料页不属于任何模块，直接敲地址栏进来时
 *  「当前模块」是空的 —— 这时候侧栏退到第一个模块，而不是留一条空白的
 *  侧栏（一个空图标 + 空的菜单区，看起来像坏了）。从界面上点进来时
 *  上一级兜底就够用：activeModule 还留着上一个模块，侧栏不变，
 *  人不会觉得「页面跳走了」。 */
const shownModule = computed(
  () => nav.value.find((m) => m.key === activeModule.value)
    || activeModuleObj.value
    || nav.value[0]
)

/** 侧栏顶格那行字与图标。功能文档不属于任何模块，但那一格不能空着 ——
 *  空着看起来像「这个模块没名字」。 */
const sbTitle = computed(
  () => (activeKey.value === 'feature-docs' ? '功能文档' : shownModule.value?.title)
)
const sbIcon = computed(
  () => (activeKey.value === 'feature-docs' ? Reading : shownModule.value?.icon)
)

/**
 * 悬停/聚焦菜单项时，把那一页的代码块先下载下来。
 *
 * 单页应用换页不换 HTML，换的是路由对应的 JS 代码块 —— 所以预取的对象
 * 是「代码块」而不是「页面」。点进去时那份代码已经在浏览器里了，
 * 不用等网络往返（几百 KB 的页面代码块，这一等就是好几秒）。
 *
 * 失败无所谓：预取只是快一点，不预取照样能进。
 */
function prefetch(name) {
  prefetchRouteChunk(router, name)
}

/** 回首页：去账套管理页。
 *
 * **旧的「连点三次开收起的那一批」整套废弃了**：归档现在是全局的、
 * 只管界面显示的，不再需要一道手势才能看见它。
 */
function onHomeClick() {
  router.push('/books')
}

/**
 * 点顶部模块：换侧栏，并在跨模块时落到这个模块的入口页
 * （凭证处理 → 凭证，账簿报表 → 明细账，基础资料 → 账套管理）。
 *
 * 已经在这个模块里就**只换侧栏不动页面** —— 正看着科目余额表时点一下
 * 「账簿报表」被弹回明细账，手上的位置就白费了。
 */
function onModuleClick(m) {
  activeModule.value = m.key
  // **已经在模块里也回落地页。** 用户点顶上那个模块名，意思是「回到这一块
  // 的入口」，不是「什么都不做」—— 在明细账上点「账簿报表」没反应，
  // 看着像按钮坏了。
  //
  // 只有「已经站在落地页上」才跳过：再 push 一次同名路由会多一条历史，
  // 后退键要多按一下。
  const target = landingOf(m)
  if (activeModuleObj.value?.key === m.key && route.name === target) return
  router.push({ name: target })
}

// 只在**路由本身**变了的时候，把顶部模块拉回当前页所属的模块。
// 不能反过来把 activeModule 绑死在点击上：手敲地址栏进 /users 时，
// 顶部必须跟着亮「系统管理」，不能停在用户上次点的「凭证处理」。
watch(
  activeModuleObj,
  (m) => { if (m) activeModule.value = m.key },
  { immediate: true }
)

// 年份下拉：这套账有哪几年，最新的排最前
const availableYears = computed(() =>
  [...new Set(store.periods.map((p) => p.year))].sort((a, b) => b - a)
)

// 当前看的是哪一年、哪一月 —— 直接从正在看的期间反推，不另存一份
const selYear = computed(() => store.currentPeriod?.year ?? store.currentYear)
const selMonth = computed(() => store.currentPeriod?.month)

// 月份下拉：只列这一年真实存在的期间（启用月份可能不是 1 月）
const monthsOfYear = computed(() =>
  store.periods
    .filter((p) => p.year === selYear.value)
    .sort((a, b) => a.month - b.month)
)

/**
 * 换账套。
 *
 * 注意上面那行是 ``v-model="store.bookId"`` —— v-model 会**先**把新账套
 * 写进 store，这个 @change 再进来时 bookId 早就是新的了。所以「旧期间要不要清」
 * 这件事**不能**由这里判断，store 自己记了一份「手上这批期间是谁的」
 * （periodsBookId），setBook 按那份判据走。详见 stores/session.js 与
 * ARCHITECTURE.md 1.7 节。
 */
async function onBookChange(id) {
  // 报表模板 id 属于旧账套：当前详情要退出，已开的报表标签也要收回列表。
  if (tabs.opened.some((t) => t.key === 'reports')) {
    tabs.open({ name: 'reports', path: '/reports' })
  }
  if (route.name === 'report-view') router.replace({ name: 'reports' })
  await store.setBook(id)
}
function onYearChange(y) {
  const before = store.periodId
  store.setYear(y)
  afterPeriodChange(before)
}
function onMonthChange(m) {
  const target = store.periods.find((p) => p.year === selYear.value && p.month === m)
  if (!target) return
  const before = store.periodId
  store.setPeriod(target.id)
  afterPeriodChange(before)
}

/**
 * 填制凭证页换期间 → **直接跳到那个期间的凭证列表**。
 *
 * 人换期间，多半是要去看/去挑那个期间的凭证，不是想把这张挪到别的期间去；
 * 停在填制页上，人只会对着「这张凭证算哪一期」绕（用户 2026-11-02 在生产页提的）。
 *
 * 别的页（账簿、报表、科目表…）换期间照旧留在原页 —— 那些页本来就是**按期间看数**的，
 * 换期间就该看着跟着变。只有填制凭证这一页是「录一张」的页：换期间在那儿没有意义，
 * 该去的地方是那个期间的凭证列表。
 */
function afterPeriodChange(before) {
  if (store.periodId === before) return
  if (route.name !== 'voucher-new' && route.name !== 'voucher-edit') return
  router.push({ name: 'vouchers' })
}
function onCommand(cmd) {
  if (cmd === 'logout') {
    store.logout()
    tabs.reset()
    router.push('/login')
  } else if (cmd === 'profile') {
    // 走路由名而不是写死的路径：路径写两遍，改一处忘一处就是 404。
    router.push({ name: 'profile' })
  } else if (cmd === 'external-extensions') {
    router.push({ name: 'external-extensions' })
  }
}

/* ── 打开过的页面 ───────────────────────────────────────────────── */
/**
 * 路由一变就把当前页登记下来（标签栏已去掉，这份记录还在给会话到期、
 * 切账套回收报表页用）。
 *
 * **path 也要 watch，不能只看 name。** 凭证页的「上一张 / 下一张」走的是
 * **同一个 route name、不同 path**（/vouchers/12 → /vouchers/13）——
 * name 一个字没变，原来那条 `watch(() => route.name, ...)` 根本不触发，
 * 标签记的 path 就永远停在第一张：关掉标签再点回来会跳到**另一张凭证**，
 * 人只会以为凭证丢了。（自动保存那次是 VoucherEdit 自己显式调的，那是个例，
 * 这条 watcher 的口子本身还在。）
 *
 * 拼成**一个字符串**再 watch，而不是 `[route.name, route.path]`：
 * 数组每次求值都是新引用，watcher 按引用比，等于什么依赖一动就触发一次。
 * 字符串按值比，name 和 path 都没真变时不会触发。
 *
 * **watch 的是 fullPath，不是 path** —— 页面条件（科目、期间、关键字）住在
 * query 里，只改条件时 path 一个字没动，但标签必须跟着更新它记的**完整地址**，
 * 否则点回标签时条件没了（见 stores/tabs.js 里 full 那段）。
 * 只改条件**不会动标签栏的结构**，也**不写 localStorage**：存进去的仍是裸 path。
 *
 * 触发得再频也不怕：tabs.open 对已存在的标签**只改地址**，不改标题、不动脏状态，
 * 而且裸地址没变时直接返回、连存储都不写（见 stores/tabs.js 的 open）。
 */
watch(() => `${route.name} ${route.fullPath || route.path}`, () => {
  tabs.open(route)
  // **换了页面就不再沿用「上一本账」**：store 里那份 prevBookId 是给凭证页
  // 分辨切账套与普通失效深链用的（见 stores/session.js）。用户换到别的页面
  // 再回来，这次切账套上下文已经结束（审计 §3.33）。
  //
  // **切账套不会走到这里**：切账套时路由不变（变的只是顶栏那个下拉），
  // 所以这个 watcher 不触发，那个记号活到凭证页重挂之后被取走。
  store.prevBookId = 0
  // 「刚建出来的那张新凭证」也是**上一段路**的事（审计 N5）：
  // 用户点「新增凭证」重新开一张时，不该被带回刚才那张 ——
  // 那个记号只对「同一段路里的重挂」有用（重挂不换路由，所以这里也不会清它）。
  store.createdVoucher = null
}, { immediate: true })

// 登出把标签清掉：下一个登录的人不该看见上一个用户开着的页面
watch(() => store.token, (t, old) => { if (old && !t) tabs.reset() })

// 离开账套页就清掉「刚建好账套」的提示，免得下次回来又弹一遍已经过期的引导
watch(
  () => route.name,
  (name) => {
    if (name !== 'books') store.setLastCreatedBook(0)
  }
)

onMounted(() => {
  // 上下文快照已经能让壳层立即渲染；权威 bootstrap 在后台完成。
  void store.bootstrap().catch(() => {})
  // 共享卡 / 周期记账的授权不随账套/期间变化，但**会随管理员授权变化** ——
  // 「用户与授权」页改完会发这个窗口事件，回来再问一次。
  loadGrants()
  window.addEventListener(GRANTS_CHANGED_EVENT, loadGrants)
  // 切回本窗口也问一次：授权可能是在别的机器/浏览器上改的（事件传不过去）。
  window.addEventListener('focus', onWindowFocus)
  document.addEventListener('visibilitychange', onVisibilityChange)
})

// 跨浏览器（不是本机其他标签页）的变更：只读列表 / 报表页做最小版本轮询
// （报表页订的是 EXTERNAL_CHANGE_EVENT，不在「切回前台」白名单里 ——
//  它可能是正在编辑公式的设计模式）。端点还没上时轮询自己停掉，不刷错误。
const READ_ONLY_VERSION_ROUTES = new Set([
  'vouchers', 'balance', 'general-ledger', 'detail-ledger', 'audit', 'reports', 'report-view',
  'dashboard',
])
useDataVersionWatch(() => store.bookId, {
  enabled: () => READ_ONLY_VERSION_ROUTES.has(route.name),
})

function onVisibilityChange() {
  if (document.visibilityState === 'visible') refreshReadOnlyRoute()
}

onUnmounted(() => {
  grantsLoadSeq += 1
  window.removeEventListener(GRANTS_CHANGED_EVENT, loadGrants)
  window.removeEventListener('focus', onWindowFocus)
  document.removeEventListener('visibilitychange', onVisibilityChange)
  clearTimeout(routeLoadTimer)
  stopQueryTracking()
})
</script>
