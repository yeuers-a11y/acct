<template>
  <div class="login-page">
    <div class="login-shell">
      <aside class="login-brand" aria-hidden="true">
        <div class="brand-grid-bg" />
        <div class="brand-top">
          <div class="brand-mark">
            <svg viewBox="0 0 32 32" fill="none" xmlns="http://www.w3.org/2000/svg">
              <rect x="4" y="4" width="24" height="24" rx="6" stroke="currentColor" stroke-width="2" stroke-opacity="0.9" />
              <path d="M10 12H22M10 17H18M10 22H15" stroke="currentColor" stroke-width="2" stroke-linecap="round" />
              <circle cx="21" cy="20" r="2.5" fill="#2563EB" />
            </svg>
          </div>
          <span class="brand-pill">多账套财务平台</span>
        </div>

        <div class="brand-hero">
          <h1>财务记账系统</h1>
          <p class="brand-sub">多账套 · 凭证 · 账簿 · 报表</p>
        </div>

        <ul class="brand-points">
          <li>
            <span class="point-dot" />
            <div>
              <strong>多账套独立核算</strong>
              <span>独立维护科目体系、期初余额与会计期间</span>
            </div>
          </li>
          <li>
            <span class="point-dot" />
            <div>
              <strong>凭证账表实时联动</strong>
              <span>录入凭证即同步明细账、余额表与财务报表</span>
            </div>
          </li>
          <li>
            <span class="point-dot" />
            <div>
              <strong>借贷试算与期末结转</strong>
              <span>借贷平衡自动校验，损益结转与关账一步完成</span>
            </div>
          </li>
        </ul>

        <div class="brand-foot">财务记账系统</div>
      </aside>

      <div class="login-box">
        <div class="login-mobile-brand">
          <span class="mobile-mark">账</span>
          <div>
            <div class="mobile-title">财务记账系统</div>
            <div class="mobile-sub">多账套 · 凭证 · 账簿 · 报表</div>
          </div>
        </div>

        <!-- ------------------------------------------------ 二次验证：等邮件 -->
        <!-- v-if 而不是 v-else 的一层：二次验证进行中时，登录表单整个收起 -->
        <div v-if="store.mfa" class="mfa-box">
          <div class="mfa-title">
            <span class="mfa-badge"><el-icon><Message /></el-icon></span>
            <div>
              <h2>请查收验证邮件</h2>
              <p class="mfa-sub">完成邮箱确认后即可进入工作台</p>
            </div>
          </div>

          <div class="mfa-mail">
            <span class="mfa-mail-label">验证链接已发送到</span>
            <span class="mfa-mail-addr">{{ store.mfa.emailHint || '通知邮箱' }}</span>
          </div>

          <ol class="mfa-steps">
            <li v-for="(step, i) in MFA_STEPS" :key="step">
              <span class="mfa-step-n">{{ i + 1 }}</span>
              <span class="mfa-step-text">{{ step }}</span>
            </li>
          </ol>

          <p class="mfa-expire" :class="{ warn: mfaLeft <= 60 }">
            <el-icon><Clock /></el-icon>
            <span>验证链接 {{ mfaLeft }} 秒后过期</span>
          </p>

          <div class="mfa-actions">
            <el-button type="primary" size="large"
                       :loading="polling" :disabled="polling || resending" @click="submitPoll">
              我已验证
            </el-button>
            <el-button size="large"
                       :disabled="resendWait > 0 || polling || resending"
                       :loading="resending" @click="submitResend">
              {{ resendWait > 0 ? `重新发送（${resendWait} 秒后可用）` : '重新发送' }}
            </el-button>
          </div>

          <el-button link type="info" class="exit-btn" @click="backToLogin">
            退出，重新登录
          </el-button>
        </div>

        <template v-else>
          <div class="auth-header">
            <h2>{{ tab === 'register' ? '注册工作台账号' : '欢迎回来' }}</h2>
            <p class="auth-desc">{{ tab === 'register' ? '提交手机号与密码后请联系管理员分配账套' : '请登录您的财务账号继续处理账务' }}</p>
          </div>

          <el-tabs v-model="tab" stretch :class="{ 'tabs-single': !gate.showTabs }">
            <!-- ------------------------------------------------ 登录 -->
            <el-tab-pane label="登录" name="login">
              <el-form class="auth-form" @submit.prevent="submitLogin">
                <el-form-item>
                  <label class="field-label">账号</label>
                  <el-input v-model="username" placeholder="请输入账号" size="large" @keyup.enter="submitLogin" />
                </el-form-item>
                <el-form-item>
                  <label class="field-label">密码</label>
                  <el-input v-model="password" type="password" placeholder="请输入密码" size="large"
                            show-password @keyup.enter="submitLogin" />
                </el-form-item>
                <el-button type="primary" size="large" class="submit-btn"
                           :loading="busy" :disabled="busy" @click="submitLogin">
                  登录系统
                </el-button>
              </el-form>
              <p v-if="isDev" class="hint muted">演示账号 admin / 123456</p>
            </el-tab-pane>

            <!-- ------------------------------------------------ 注册 -->
            <!-- v-if 而不是只藏页签：管理员关掉自助注册后，页签栏里那个「注册」必须整个消失 -->
            <el-tab-pane v-if="gate.showRegister" label="注册" name="register">
              <el-form class="auth-form" @submit.prevent="submitRegister">
                <el-form-item>
                  <label class="field-label">手机号</label>
                  <el-input v-model="reg.username" placeholder="手机号（11 位）"
                            size="large" @keyup.enter="submitRegister" />
                </el-form-item>
                <el-form-item>
                  <label class="field-label">设置密码</label>
                  <el-input v-model="reg.password" type="password" placeholder="密码"
                            size="large" show-password @keyup.enter="submitRegister" />
                </el-form-item>
                <el-form-item>
                  <label class="field-label">确认密码</label>
                  <el-input v-model="reg.confirm" type="password" placeholder="再输一次密码"
                            size="large" show-password @keyup.enter="submitRegister" />
                </el-form-item>
                <el-button type="primary" size="large" class="submit-btn"
                           :loading="busy" :disabled="busy" @click="submitRegister">
                  提交注册
                </el-button>
              </el-form>
            </el-tab-pane>
          </el-tabs>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Clock, Message } from '@element-plus/icons-vue'
