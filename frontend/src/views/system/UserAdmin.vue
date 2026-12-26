<template>
  <div class="page">
    <el-card shadow="never">
      <template #header>
        <div class="card-head">
          <span class="title">用户与账套授权</span>
          <span class="hint">权限落在数据库的「用户 × 账套」授权表上，前端按钮只是提示，真正拦截在后端。</span>
        </div>
      </template>

      <el-alert
        v-if="!isAdmin" type="info" :closable="false" show-icon class="mb"
        title="只有系统管理员（admin）可以增删用户和调整授权。"
      />

      <div class="row mb">
        <el-button type="primary" :disabled="!isAdmin || busy || regBusy" @click="openCreate">
          <el-icon><Plus /></el-icon>&nbsp;新建用户
        </el-button>
      </div>

      <!-- 自助注册开关。放这一页是因为它回答的就是「谁能建号」，
           与上面的用户表是同一件事的两端：管理员开号，或者放开门让本人开。
           关掉时登录页上的「注册」页签整个消失（前端只藏入口，
           真正的闸门在 /api/auth/register，见 backend/app/api/auth.py）。 -->
      <div class="row mb reg-row">
        <span class="title">允许自助注册</span>
        <el-switch v-model="registration" :loading="regBusy" :disabled="!isAdmin || regBusy || busy"
                   @change="toggleRegistration" />
        <span class="hint">
          {{ registration ? '任何人都能用手机号自行建号，建号后仍需管理员分配账套' : '关闭，登录页不显示注册入口' }}
        </span>
      </div>

      <!-- 登录防护的形态：把「所有请求算作同一个来源」这件事**显式化**。
           平时它是隐形的（代码是 fail-closed 的，配错的后果不是报错而是
           误伤），没人知道就没人能修。 -->
      <el-alert
        v-if="protection && protection.source_bucketing && protection.source_bucketing.shared_bucket"
        type="warning" :closable="false" show-icon class="mb"
        title="登录的 IP 节流当前是「全站一个桶」"
        :description="protection.source_bucketing.shared_bucket_reason +
          ' 改法：' + (protection.source_bucketing.fix_hint || '')"
      />

      <el-table v-loading="loading" :data="users" border size="default">
        <el-table-column prop="username" label="账号" width="130" />
        <el-table-column prop="real_name" label="姓名" width="130" />
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="row.active ? 'success' : 'info'">
              {{ row.active ? '启用' : '停用' }}
            </el-tag>
          </template>
        </el-table-column>
        <!-- 锁定状态。递进式锁定下这一列要说清三件事：锁没锁、第几轮
             （决定下次锁多久）、还剩多久 —— 只显示「已锁定」的话，
             管理员不知道该等还是该解。 -->
        <el-table-column label="锁定" width="160">
          <template #default="{ row }">
            <el-tag v-if="row.locked" size="small" type="danger">
              第 {{ row.lock_level }} 轮 · {{ leftText(row) }}
            </el-tag>
            <span v-else-if="row.failed_logins" class="muted">
              已错 {{ row.failed_logins }} 次
            </span>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
        <el-table-column label="账套授权" min-width="420">
          <template #default="{ row }">
            <template v-if="row.books.length">
              <el-tag
                v-for="b in row.books" :key="b.book_id" size="small" class="mr"
                :type="ROLE_TAG[b.role]"
              >
                {{ bookLabel(b.book_id) }} · {{ ROLE_CN[b.role] }}
              </el-tag>
            </template>
            <span v-else class="muted">未授权任何账套</span>
          </template>
        </el-table-column>
        <!-- 拓展功能：管理员逐个点名谁看得见。判据在模块自己那张授权表上
             （sharedcard_access / periodic_access）—— 没授权的人侧栏里不摆
             那一项，接口也一律 404。
             改完即存、以服务端回值为准：多一个「保存」按钮就多一次
             「以为改了其实没保存」，与上面的自助注册开关同一个道理。 -->
        <el-table-column label="拓展功能" width="150">
          <template #default="{ row }">
            <el-checkbox :model-value="!!row.extensions?.sharedcard"
                         :disabled="!isAdmin || extBusy.has(row.id) || busy || regBusy"
                         @change="(v) => saveExtension(row, 'sharedcard', v)">共享卡对账</el-checkbox>
            <br />
            <el-checkbox :model-value="!!row.extensions?.periodic"
                         :disabled="!isAdmin || extBusy.has(row.id) || busy || regBusy"
                         title="取消后该用户打不开周期记账，他配的规则也不会再被每日任务自动补记"
                         @change="(v) => saveExtension(row, 'periodic', v)">周期记账</el-checkbox>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="290" align="center">
          <template #default="{ row }">
            <el-button link type="primary" :disabled="!isAdmin || busy || regBusy"
                       @click="openBooks(row)">授权</el-button>
            <el-button link type="primary" :disabled="!isAdmin || busy || regBusy"
                       @click="openReset(row)">重置密码</el-button>
            <!-- 解锁只在真的锁着时才可点：按钮常驻但置灰，比「有时突然
                 多出一个按钮」好 —— 管理员一眼就知道这个位置管这件事。 -->
            <el-button link type="warning" :disabled="!isAdmin || !row.locked || busy || regBusy"
                       @click="unlock(row)">解锁</el-button>
            <el-button link type="danger"
                       :disabled="!isAdmin || row.username === 'admin' || busy || regBusy || extBusy.has(row.id)"
                       @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- 新建用户 -->
    <el-dialog v-model="dlgUser" title="新建用户" width="520px"
               :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy">
      <el-form :model="userForm" label-width="86px">
        <el-form-item label="账号">
          <el-input v-model="userForm.username" :maxlength="USERNAME_MAX" show-word-limit
                    :disabled="busy" />
        </el-form-item>
        <el-form-item label="姓名">
          <el-input v-model="userForm.real_name" :maxlength="REAL_NAME_MAX" show-word-limit
                    :disabled="busy" />
        </el-form-item>
        <el-form-item label="初始密码">
          <el-input v-model="userForm.password" type="password" show-password
                    :placeholder="`至少 ${PASSWORD_MIN} 位`" :disabled="busy" />
        </el-form-item>
      </el-form>
      <el-divider content-position="left">账套授权</el-divider>
      <el-table :data="bookRows" size="small" border max-height="280">
        <el-table-column prop="label" label="账套" min-width="230" />
        <el-table-column label="角色" width="180">
          <template #default="{ row }">
            <el-select v-model="userForm.books[row.id].role" size="small" style="width: 100%"
                       :disabled="busy">
              <el-option v-for="r in ROLES" :key="r" :label="ROLE_CN[r]" :value="r" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="授权" width="80" align="center">
          <template #default="{ row }">
            <el-checkbox v-model="userForm.books[row.id].on" :disabled="busy" />
          </template>
        </el-table-column>
      </el-table>
      <template #footer>
        <el-button :disabled="busy" @click="dlgUser = false">取消</el-button>
        <el-button type="primary" :loading="busy" :disabled="busy" @click="saveUser">创建</el-button>
      </template>
    </el-dialog>

    <!-- 调整授权 -->
    <el-dialog v-model="dlgBooks" :title="`调整授权 · ${target?.real_name || target?.username || ''}`" width="520px"
               :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy">
      <el-table :data="bookRows" size="small" border max-height="320">
        <el-table-column prop="label" label="账套" min-width="230" />
        <el-table-column label="角色" width="180">
          <template #default="{ row }">
            <el-select v-model="grant.books[row.id].role" size="small" style="width: 100%"
                       :disabled="!grant.books[row.id].on || busy">
              <el-option v-for="r in ROLES" :key="r" :label="ROLE_CN[r]" :value="r" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="授权" width="80" align="center">
          <template #default="{ row }">
            <el-checkbox v-model="grant.books[row.id].on" :disabled="busy" />
          </template>
        </el-table-column>
      </el-table>
      <template #footer>
        <el-button :disabled="busy" @click="dlgBooks = false">取消</el-button>
        <el-button type="primary" :loading="busy" :disabled="busy" @click="saveBooks">保存</el-button>
      </template>
    </el-dialog>

    <!-- 重置密码 -->
    <el-dialog v-model="dlgReset" title="重置密码" width="420px"
               :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy">
      <el-form label-width="80px" @submit.prevent="savePassword">
        <el-form-item label="用户">
          <span>{{ target?.real_name || target?.username }}</span>
        </el-form-item>
        <el-form-item label="新密码">
          <el-input v-model="newPassword" type="password" show-password
                    :placeholder="`至少 ${PASSWORD_MIN} 位`" :disabled="busy"
                    @keyup.enter="savePassword" />
        </el-form-item>
      </el-form>
      <!-- 重置密码 = 撤销该账号的全部在用令牌（审计 P2-01）。
           这条以前不做，于是「密码泄露后重置密码」根本挡不住旧令牌。
           代价是这个人要重新登录一次 —— 得让人看见，不然会以为是系统坏了。 -->
      <el-alert
        type="warning" :closable="false" show-icon
        :title="resetHint" class="mb"
      />
      <template #footer>
        <el-button :disabled="busy" @click="dlgReset = false">取消</el-button>
        <el-button type="primary" :loading="busy" :disabled="busy" @click="savePassword">重置</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onBeforeUnmount, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus } from '@element-plus/icons-vue'
