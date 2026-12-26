<template>
  <div class="page" @keyup.enter.capture="stopComposingEnter">
    <div class="toolbar no-print">
      <el-input v-model="keyword" placeholder="按编码或名称筛选（按回车查询）" title="填完按回车查询"
                clearable style="width: 260px"
                @keyup.enter="applySearch" @clear="applySearch" />
      <span class="muted">{{ year }} 年度科目表</span>
      <span class="muted">科目编码规则 {{ rule }}</span>
      <span v-if="isFiltering" class="muted">命中 {{ hitCount }} 个科目</span>
      <span class="spacer" />
      <!-- 「导入并覆盖」是**整年覆盖**：它跟一个正在删除的科目撞上，
           科目表会残缺（有的删了、有的又写回来了）。所以删除在途时
           把这一页所有写动作一起按住（审计 §7 路线图 44）。 -->
      <el-button :disabled="!store.canWrite || busy" @click="importVisible = true">
        <el-icon><Upload /></el-icon>&nbsp;导入并覆盖
      </el-button>
      <el-button type="primary" :disabled="!store.canWrite || busy" @click="openCreate()">新增科目</el-button>
    </div>

    <!-- 加载失败**不是**「没有科目」：这两件事在页面上长得一模一样。
         拦截器弹的那条红字会消失（或者被别的提示盖掉），页面上这一条留着 ——
         口径与账簿三视图一致（审计 §3.25）。 -->
    <el-alert v-if="loadError" type="error" :closable="false" show-icon
              style="margin-bottom: 10px"
              :title="`加载失败：${loadError}。请检查网络后重试。`" />

    <div class="card">
      <el-table :data="visibleRows" row-key="id" border v-loading="loading">
        <!-- 只渲染可见行；el-table 树模式会把收起的整棵子树也渲染出来。 -->
        <el-table-column label="编码" :width="codeWidth" prop="code">
          <template #default="{ row }">
            <span class="subject-code" :style="{ paddingLeft: `${row._depth * 16}px` }">
              <button v-if="row._hasKids" type="button" class="subject-toggle"
                      :aria-label="row._expanded ? '收起当前行' : '展开当前行'"
                      :aria-expanded="row._expanded"
                      @click.stop="onExpandChange(row, !row._expanded)">
                <el-icon :class="{ 'is-expanded': row._expanded }"><ArrowRight /></el-icon>
              </button>
              <span v-else class="subject-toggle-placeholder" />
              {{ row.code }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="科目名称" min-width="240" prop="name" />
        <el-table-column label="类别" width="90" align="center">
          <template #default="{ row }">{{ CATEGORY_LABEL[row.category] || row.category }}</template>
        </el-table-column>
        <!-- 表头写死断行：80px 扣掉左右各 12px 内边距只剩 56px，
             刚好卡在「四个 14px 的字」上，于是折成「余额方 / 向」——
             断在词中间。要的是「余额 / 方向」两个词，所以不靠宽度碰运气。 -->
        <el-table-column width="80" align="center">
          <template #header>余额<br>方向</template>
          <template #default="{ row }">{{ row.direction === 'DEBIT' ? '借' : '贷' }}</template>
        </el-table-column>
        <el-table-column v-if="store.canWrite" label="操作" width="190" align="center">
          <template #default="{ row }">
            <el-button link type="primary" :disabled="busy" @click="openCreate(row)">下级</el-button>
            <el-button link type="primary" :disabled="busy" @click="openEdit(row)">编辑</el-button>
            <!-- 删除是这一页唯一的写动作。双击「删除」→ 两个 DELETE 并发 →
                 第一个删成功，第二个拿到的是 404「科目不存在」——
                 用户刚看到「已删除」，转眼又一条红字。
                 后端不是幂等的（`delete_subject` 先 db.get 再查引用，
                 删过就找不到了），所以这道闸只能在前端（审计 §7 路线图 44，
                 修法照 §3.29 / §3.30）。转圈只给**正在删的那一行**，
                 不是满屏都在转。 -->
            <el-button link type="danger" :disabled="busy"
                       :loading="removingId === row.id" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 连续添加：建完一个不关弹窗，编码顺位到下一个，等着接着建下一条。
         @saved="load" 把树重载一遍 —— 新科目要立刻出现在表里，
         下一个号也才接得上（接号看的是树里同级最大的那个号）。 -->
    <SubjectFormDialog v-model="visible" :tree="tree" :parent-id="parentId" :year="year"
                       continuous @saved="onSubjectsChanged()" />
    <SubjectEditDialog v-model="editVisible" :subject="editingSubject" @saved="onSubjectsChanged()" />
    <SubjectImportDialog v-model="importVisible" :year="year" @imported="onImported" />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ArrowRight, Upload } from '@element-plus/icons-vue'