import * as authApi from '@/api/auth'
import { useSessionStore } from '@/stores/session'
import { registrationView } from '@/utils/registration'
import { afterLoginPath } from '@/utils/reviewRedirect'

const store = useSessionStore()
const router = useRouter()
let alive = true

/**
 * 「等邮件」这一屏要人做的那两件事，**按顺序**。
 *
 * 写成数组而不是写死在模板里：两条文案要占同样宽的一列（步骤圆点右对齐、
 * 文字左对齐），写死成两段 <li> 的话改一条就会把另一条挤歪。
 */
const MFA_STEPS = [
  '打开邮件，点击里面的验证链接',
  '回到本页，点击「我已验证」',
]

const tab = ref('login')
const busy = ref(false)

// 自助注册是否开放。**初值是 false**：接口还没回来之前（或者请求失败），
// 登录页只显示登录。反过来先显示再撤，页面会闪一下，而且网络抖动时可能闪完
// 就留在那儿 —— 一个没人确认过状态的安全相关入口，不该先亮出来。
const registrationEnabled = ref(false)
const gate = computed(() => registrationView(registrationEnabled.value, tab.value))

// 管理员把开关关掉时，正停在「注册」页的人要立刻被拉回登录页，
// 否则他会看到一张没有页签栏的空白注册表单。
watch(() => gate.value.tab, (t) => {
  if (!alive) return
  if (t !== tab.value) tab.value = t
})

// 开发构建才有的便利（预填演示账号 + 显示提示）。
// 生产构建里 isDev 恒为 false，于是：用户名不预填、口令不预填、提示不渲染。
//
// **口令原来无条件预填 `123456`。** 生产站点的登录框打开就是
// 「admin / ••••••」，点一下登录按钮就等于把这套弱口令递出去。
// 就算部署时把口令改掉了，这个预填仍然在替攻击者省掉输入成本，
// 而且任何一次「重置成默认值」都会直接变成一次公网沦陷。
const isDev = import.meta.env.DEV

const username = ref(isDev ? 'admin' : '')
const password = ref('')

// 自助注册的「用户名」就是手机号：11 位大陆号码（1 开头，第二位 3-9）。
//
// 这条**只是前端的约定，不是服务端强制的**：后端 `RegisterIn.username`
// 仍然是 `^[A-Za-z0-9_]{3,32}$`，手机号本来就落在里面，所以以前后不用改
// 接口就能收号码。别把这里的正则当成安全边界 —— 真要只收手机号，得在
// schemas.py 里收紧 pattern，那会连带改掉若干以用户名当标识的测试。
const PHONE_RE = /^1[3-9]\d{9}$/