import * as sysApi from '@/api/system'
import { useSessionStore } from '@/stores/session'
import { errorText } from '@/utils/errorText'
import { notifyGrantsChanged } from '@/utils/grantsEvent'

const store = useSessionStore()
const router = useRouter()
const users = ref([])
const books = ref([])
const loading = ref(false)
const busy = ref(false)

// 正在保存「拓展功能」的用户 id。两个勾共用一个排队位：不串行的话，
// 连点两下就是两个请求赛跑，先发后到的那次会把另一次的结果盖掉。
const extBusy = reactive(new Set())

// 自助注册开关。开关拨动即保存，没有「保存」按钮 —— 一个开关多一次提交就多
// 一次「我以为改了其实没保存」的机会。失败时回滚到后端的真实值。
const registration = ref(false)
const regBusy = ref(false)

// 登录防护的当前形态。**读不到就当作没有提示**（不是「没有风险」）——
// 拿不到状态时不该在界面上断言任何事。
const protection = ref(null)

const ROLES = ['OWNER', 'ACCOUNTANT', 'VIEWER']
const ROLE_CN = { OWNER: '负责人', ACCOUNTANT: '会计', VIEWER: '只读' }
const ROLE_TAG = { OWNER: 'danger', ACCOUNTANT: 'primary', VIEWER: 'info' }