import * as api from '@/api/subject'
import { ledgerCache } from '@/data/ledgerCache'
import SubjectFormDialog from '@/components/SubjectFormDialog.vue'
import SubjectEditDialog from '@/components/SubjectEditDialog.vue'
import SubjectImportDialog from '@/components/SubjectImportDialog.vue'
import { notifyBookChanged } from '@/utils/bookChangeBroadcast'
import { useUrlConditions } from '@/composables/useUrlConditions'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { useSessionStore } from '@/stores/session'
import { CATEGORY_LABEL } from '@/utils/subjectCode'
import { SEARCH_AUTO_DEPTH, rowOpen, searchNamed } from '@/utils/subjectSearch'

const store = useSessionStore()
const tree = ref([])
let loadedContext = null
const keyword = ref('')
const appliedKeyword = ref('')

/**
 * 科目树的加载守卫：只认最新一趟。
 *
 * 账套 / 年度一变，整页会重挂（MainLayout 的 viewKey），那种旧响应写进的是
 * 一个**已经销毁的实例**，用户看不见 —— 所以要管的是**页内**的重载：
 * 编辑弹窗保存后的 load()、导入后的 load()、删除后的 load()，三条路都可能
 * 同时在途。慢的那一趟晚到，就把**已经被删掉的科目**又画回树上，
 * 用户看着像「删不掉」。口径与账簿三视图一致（composables/useLatestLoad.js）。
 */
const { loading, error: loadError, run, isStale, invalidate } = useLatestLoad('subject/tree')
let alive = true

onBeforeUnmount(() => {
  alive = false
  invalidate()
})

/**
 * 这一页的**写动作**在途守卫（审计 §7 路线图 44 / §3.29 同款修法）。
 *
 * 这一页只有一个写动作：**删除科目**。双击「删除」→ 两个 DELETE 并发 →
 * 第一个删成功，第二个拿到的是 404「科目不存在」——
 * 用户刚看到「已删除」，转眼又一条红字，像删除失败了。
 *
 * 后端**不是**幂等的（`delete_subject` 先 `db.get` 再查引用，
 * 删过就找不到了），所以这道闸只能在前端。
 *
 * 一次只允许一段在途：删除途中把「下级 / 编辑 / 新增 / 导入并覆盖」一起按住 ——
 * 「导入并覆盖」是**整年覆盖**，跟一个正在删除的科目撞上，科目表会残缺。
 */
const busy = ref(false)

/** 正在删的那一行（转圈只给这一行，不是满屏都在转）。 */
const removingId = ref(null)

/**
 * 筛选关键字 ↔ URL。
 *
 * 标签栏不做 keep-alive：切走再切回来就是组件重建，条件只活在组件里的话，
 * 回来必然被清空 —— 那就是「查询参数被重置」这个毛病。所以条件住进 URL，
 * 标签栏记的完整地址带着它，回来还是那一组条件。
 */
