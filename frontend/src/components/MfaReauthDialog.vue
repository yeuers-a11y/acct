<template>
  <!-- 高危动作撞到「近期二次验证」闸门时弹出的引导。

       **为什么需要它**：闸门扩到 13 条受管控写路由之后，管理员在令牌
       超过宽限期时碰这些动作，只会收到一条 403 —— 界面上没有「去重新
       验证」的入口，撞死路，而且没有任何提示告诉他该做什么（审计 §3.2）。

       **自动重试**：验证通过之后，触发它的那次请求会被**自动重发一遍**
       （拦截器负责），管理员不用重新点一次那个按钮。 -->
  <el-dialog
    v-model="visible"
    title="该操作需要邮箱二次验证"
    width="440px"
    append-to-body
    :close-on-click-modal="false"
    :close-on-press-escape="false"
    :show-close="false"
  >
    <div class="mra">
      <p class="mra-lead">
        出于安全考虑，这个操作需要管理员<strong>在近期完成邮箱二次验证</strong>。
        验证通过后，刚才那个操作会<strong>自动重试</strong>，不用重新点一遍。
      </p>

      <!-- 还没发信：只说明为什么要发这一封。 -->
      <template v-if="phase === 'idle'">
        <p class="mra-hint">点下面的按钮，验证邮件会发到通知邮箱里。</p>
      </template>

      <!-- 已发信：把「去哪儿、点什么、多久过期」一次说清。 -->
      <template v-else>
        <div class="mra-mail">
          <span class="mra-mail-label">验证链接已发送到</span>
          <span class="mra-mail-addr">{{ store.mfaReauth?.emailHint || '通知邮箱' }}</span>
        </div>

        <ol class="mra-steps">
          <li v-for="(step, i) in STEPS" :key="step">
            <span class="mra-step-n">{{ i + 1 }}</span>
            <span class="mra-step-text">{{ step }}</span>
          </li>
        </ol>

        <p v-if="left > 0" class="mra-expire" :class="{ warn: left <= 60 }">
          <el-icon><Clock /></el-icon>
          <span>验证链接 {{ left }} 秒后过期</span>
        </p>
      </template>

      <p v-if="errorText" class="mra-error">{{ errorText }}</p>

      <div class="mra-actions">
        <el-button v-if="phase === 'idle'" type="primary" :loading="busy" :disabled="busy" @click="send">
          发送验证邮件
        </el-button>
        <el-button v-else type="primary" :loading="manualPolling"
                   :disabled="polling || resending" @click="pollNow">
          我已验证
        </el-button>

        <el-button
          v-if="phase !== 'idle'"
          :disabled="resendWait > 0 || polling || resending"
          :loading="resending"
          @click="resend"
        >
          {{ resendWait > 0 ? `重新发送（${resendWait} 秒后可用）` : '重新发送' }}
        </el-button>

        <el-button :disabled="busy" @click="cancel">取消该操作</el-button>
      </div>
    </div>
  </el-dialog>
</template>

<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Clock } from '@element-plus/icons-vue'
import { useSessionStore } from '@/stores/session'
import { errorText as pickErrorText } from '@/utils/errorText'

const store = useSessionStore()

/** 编号是**顺序**不是并列**：先收信、再回本页，两件事有先后。 */
const STEPS = [
  '打开通知邮箱里的验证邮件',
  '点击邮件中的验证链接',
  '回到本页，验证会自动通过'
]

const visible = ref(false)
const busy = ref(false)
const polling = ref(false)
const manualPolling = ref(false)
const resending = ref(false)
/** 本地记的错误（发信失败之类）—— 与 store 里那份分开：这份是**这一屏**的。 */
const localError = ref('')
/** 每秒跳一次的时钟，让倒计时真的会走（getter 里读 Date.now() 是不会触发的）。 */
const now = ref(Date.now())