// 入参约束 —— **与后端同一套口径**（backend/app/api/system.py）。
//
// 为什么前端也要写一遍：后端的 422 说的是「字段太长」，而管理员看到的是
// 一句「数据库内部错误」或者一个看不懂的校验数组（审计 P2-6）。
// **前端先挡住并说人话**，后端那份是最后一道网。
const USERNAME_MAX = 64        // 与 sys_user.username 的列宽一致
const REAL_NAME_MAX = 64       // 与 sys_user.real_name 的列宽一致
const PASSWORD_MIN = 6         // 与后端 PASSWORD_MIN_LENGTH 一致
const USERNAME_MIN = 2

// 账号的形状约束：不能有空白与控制字符（换行会写进审计日志与告警邮件，
// 把一行撑成两行 —— 看起来像多了一条记录）。
const USERNAME_BAD = new RegExp('[\\s\\x00-\\x1f\\x7f]')

// 密码策略：**只有长度**（与后端 app/core/security.py 同一把尺）。
//
// **不再要求两类字符**（用户 2026-10-23 定的口径）：全部数字也认。
// 真正兜底的是登录失败锁定与 PBKDF2 的成本，不是字符的花样；要求「两类」
// 拦下的是随手敲出来的数字串，而那种密码本来就不该被禁止 —— 逼人为了凑
// 花样写一个自己记不住的密码，净损失。
function passwordProblem(password) {
  if (!password) return '密码不能为空'
  if (password.length < PASSWORD_MIN) return `密码至少 ${PASSWORD_MIN} 位`
  return ''
}

function usernameProblem(username) {
  if (!username) return '账号不能为空'
  if (username.length < USERNAME_MIN) return `账号至少 ${USERNAME_MIN} 位`
  if (username.length > USERNAME_MAX) return `账号最长 ${USERNAME_MAX} 位`
  if (USERNAME_BAD.test(username)) {
    return '账号不能包含空格、换行或控制字符（它会写进审计日志与告警邮件）'
  }
  return ''
}

const isAdmin = computed(() => store.isAdmin)

const dlgUser = ref(false)
const dlgBooks = ref(false)
const dlgReset = ref(false)
const target = ref(null)
const newPassword = ref('')
const userForm = reactive({ username: '', real_name: '', password: '', books: {} })
const grant = reactive({ books: {} })