const { restore } = useUrlConditions({
  kw: {
    type: 'str',
    get: () => appliedKeyword.value,
    set: (v) => { keyword.value = v; appliedKeyword.value = v },
  },
})
const visible = ref(false)
const parentId = ref(null)
const editVisible = ref(false)
const editingSubject = ref(null)
const importVisible = ref(false)

/**
 * **当前年度**。
 *
 * 科目表每个年度各有一份（后端迁移 0032）：2026 与 2027 各有自己的
 * 科目表、各有自己的期初。这一页看的是顶栏选中的那一年 ——
 * 「导入并覆盖」也只覆盖那一年，别的年度的科目表一行都不动。
 */
const year = computed(() => store.currentYear || store.currentBook?.latest_year || 0)

const rule = computed(() => store.currentBook?.subject_code_rule || '4-2-2-2')

/**
 * 编码列宽按**本账套的编码规则**算，不写死。
 *
 * 科目树的缩进和展开图标都压在这一列里，最深一级实际要占：
 *   缩进（级数 − 1）× 16px + 展开图标 23px + 编码本身「各级段长之和」位数字
 *   （实测约 8.8px/位，这里按 9px 留余量）+ 单元格左右各 12px 内边距。
 *
 * 写死 180px 只够 4-2-2-2：碰上 4-2-2-2-2 这种五级账套，最深的十二位编码
 * 放不下就会折成两行 —— .cell 的行高跟着翻倍，整行比别的行高一截，
 * 看着就像这行错位了。下限 120px，免得短编码的账套白占地方。
 */
const codeWidth = computed(() => {
  const parts = String(rule.value).split('-').map(Number)
  const digits = parts.reduce((sum, n) => sum + n, 0)
  return Math.max(120, (parts.length - 1) * 16 + 23 + digits * 9 + 24)
})

// ------------------------------------------------------------------ 搜索
//
// 筛选放在前端做：整棵树一次加载，表格只渲染当前展开可见的行。
//
// 命中项**连同它下面整棵子树**一起留下 —— 科目是表，搜到 1122 却看不到
// 112201/112202，等于还得再搜一次。不命中的节点只保留有命中的后代那条路径，
// 祖先路径必须留全，可见行的嵌套深度与逐级展开都依赖它。
//
// **命中的口径是这一页自己的契约**：筛选框上写的是「按编码或名称筛选」，
// 就是编码或名称（子串）。全应用那一份 `matchSubject` 还多一条拼音首字母，
// 但拼音字典要另外加载（选择器是聚焦时才加载的），在这一页时灵时不灵 ——
// 「有时搜得到、有时搜不到」比「搜不到」更糟。
//
// 而「摊开几级」是**同一件事**，跟选择器共用一份判定（`searchNamed` /
// `rowOpen` / `SEARCH_AUTO_DEPTH`）：判定只有一套，「用什么算命中」由各页面
// 作为参数传进去。

/** 这一页的命中口径：编码或名称（子串）。 */
function matchTree(s, kw) {
  const k = String(kw ?? '').trim().toLowerCase()
  if (!k) return true
  return String(s.code ?? '').toLowerCase().includes(k)
    || String(s.name ?? '').toLowerCase().includes(k)
}

/** 这个节点是不是命中了筛选关键字。 */
function isHit(node, kw) {
  return matchTree(node, kw)
}

/**
 * 剪掉不相关的枝，**留下命中的那几支**。
 *
 * **命中项的整棵子树都留着**（下面这条就是为它写的）：下级的名字不含
 * 关键字是常事（搜「费用」→ 销售费用 → 广告费、交通费），剪掉它们，
 * 这一支就再也点不开 —— 行上连 ▸ 都不画（子节点被剪光了），
 * 人看到的就是「搜到了却看不到下级」（用户 2026-11-15 报，同一个毛病）。
 *
 * 摊开几级仍然是另一件事（`expandKeys` / `autoDepth`）：树留全了，
 * 画出来的行还是按级数来，不会一下子推出几十行。
 */