const phase = computed(() => store.mfaReauth?.phase || 'idle')
const left = computed(() => store.mfaReauthExpiresIn(now.value))
const resendWait = computed(() => store.mfaReauthResendWait(now.value))
const errorText = computed(() => localError.value || store.mfaReauth?.error || '')
let alive = true

// store 里出现「待重新验证」⇒ 把对话框打开。
// 关掉对话框的唯一途径是「取消该操作」（见 cancel）—— 所以这里
// **不监听** visible 变 false 去取消流程：那会把「误点遮罩」也当成取消。
watch(() => store.mfaReauth, (v) => {
  if (!alive) return
  if (v) {
    visible.value = true
    localError.value = ''
  } else if (visible.value) {
    // **流程已经结束，对话框必须跟着关。**
    //
    // el-dialog 自带的那层遮罩（el-overlay：position:fixed，铺满整个窗口）
    // 是**跟着对话框一起被卸掉的** —— 对话框不关，遮罩就留在屏幕上，
    // 把对话框以外的每一次点击都吃掉：**整个窗口看着像卡死了**，
    // 而对话框里的按钮其实还能点。
    //
    // 什么时候会走到这里：10 分钟的超时兜底结算了（store 把状态清空，
    // 对话框自己不会关）、管理员登出或被 401 清了。
    // 「取消」和「验证通过」这两条路对话框已经自己关了（visible 已是 false），
    // 所以这里不会再多弹一次提示。
    visible.value = false
    ElMessage.warning('二次验证已结束，该操作未执行')
  }
}, { deep: true })

// 仅在二次验证弹窗激活时运行倒计时与自动轮询，避免平时挂在壳层里永久每秒空跑。
watch(() => Boolean(store.mfaReauth), (active) => {
  if (!alive) return
  if (active) {
    now.value = Date.now()
    startTimer()
  } else {
    stopTimer()
  }
}, { immediate: true })

let timer = null
let pollTick = 0
function startTimer() {
  if (timer) return
  pollTick = 0
  timer = setInterval(() => {
    if (!alive) return
    now.value = Date.now()
    // 自动轮询：**验证通过之后要自动重试原动作**，管理员不该盯着屏幕
    // 手动点「我已验证」。每 4 秒轮询一次：服务端最短间隔是 2 秒，
    // 10 分钟的链接最多 150 次，既不撞限频也不反复抢占重发按钮。
    if (phase.value === 'sent') {
      pollTick += 1
      if (pollTick >= 4) {
        pollTick = 0
        void poll(false)
      }
    } else {
      pollTick = 0
    }
  }, 1000)
  timer?.unref?.()
}
function stopTimer() {
  if (timer) { clearInterval(timer); timer = null }
  pollTick = 0
}
onUnmounted(() => {
  alive = false
  stopTimer()
})

/**
 * 发一封验证邮件。
 *
 * 失败（通道没配、开关没开……）时**把原因留在这一屏里** ——
 * 只弹一个一闪而过的 toast 的话，管理员根本来不及读。
 */
async function send() {
  if (!alive || busy.value) return
  busy.value = true
  localError.value = ''
  try {
    await store.startMfaReauth()
  } catch (e) {
    if (alive) localError.value = pickErrorText(e, '发送验证邮件失败')
  } finally {
    if (alive) busy.value = false
  }
}

/**
 * 轮询一次挑战。
 *
 * @param {boolean} manual 是不是管理员手动点的「我已验证」
 *   （手动的那次要把 loading 态显示出来；自动轮询不闪按钮）
 */
async function poll(manual) {
  if (!alive || polling.value || resending.value) return
  polling.value = true
  if (manual) busy.value = false
  try {
    const r = await store.pollMfaReauth()
    if (!alive) return
    if (r.status === 'VERIFIED') {
      // 裁决交给 store：它会让拦截器去**自动重试**那个被拦下的动作。
      // 但**这一把可能不是它裁的**：管理员刚点了「取消该操作」、或者超时
      // 兜底已经结算过 —— 那时原动作**不会**被执行，界面也就不能再报
      // 「已通过、正在继续」，那是对一次高危写操作说假话。
      const adjudicated = store.finishMfaReauth()
      visible.value = false
      if (adjudicated) ElMessage.success('二次验证已通过，正在继续刚才的操作')
    } else if (r.status === 'FAILED') {
      localError.value = r.error || '验证失败，请重新发送验证邮件'
    }
  } catch (e) {
    if (alive) localError.value = pickErrorText(e, '验证失败')
  } finally {
    if (alive) polling.value = false
  }
}