// **账套一律只写账套名，不写单位名**（用户 2026-10-22 批注：「不显示单位名」）。
//
// 单位名（公司名）是**建账套时填的抬头**，不是账套的地址：全站顶上的账套
// 选择框早就是只写账套名（见 MainLayout），Excel 导出的抬头也不带单位名
// （ARCHITECTURE.md §8「Excel 导出的抬头：一律不带单位名」），而授权表里
// 认的也是**账套**。
// 授权这一列要回答的是「这个人能碰哪本账」，写成「启明物业管理有限公司 ·
// 启明物业 · 负责人」把答案埋在一串抬头里 —— 管理员扫一眼标签反而看不清
// 是哪本账，也把一列撑得横着拖。
//
// 真认不出是哪一个时（同名账套），退回到 `#id` —— 那才是唯一能区分的东西。
const bookRows = computed(() =>
  // 年度是账套的属性，账套本身不再按年度拆开，所以这里不带年份
  books.value.map((b) => ({ id: b.id, label: b.name }))
)
const bookLabel = (id) => {
  const b = books.value.find((x) => x.id === id)
  return b ? b.name : `#${id}`
}

function blankGrant() {
  const g = {}
  books.value.forEach((b) => { g[b.id] = { on: false, role: 'ACCOUNTANT' } })
  return g
}

let loadSeq = 0
// 自助注册开关独立于整张用户/账套列表：用户可在初始加载尚未取回配置时
// 直接保存新状态，此时旧配置回包（无论成功或失败）都不能把开关拨回去。
let registrationSeq = 0
let alive = true

onBeforeUnmount(() => {
  alive = false
  loadSeq += 1
})

async function load() {
  if (!alive) return
  const seq = ++loadSeq
  if (typeof loading !== 'undefined') loading.value = true
  try {
    const nextUsers = await sysApi.users()
    if (!alive || seq !== loadSeq) return
    const nextBooks = await sysApi.allBooks()
    if (!alive || seq !== loadSeq) return
    // 等用户与账套列表都取回后再一起渲染，避免授权列先闪出「#id · 角色」再跳成账套名。
    books.value = nextBooks
    users.value = nextUsers
  } finally {
    if (typeof loading !== 'undefined' && seq === loadSeq) loading.value = false
  }
  const regSeq = registrationSeq
  try {
    const reg = await sysApi.getRegistration()
    if (alive && seq === loadSeq && regSeq === registrationSeq) {
      registration.value = !!reg?.registration_enabled
    }
  } catch {
    if (alive && seq === loadSeq && regSeq === registrationSeq) {
      // 读不到就当作关闭：这一行控制的是一个安全相关开关，
      // 显示成「开」而后端其实关着，比反过来更危险。
      registration.value = false
    }
  }
  if (!alive || seq !== loadSeq) return
  try {
    const nextProtection = await sysApi.getLoginProtection()
    if (!alive || seq !== loadSeq) return
    protection.value = nextProtection
  } catch {
    if (!alive || seq !== loadSeq) return
    // 拿不到就**什么都不显示** —— 界面不该在没确认过状态时断言任何事。
    protection.value = null
  }
}

async function toggleRegistration(value) {
  if (!alive) return
  if (regBusy.value || busy.value) {
    registration.value = !value
    return
  }
  const before = !value
  regBusy.value = true
  registrationSeq += 1
  try {
    const reg = await sysApi.setRegistration(value)
    registrationSeq += 1
    if (!alive) return
    registration.value = !!reg?.registration_enabled
    ElMessage.success(value ? '已开放自助注册' : '已关闭自助注册')
  } catch (e) {
    registrationSeq += 1
    if (!alive) return
    // 拨回去：让界面回到后端确认过的那个状态，而不是停在没保存上的假象。
    registration.value = before
    ElMessage.error(errorText(e, '保存失败'))
  } finally {
    regBusy.value = false
  }
}

function openCreate() {
  if (busy.value || regBusy.value) return
  Object.assign(userForm, {
    username: '', real_name: '', password: '', books: blankGrant(),
  })
  dlgUser.value = true
}