function pruneTree(nodes, kw) {
  const out = []
  for (const node of nodes) {
    if (isHit(node, kw)) {
      // 命中：整棵子树原样留着（不剪）
      out.push({ ...node })
      continue
    }
    const children = pruneTree(node.children || [], kw)
    if (children.length) out.push({ ...node, children })
  }
  return out
}

/**
 * 摊平成「带 parent_id 与嵌套深度」的一维列表。
 *
 * `utils/subjectSearch` 那套判定按 parent_id 算级次（`levelOf`），
 * 而接口给的是**嵌套树**（每个节点带 children）。摊平只是为了喂它。
 * 摊平时顺手记下**嵌套深度**：那是树里最可信的级次 —— 不信库里那个 `level`
 * 字段（改挂父级之后要等后端重算才准，见 subjectSearch::levelOf 的理由）。
 */
function flattenSubjects(nodes, parentId = null, depth = 0, out = []) {
  for (const n of nodes || []) {
    out.push({ ...n, parent_id: parentId, depth })
    flattenSubjects(n.children || [], n.id, depth + 1, out)
  }
  return out
}

/**
 * 默认摊到第几级（0 起：1 = 显示到第二级）。
 *
 * 用户 2026-10-29 批注：「科目表默认显示下一级。筛选条件为空或者为 1 级科目的时候，
 * 最多显示到 2 级科目，筛选条件是 2 级科目的时候，最多显示到 3 级，以此类推。
 * 防止一次性展开太多级。」
 *
 * **这条规矩不是新写的**：科目选择面板（`utils/subjectSearch.js`）早就是这么做的 ——
 * 指名了第几级就显示到第几 + 1 级，指不出名来（敲的是个片段、命中一大片）
 * 只摊到第二级。同一件事、同一套判定，所以**共用那一份**，不另起一套口径：
 * 两边算出不一样的深度，用户在两个页面看到同一棵树的两种摊法。
 *
 * 「指名」= 编码或名称全等，或者全表只有它一条命中（`searchNamed`）。
 */
function autoDepthOf(flat, kw) {
  const named = searchNamed(flat, kw, matchTree)
  return named ? named.level : SEARCH_AUTO_DEPTH
}

/** 展开的科目 id；仍用 rowOpen 统一默认深度与手动开合的优先级。 */
function expandKeysOf(nodes, autoDepth, expanded = null, collapsed = null) {
  const keys = []
  const walk = (list, depth) => list.forEach((n) => {
    const hasKids = (n.children || []).length > 0
    const id = String(n.id)
    if (rowOpen({ hasKids, depth, searching: true, autoDepth, expanded, collapsed, id })) {
      keys.push(id)
    }
    walk(n.children || [], depth + 1)
  })
  walk(nodes || [], 0)
  return keys
}

/**
 * 只遍历已展开的分支，并去掉 children，避免 el-table 再次递归渲染隐藏行。
 * 原始科目树不变，新增下级等弹窗仍使用完整数据。
 */
function visibleRowsOf(nodes, keys) {
  const expanded = new Set(keys)
  const rows = []
  const walk = (list, depth) => {
    for (const node of list) {
      const { children = [], ...subject } = node
      const open = expanded.has(String(node.id))
      rows.push({ ...subject, _depth: depth, _hasKids: children.length > 0, _expanded: open })
      if (open) walk(children, depth + 1)
    }
  }
  walk(nodes, 0)
  return rows
}

/**
 * 用户手动开过 / 关过的行；筛选、重载时保留意愿，不被默认深度覆盖。
 */
const rowExpandOverrides = ref(new Map())

/**
 * 用户点过的行 → `rowOpen` 要的那两个集合（人点开的 / 人点收的）。
 *
 * `utils/subjectSearch.js` 的 `rowOpen` 本来就管这三件事：默认摊到哪一级、
 * **人点开的一律作数**、**人点收的压过一切**。后两件正是这一页要的。
 */