async function pollNow() {
  if (!alive || polling.value || resending.value) return
  manualPolling.value = true
  try {
    await poll(true)
  } finally {
    if (alive) manualPolling.value = false
  }
}

/** 重新发送（链接丢了 / 没收到）。 */
async function resend() {
  if (!alive || resending.value || polling.value) return
  resending.value = true
  localError.value = ''
  try {
    const r = await store.resendMfaReauth()
    if (!alive) return
    if (!r.ok && r.reason === 'too_soon') {
      localError.value = `发送太频繁，请 ${r.wait} 秒后再试`
    } else if (!r.ok && r.reason !== 'cancelled') {
      // ``cancelled`` 是「这期间流程已经结束了」：那句「重新发送失败」
      // 是假的 —— 没发失败，是整件事已经收摊了，而且屏幕上也已经关了。
      localError.value = '重新发送失败，请再试一次'
    }
  } catch (e) {
    if (alive) localError.value = pickErrorText(e, '重新发送失败')
  } finally {
    if (alive) resending.value = false
  }
}

/**
 * 取消：**原动作没有被执行**。
 *
 * 这句话要明确告诉管理员 —— 他刚才点的那个按钮（建号 / 改收件人 /
 * 签发令牌……）**没有**生效。闷声关掉对话框会让人以为已经做完了。
 */
function cancel() {
  if (!alive) return
  visible.value = false
  // **只有这一把真由这里裁的，才说「未执行」**：超时兜底或验证通过先结算过时
  // 它返回 false，那时原动作可能正在继续 —— 再说一句「未执行」就是假话，
  // 而且和刚弹的「已通过、正在继续」直接打架。
  if (store.cancelMfaReauth()) {
    ElMessage.warning('已取消该操作：它需要邮箱二次验证，未执行')
  }
}
</script>

<style scoped>
.mra { display: flex; flex-direction: column; gap: 12px; }
.mra-lead { margin: 0; font-size: 13px; line-height: 1.8; color: #606266; }
.mra-hint { margin: 0; font-size: 13px; color: var(--cwq-muted); }

.mra-mail { display: flex; align-items: baseline; gap: 8px; }
.mra-mail-label { font-size: 12px; color: var(--cwq-muted); }
.mra-mail-addr { font-size: 14px; font-weight: 600; color: var(--cwq-text); }

.mra-steps { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 8px; }
.mra-steps li { display: flex; align-items: flex-start; gap: 8px; font-size: 13px; line-height: 1.7; color: #606266; }
.mra-step-n {
  flex: 0 0 auto;
  width: 18px; height: 18px;
  border-radius: 50%;
  background: var(--cwq-primary, #409eff);
  color: #fff;
  font-size: 12px;
  line-height: 18px;
  text-align: center;
}
.mra-step-text { flex: 1; }

.mra-expire { display: flex; align-items: center; gap: 6px; margin: 0; font-size: 12px; color: var(--cwq-muted); }
.mra-expire.warn { color: var(--cwq-warn); }

.mra-error {
  margin: 0;
  padding: 8px 10px;
  border-radius: 4px;
  background: var(--el-color-danger-light-9, #fef0f0);
  color: var(--el-color-danger, #f56c6c);
  font-size: 13px;
  line-height: 1.7;
  /* 失败原因**常驻**：默认 3 秒的 toast 根本来不及读。 */
}

.mra-actions { display: flex; flex-direction: column; gap: 10px; }
.mra-actions :deep(.el-button) { width: 100%; margin-left: 0; }
</style>