async function saveUser() {
  if (!alive || busy.value) return
  // 前端先挡并说人话。后端那份是最后一道网（审计 P2-6/P2-7：
  // 超长与畸形输入在后端是 422，但把 422 原样弹给管理员并不能告诉她怎么改）。
  const nameProblem = usernameProblem(userForm.username)
  if (nameProblem) {
    ElMessage.warning(nameProblem)
    return
  }
  if (userForm.real_name.length > REAL_NAME_MAX) {
    ElMessage.warning(`姓名最长 ${REAL_NAME_MAX} 位`)
    return
  }
  const pwdProblem = passwordProblem(userForm.password)
  if (pwdProblem) {
    ElMessage.warning(pwdProblem)
    return
  }
  busy.value = true
  try {
    try {
      await sysApi.createUser({
        username: userForm.username,
        real_name: userForm.real_name,
        password: userForm.password,
        books: Object.entries(userForm.books)
          .filter(([, v]) => v.on)
          .map(([bookId, v]) => ({ book_id: Number(bookId), role: v.role })),
      })
    } catch (e) {
      if (alive) ElMessage.error(errorText(e, '创建失败'))
      return
    }
    if (!alive) return
    ElMessage.success('已创建')
    dlgUser.value = false
    try {
      await load()
    } catch {
      if (alive) ElMessage.warning('用户已创建，但列表刷新失败；请刷新后查看')
    }
  } finally {
    busy.value = false
  }
}

function openBooks(row) {
  if (busy.value || regBusy.value) return
  target.value = row
  grant.books = blankGrant()
  row.books.forEach((b) => { grant.books[b.book_id] = { on: true, role: b.role } })
  dlgBooks.value = true
}

async function saveBooks() {
  if (!alive || busy.value) return
  const targetId = target.value?.id
  if (!targetId) return
  const payload = Object.entries(grant.books)
    .filter(([, v]) => v.on)
    .map(([bookId, v]) => ({ book_id: Number(bookId), role: v.role }))
  busy.value = true
  try {
    let saved
    try {
      saved = await sysApi.setUserBooks(targetId, payload)
    } catch {
      return
    }
    if (!alive) return
    dlgBooks.value = false
    // 收回某人**最后一份**授权时，后台会把那本零成员的账套连带全部凭证一并
    // 删掉（产品口径：没人有权的账谁也打不开、也删不了）。这句话必须说出来
    // —— 否则操作者以为自己只是改了个权限。
    const gone = saved?.deleted_books || []
    if (gone.length) {
      ElMessage.warning({
        message: `授权已保存；${gone.map((b) => `「${b.name}」(${b.vouchers} 张凭证)`).join('、')} 已零成员，连同全部凭证一并删除。`,
        duration: 8000,
      })
    } else {
      ElMessage.success('授权已保存')
    }
    try {
      await load()
    } catch {
      if (alive) ElMessage.warning('授权已保存，但列表刷新失败；请刷新后查看')
    }
  } finally {
    busy.value = false
  }
}

function openReset(row) {
  if (busy.value || regBusy.value) return
  target.value = row
  newPassword.value = ''
  dlgReset.value = true
}

const resetHint = computed(() =>
  target.value?.id === store.user?.id
    ? '重置后你自己的登录状态也会失效，需要用新密码重新登录。'
    : `重置后「${target.value?.real_name || target.value?.username || ''}」在所有设备上的登录状态会立即失效，需要用新密码重新登录。`
)

async function savePassword() {
  if (!alive || busy.value) return
  // **与建号同一个下限**（后端两条路径共用一套判据，审计 P2-1）。
  const pwdProblem = passwordProblem(newPassword.value)
  if (pwdProblem) {
    ElMessage.warning(pwdProblem)
    return
  }
  const userId = target.value?.id
  if (userId === undefined || userId === null) return
  const isSelf = userId === store.user?.id
  const password = newPassword.value
  busy.value = true
  try {
    try {
      await sysApi.updateUser(userId, { password })
    } catch (e) {
      if (alive) ElMessage.error(errorText(e, '重置失败'))
      return
    }
    if (!alive) {
      if (isSelf) {
        store.logout()
        router.push({ name: 'login' })
      }
      return
    }
    ElMessage.success(
      isSelf
        ? '密码已重置。你的登录状态已失效，正在跳转到登录页…'
        : '密码已重置，该账号已登录的会话已全部失效'
    )
    dlgReset.value = false
    if (isSelf) {
      // 自己重置自己的密码 = 自己的令牌也被撤销了。与其等下一次请求撞 401
      // 再被全局拦截器踢出去，不如当场说清楚。
      store.logout()
      router.push({ name: 'login' })
    }
  } finally {
    busy.value = false
  }
}