const manualSets = computed(() => {
  const expanded = new Set()
  const collapsed = new Set()
  for (const [id, open] of rowExpandOverrides.value) {
    if (open) expanded.add(String(id))
    else collapsed.add(String(id))
  }
  return { expanded, collapsed }
})

/** 箭头点击只更新用户意愿，不再驱动 el-table 的全树展开状态。 */
function onExpandChange(row, expanded) {
  if (!row || row.id === undefined || row.id === null) return
  const next = new Map(rowExpandOverrides.value)
  next.set(String(row.id), !!expanded)
  rowExpandOverrides.value = next
}

function stopComposingEnter(e) {
  // 在捕获阶段拦截输入法选词回车，避免未上屏时触发筛选，同时保持 applySearch 签名不变。
  if (e?.isComposing || e?.keyCode === 229) e.stopPropagation()
}

function applySearch() {
  appliedKeyword.value = keyword.value.trim()
}

const isFiltering = computed(() => !!appliedKeyword.value)
const filtered = computed(() =>
  isFiltering.value ? pruneTree(tree.value, appliedKeyword.value.toLowerCase()) : tree.value)

const flatSubjects = computed(() => flattenSubjects(tree.value))
const autoDepth = computed(() => autoDepthOf(flatSubjects.value, appliedKeyword.value))
const expandKeys = computed(() => expandKeysOf(
  filtered.value,
  autoDepth.value,
  manualSets.value.expanded,
  manualSets.value.collapsed,
))
const visibleRows = computed(() => visibleRowsOf(filtered.value, expandKeys.value))

/**
 * 「命中 N 个科目」数的是**真正命中的那些**。
 *
 * 以前数的是剪枝后树上的全部节点 —— 那是「结果里留下了多少行」，不是「命中多少」。
 * 摊开深度一改，这两者就对不上了：命中 3 个、树上留着 6 行，而摊开的深度又只
 * 露出其中一部分，数字与眼前的行数八竿子打不着。标签写的是「命中」，就数命中。
 */
const hitCount = computed(() => {
  if (!isFiltering.value) return 0
  let total = 0
  for (const s of flatSubjects.value) if (isHit(s, appliedKeyword.value)) total += 1
  return total
})

async function load() {
  if (!alive) return
  const bookId = store.bookId
  const targetYear = year.value
  if (!bookId || !targetYear) {
    tree.value = []
    loadedContext = null
    return
  }
  if (!loadedContext || loadedContext.bookId !== bookId || loadedContext.year !== targetYear) {
    tree.value = []
  }
  let d
  try {
    d = await run(() => api.subjectTree(bookId, { year: targetYear }))
  } catch (e) {
    // 加载失败**不是**「没有科目」：这两件事在页面上长得一模一样。
    // 拦截器已经弹过提示了，这里只要别让它变成一个没人接的 rejection ——
    // 同范围刷新可留上一份；切范围时前面已经清空，不能把旧年度树留在新标题下。
    return
  }
  // 过期的那一趟：条件早就被改掉了，写进去就是「树上还是旧账套的科目」。
  if (!alive || isStale(d) || store.bookId !== bookId || year.value !== targetYear) return
  tree.value = d
  loadedContext = { bookId, year: targetYear }
}

/**
 * 科目表改了：这一册的**本地副本**要作废，还要把别的页面叫醒。
 *
 * 明细账那一页把科目树存在本地（用户 2026-11-23 定的规矩：进页面不刷新）。
 * 科目表改了而副本不换，那份副本就是一份旧账 —— 在明细账的筛选栏里
 * 填一个刚建出来的科目编码，搜不到；展开一个上级，下级也是旧的
 * （用户 2026-11-23 报的就是这条）。
 *
 * 两件事各管一头：
 * · ``invalidateBook`` —— 作废**这一本**的本地副本（条件留着，刷的是数据）；
 * · ``notifyBookChanged`` —— 告诉同浏览器别的标签页，以及别的设备
 *   （靠版本轮询那条路）。
 */