// 自助注册的口令下限 —— **与后端同一套口径**（backend/app/api/system.py 的
// PASSWORD_MIN_LENGTH、backend/app/api/auth.py 的 _REGISTER_PASSWORD_MIN，
// 三处都是 6）。
//
// **占位符里不写这个数**（原来那句「密码（至少 8 位）」已去掉）：那句是
// **静态文案**，它与真正的下限分处两地，改一次就要改两处，而注册页恰恰是
// 漏改最多的那个。界面上只保留**校验结果**—— 真输了太短的密码，当场会说
// 一句人话，而不是让人对着一个可能过期的括号猜规则。
const PASSWORD_MIN = 6

const reg = reactive({ username: '', password: '', confirm: '' })

const err = (e, fallback) => e?.response?.data?.detail || fallback

// ---- 二次验证：等邮件那一屏 ------------------------------------------------
//
// **「等邮件」不是「登录失败」。** 所以从进这一屏到验证通过，界面上
// **不出现任何一条错误提示** —— 一条红字会让人以为口令错了，转头去
// 重输一遍（那只会再造一个挑战、把上一封邮件作废）。
//
// 倒计时靠一个每秒跳一次的时钟驱动。直接读 Date.now() 的话 Vue 察觉不到
// 时间变了，界面上的数字会一直停在同一个数。
const polling = ref(false)
const resending = ref(false)
const now = ref(Date.now())
let ticker = null

const mfaLeft = computed(() => store.mfaExpiresIn(now.value))
const resendWait = computed(() => store.mfaResendWait(now.value))

onMounted(() => {
  ticker = setInterval(() => {
    if (!alive) return
    now.value = Date.now()
  }, 1000)
})
onUnmounted(() => {
  alive = false
  if (ticker) clearInterval(ticker)
})

async function submitLogin() {
  if (!alive || busy.value) return
  if (!username.value || !password.value) return ElMessage.warning('请填写账号和密码')
  busy.value = true
  try {
    const r = await store.login(username.value, password.value)
    if (!alive || r?.stale) return
    if (r && r.mfa_required) {
      // 二次验证：**没有令牌**（服务端压根没发），切到「等邮件」那一屏。
      // 口令从内存里清掉 —— 它已经在服务端校验过了，留着没用。
      password.value = ''
      return
    }
    // 审核深链接：登录成功后回到那张提案；没有回跳目标照旧去账套列表。
    router.push(afterLoginPath())
  } catch (e) {
    if (alive) ElMessage.error(err(e, '登录失败'))
  } finally {
    if (alive) busy.value = false
  }
}

/** 点「我已验证」：问一次服务端。**没验证成功不算错误** —— 那只是「还没点链接」。 */
async function submitPoll() {
  if (!alive || polling.value || resending.value) return
  polling.value = true
  try {
    const r = await store.pollMfa()
    if (!alive || r?.stale) return
    if (r.status === 'VERIFIED') {
      ElMessage.success('二次验证已完成')
      // 二次验证通过同样要回到审核深链接（如果是从那儿来的）。
      router.push(afterLoginPath())
    } else {
      ElMessage.info('还没验证成功，请先点开邮件里的链接')
    }
  } catch (e) {
    if (alive) ElMessage.error(err(e, '读取验证状态失败'))
  } finally {
    if (alive) polling.value = false
  }
}

async function submitResend() {
  if (!alive || resending.value || polling.value) return
  resending.value = true
  try {
    const r = await store.resendMfa()
    if (!alive || r?.reason === 'stale') return
    if (r.ok) ElMessage.success('验证邮件已重新发送')
    else if (r.reason === 'too_soon') ElMessage.warning(`请 ${r.wait} 秒后再试`)
  } catch (e) {
    if (alive) ElMessage.error(err(e, '重新发送失败'))
  } finally {
    if (alive) resending.value = false
  }
}

/** 退出等待，回到登录表单。**不清令牌** —— 此刻本来就没有令牌。 */
function backToLogin() {
  if (!alive) return
  store.cancelMfa()
  password.value = ''
}