async function remove(row) {
  if (!alive || busy.value || extBusy.has(row.id)) return
  const userId = row.id
  const username = row.username
  busy.value = true
  try {
    try {
      await ElMessageBox.confirm(
        `确定删除用户「${username}」吗？其授权会一并删除。` +
        '其中只有他一人有权限的账套会连同全部凭证与科目一起永久删除，没有回收站。',
        '删除用户', { type: 'warning' })
    } catch {
      return
    }
    if (!alive) return
    let result
    try {
      result = await sysApi.deleteUser(userId)
    } catch (e) {
      if (!alive) return
      // **把后端的话原样透出来**：删不掉时最常见的原因是「这是最后一个系统
      // 管理员」—— 那句话自带处置动作（先建一个管理员），比一句「删除失败」
      // 有用得多。
      ElMessage.error(errorText(e, '删除失败'))
      return
    }
    if (!alive) return
    // 同上：顺带被删掉的账套要显式说出来。
    const gone = result?.deleted_books || []
    if (gone.length) {
      ElMessage.warning({
        message: `已删除该账号；${gone.map((b) => `「${b.name}」(${b.vouchers} 张凭证)`).join('、')} 随之失去最后一个授权人，已一并删除。`,
        duration: 8000,
      })
    } else {
      ElMessage.success('已删除')
    }
    try {
      await load()
    } catch {
      if (alive) ElMessage.warning('用户已删除，但列表刷新失败；请刷新后查看')
    }
  } finally {
    busy.value = false
  }
}

// 锁定剩余时间的显示。
//
// **不做倒计时**：每秒刷新一次会让整张表一直在重绘，而管理员看一眼
// 「还剩 12 分钟」已经够判断「是等一等还是解掉」。真要精确到秒，
// 那一行信息的密度反而盖过了它要回答的问题。
//
// 剩余秒数是**后端算好的**（core/lockout.py::lock_summary）—— 前端不拿
// locked_until 去和浏览器时钟比，那会是一次口径分裂（而且用的是浏览器
// 时区，与服务端的 UTC 口径对不上）。
function leftText(row) {
  const sec = row.locked_left_seconds || 0
  if (sec <= 0) return '已到期'
  const min = Math.ceil(sec / 60)
  if (min < 60) return `剩 ${min} 分钟`
  return `剩 ${(min / 60).toFixed(1)} 小时`
}

async function unlock(row) {
  if (!alive || busy.value) return
  const userId = row.id
  const username = row.username
  busy.value = true
  try {
    try {
      await sysApi.unlockUser(userId)
    } catch {
      return
    }
    if (!alive) return
    ElMessage.success(`已解除「${username}」的锁定`)
    try {
      await load()
    } catch {
      if (alive) ElMessage.warning('锁定已解除，但列表刷新失败；请刷新后查看')
    }
  } finally {
    busy.value = false
  }
}

/** 改一项拓展功能的可见性。
 *
 *  **以服务端回值为准**：本地不回拨、不猜，成功后把整份 ``extensions``
 *  换成后端返回的那两个布尔值 —— 界面显示的永远是库里那一份。
 */
async function saveExtension(row, key, value) {
  if (!alive || busy.value || regBusy.value || extBusy.has(row.id)) return
  const userId = row.id
  extBusy.add(userId)
  try {
    const saved = await sysApi.setUserExtensions(userId, { ...row.extensions, [key]: !!value })
    if (!alive) return
    const current = users.value.find((user) => String(user.id) === String(userId))
    if (current) current.extensions = saved
    else row.extensions = saved
    // 改的是自己：侧栏得立刻跟上（否则看起来像没保存）。
    if (String(userId) === String(store.user?.id)) notifyGrantsChanged()
  } catch (e) {
    if (!alive) return
    // 失败时勾选框仍停在原来的位置（model-value 没有本地翻转），
    // 只把后端那句话（可能是「需要近期二次验证」）原样说出来。
    ElMessage.error(errorText(e, '拓展功能授权没有保存'))
  } finally {
    extBusy.delete(userId)
  }
}

onMounted(load)
</script>

<style scoped>
.row { display: flex; gap: 10px; align-items: center; }
.reg-row { gap: 12px; }
.mb { margin-bottom: 14px; }
.mt { margin-top: 14px; }
.mr { margin-right: 6px; }
.muted { color: #999; }
</style>