async function onSubjectsChanged(bookId = store.bookId, targetYear = year.value) {
  ledgerCache.invalidateBook(bookId)
  notifyBookChanged(bookId, 'subject-changed')
  if (!alive || store.bookId !== bookId || year.value !== targetYear) return
  await load()
}

function openCreate(parent = null) {
  parentId.value = parent?.id || null
  visible.value = true
}

function openEdit(subject) {
  editingSubject.value = subject
  editVisible.value = true
}

async function onImported() {
  if (!alive) return
  const bookId = store.bookId
  const targetYear = year.value
  await store.loadBooks()
  await onSubjectsChanged(bookId, targetYear)
  if (!alive) return
  if (store.bookId === bookId && year.value === targetYear) ElMessage.success('科目表已覆盖导入')
  else ElMessage.success('原账套的科目表已覆盖导入')
}

/**
 * 写动作的统一入口：同一时刻只允许一段在途。
 *
 * 早退放在这里，而不是每个动作里各写一遍 —— 各写一遍的话，
 * 以后再加一个写动作就会漏掉一处（这正是这个 bug 能长期存活的原因）。
 */
async function withBusy(fn) {
  if (!alive || busy.value) return
  busy.value = true
  try {
    await fn()
  } finally {
    busy.value = false
    removingId.value = null
  }
}

async function remove(row) {
  const bookId = store.bookId
  const targetYear = year.value
  if (!bookId || !targetYear) return
  await withBusy(async () => {
    try {
      await ElMessageBox.confirm(`确认删除科目 ${row.code} ${row.name}？`, '删除', { type: 'warning' })
    } catch {
      return // 用户点了「取消」—— 不是错误
    }
    if (!alive) return
    if (store.bookId !== bookId || year.value !== targetYear) {
      ElMessage.warning('账套或年度已切换，未删除原科目')
      return
    }
    removingId.value = row.id
    try {
      await api.deleteSubject(bookId, row.id)
    } catch {
      // 拦截器已经弹过原因了（科目已被凭证使用 / 存在下级 / 有期初余额）。
      // 这里吞掉，别让「删除失败」变成一个没人接的 promise rejection ——
      // 否则控制台里躺一条红字，而用户看到的是「已删除」。
      return
    }
    ledgerCache.invalidateBook(bookId)
    notifyBookChanged(bookId, 'subject-changed')
    if (!alive) return
    if (store.bookId !== bookId || year.value !== targetYear) {
      ElMessage.success('已删除原账套的科目')
      return
    }
    ElMessage.success('已删除')
    await load()
  })
}

onMounted(() => {
  // 筛选关键字从 URL 复原（标签栏切回来时带着它）
  restore()
  load()
})
// 换账套、换年度都要重取：另一个年度是**另一张**科目表
watch(() => [store.bookId, year.value], load)
</script>

<style scoped>
.subject-code {
  display: inline-flex;
  align-items: center;
  vertical-align: middle;
  white-space: nowrap;
}
.subject-toggle,
.subject-toggle-placeholder {
  flex: 0 0 20px;
  width: 20px;
  height: 20px;
  margin-right: 3px;
}
.subject-toggle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--el-text-color-secondary);
  font: inherit;
  cursor: pointer;
}
.subject-toggle:hover {
  background: var(--el-fill-color);
  color: var(--el-color-primary);
}
.subject-toggle:focus-visible {
  outline: 2px solid var(--el-color-primary);
  outline-offset: 1px;
}
.subject-toggle .el-icon {
  font-size: 12px;
  transition: transform 0.15s ease;
}
.subject-toggle .is-expanded {
  transform: rotate(90deg);
}
@media (prefers-reduced-motion: reduce) {
  .subject-toggle .el-icon { transition: none; }
}
</style>