async function submitRegister() {
  if (!alive || busy.value) return
  // 前端先拦一道：当场提示比等一次往返舒服
  const phone = reg.username.trim()
  if (!PHONE_RE.test(phone))
    return ElMessage.warning('请输入 11 位手机号')
  if (reg.password.length < PASSWORD_MIN)
    return ElMessage.warning(`密码至少 ${PASSWORD_MIN} 位`)
  if (reg.password !== reg.confirm)
    return ElMessage.warning('两次输入的密码不一致')

  busy.value = true
  try {
    // 刻意不发 real_name：空姓名由后端兜成「会计」（见 app/api/auth.py
    // 的 register）。默认值放在服务端，脚本和将来的调用方拿到同一个口径。
    await authApi.register({
      username: phone,
      password: reg.password
    })
    if (!alive) return
    ElMessage.success(
      '注册请求已提交，请登录；登录后联系管理员分配账套。' +
      '若您此前已用该号码注册过，请直接用原密码登录。')
    // ⚠️ 后端对「重名」与「成功」返回**完全相同**的响应（审查报告安全域 P2-2：
    // 「重名返回 400、成功返回 201」是一条用户名枚举信道，而登录路径本来
    // 是靠「用户名不存在也走完一次 PBKDF2」堵住枚举的）。
    // 所以前端**不能**说「注册成功」—— 那对重名的人是不成立的；
    // 但也**不能**说「该号码已被注册」—— 那就把枚举信道又开回来了。
    // 这句话对两种情况都成立：它只说「请求已提交」，并提示老用户直接登录。
    // 切回登录页并把用户名带过去，省得再输一遍
    username.value = phone
    password.value = ''
    Object.assign(reg, { username: '', password: '', confirm: '' })
    tab.value = 'login'
  } catch (e) {
    if (alive) ElMessage.error(err(e, '注册失败'))
  } finally {
    if (alive) busy.value = false
  }
}
onMounted(async () => {
  try {
    const cfg = await authApi.publicConfig()
    if (!alive) return
    registrationEnabled.value = !!cfg?.registration_enabled
  } catch {
    // 保持 false。登录不受影响 —— 注册入口少一个，总比在没确认过状态时
    // 把一个匿名入口亮出来要好。
    if (alive) registrationEnabled.value = false
  }
})
</script>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px 16px;
  background: linear-gradient(135deg, #eef2ff, #f8fafc 60%, #ecfdf5);
}

.login-shell {
  display: flex;
  width: 860px;
  max-width: calc(100vw - 32px);
  min-height: 500px;
  background: #fff;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: 18px;
  overflow: hidden;
  box-shadow: 0 20px 52px -14px rgba(15, 23, 42, .12),
    0 4px 14px -4px rgba(15, 23, 42, .05);
}

/* ── 左侧浅色品牌区（原版配色） ────────────────────────────────────────── */
.login-brand {
  position: relative;
  flex: 0 0 360px;
  display: flex;
  flex-direction: column;
  padding: 36px 32px 28px;
  color: var(--cwq-chrome-strong, #1f2733);
  background: linear-gradient(160deg, #eff4ff 0%, #f8fafc 60%, #ecfdf5 100%);
  border-right: 1px solid var(--cwq-border, #e4e7ed);
  overflow: hidden;
}

.brand-grid-bg {
  position: absolute;
  inset: 0;
  background-image:
    linear-gradient(rgba(37, 99, 235, 0.04) 1px, transparent 1px),
    linear-gradient(90deg, rgba(37, 99, 235, 0.04) 1px, transparent 1px);
  background-size: 32px 32px;
  mask-image: linear-gradient(180deg, rgba(0, 0, 0, 0.7), transparent 92%);
  pointer-events: none;
}

.brand-top {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.brand-mark {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  border-radius: 10px;
  background: #fff;
  border: 1px solid #dbe6fe;
  color: #2563eb;
  box-shadow: 0 2px 6px rgba(37, 99, 235, .08);
}
.brand-mark svg { width: 22px; height: 22px; }

.brand-pill {
  padding: 4px 10px;
  border-radius: 999px;
  background: #fff;
  border: 1px solid #dbe6fe;
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.03em;
  color: #2563eb;
}

.brand-hero {
  position: relative;
  margin-top: 34px;
}

.brand-hero h1 {
  margin: 0;
  font-size: 26px;
  font-weight: 700;
  letter-spacing: -0.02em;
  color: var(--cwq-chrome-strong, #1f2733);
}

.brand-sub {
  margin: 8px 0 0;
  font-size: 13px;
  letter-spacing: 0.06em;
  color: var(--cwq-chrome-text, #5b6472);
}

.brand-points {
  position: relative;
  margin: auto 0 0;
  padding: 28px 0 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.brand-points li {
  display: flex;
  align-items: flex-start;
  gap: 11px;
}

.point-dot {
  flex: none;
  width: 7px;
  height: 7px;
  margin-top: 6px;
  border-radius: 50%;
  background: #2563eb;
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.14);
}

.brand-points strong {
  display: block;
  font-size: 13px;
  font-weight: 600;
  color: var(--cwq-chrome-strong, #1f2733);
}

.brand-points span {
  display: block;
  margin-top: 2px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--cwq-chrome-text, #5b6472);
}

.brand-foot {
  position: relative;
  margin-top: 28px;
  padding-top: 16px;
  border-top: 1px solid var(--cwq-border, #e4e7ed);
  font-size: 11px;
  letter-spacing: 0.06em;
  color: var(--cwq-muted, #909399);
}

/* ── 右侧表单区 ──────────────────────────────────────────────────────────── */
.login-box {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  justify-content: center;
  padding: 40px 44px;
  background: #fff;
}

.login-mobile-brand {
  display: none;
  align-items: center;
  gap: 10px;
  margin-bottom: 22px;
}

.mobile-mark {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: 9px;
  background: #eff4fd;
  color: #2563eb;
  font-weight: 700;
  font-size: 15px;
}

.mobile-title { font-size: 17px; font-weight: 700; color: var(--cwq-chrome-strong, #1f2733); }
.mobile-sub { font-size: 12px; color: var(--cwq-muted, #909399); }

.auth-header { margin-bottom: 22px; }
.auth-header h2 {
  margin: 0;
  font-size: 21px;
  font-weight: 700;
  letter-spacing: -0.015em;
  color: var(--cwq-chrome-strong, #1f2733);
}
.auth-desc {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--cwq-muted, #909399);
}

.auth-form :deep(.el-form-item) { margin-bottom: 16px; }
.auth-form :deep(.el-form-item__content) { display: block; }
.field-label {
  display: block;
  margin-bottom: 6px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--cwq-chrome-text, #5b6472);
}

.submit-btn {
  width: 100%;
  height: 42px;
  margin-top: 6px;
  font-size: 14.5px;
  font-weight: 600;
  border-radius: 9px;
}

.hint {
  text-align: center;
  font-size: 12px;
  margin: 14px 0 0;
  line-height: 1.6;
}

/* ---- 二次验证：等邮件那一屏 ------------------------------------------------ */
.mfa-box {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 14px;
  text-align: left;
}
.mfa-box :deep(.el-button + .el-button) { margin-left: 0; }

.mfa-title { display: flex; align-items: center; gap: 12px; }
.mfa-title h2 { font-size: 18px; font-weight: 650; margin: 0; color: var(--cwq-chrome-strong, #1f2733); }
.mfa-sub { margin: 2px 0 0; font-size: 12.5px; color: var(--cwq-muted, #909399); }
.mfa-badge {
  flex: none;
  width: 38px; height: 38px;
  display: inline-flex; align-items: center; justify-content: center;
  border-radius: 10px;
  background: #eff6ff;
  color: var(--el-color-primary);
  font-size: 18px;
}

.mfa-mail {
  display: flex; flex-direction: column; gap: 3px;
  padding: 12px 14px;
  background: #f8fafc;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: 9px;
}
.mfa-mail-label { font-size: 12px; color: var(--cwq-muted, #909399); }
.mfa-mail-addr { font-size: 14px; font-weight: 600; color: var(--cwq-text, #303133); }

.mfa-steps { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 9px; }
.mfa-steps li { display: flex; align-items: flex-start; gap: 9px; font-size: 13px; line-height: 1.65; color: #606266; }
.mfa-step-n {
  flex: none;
  width: 18px; height: 18px; margin-top: 2px;
  border-radius: 50%;
  background: #eff6ff;
  color: var(--el-color-primary);
  font-size: 11px; font-weight: 700; line-height: 18px; text-align: center;
}
.mfa-step-text { flex: 1; }

.mfa-expire {
  display: flex; align-items: center; gap: 6px;
  margin: 0; font-size: 12px; color: var(--cwq-muted, #909399);
}
.mfa-expire.warn { color: var(--cwq-warn, #d97706); font-weight: 500; }

.mfa-actions { display: flex; flex-direction: column; gap: 10px; margin-top: 2px; }
.mfa-actions :deep(.el-button) { width: 100%; margin-left: 0; height: 40px; border-radius: 9px; }

.exit-btn { align-self: flex-start; margin-top: 2px; }

:deep(.el-tabs__header) { margin-bottom: 18px; }
/* 关掉自助注册后只剩「登录」一个页签，去掉它，登录表单直接顶上来 */
.tabs-single :deep(.el-tabs__header) { display: none; }

@media (max-width: 860px) {
  .login-shell { width: 420px; min-height: auto; flex-direction: column; }
  .login-brand { display: none; }
  .login-mobile-brand { display: flex; }
  .login-box { padding: 30px 26px; }
}
</style>
