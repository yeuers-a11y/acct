<template>
  <div class="page profile-page">
    <div class="settings-card">
      <section class="settings-row">
        <div class="row-intro">
          <h3>基本资料</h3>
        </div>
        <div class="row-content">
          <el-form :model="profile" label-position="top" class="pf-form" @submit.prevent>
            <div class="field-grid basic-grid">
              <el-form-item label="账号">
                <!-- 账号是登录标识，也是审计认人的依据，只读。 -->
                <el-input :model-value="store.user?.username" disabled />
              </el-form-item>

              <el-form-item label="姓名">
                <el-input
                  v-model="profile.real_name"
                  maxlength="64"
                  placeholder="例如：黄纪幸"
                  :disabled="savingName"
                  @keyup.enter="onNameEnter"
                />
              </el-form-item>
            </div>

            <div class="form-actions">
              <el-button type="primary" :loading="savingName" :disabled="savingName"
                         @click="saveName">保存姓名</el-button>
            </div>
          </el-form>
        </div>
      </section>

      <section class="settings-row">
        <div class="row-intro">
          <h3>修改密码</h3>
        </div>
        <div class="row-content">
          <el-form :model="pwd" label-position="top" class="pf-form" @submit.prevent>
            <div class="field-grid password-grid">
              <el-form-item label="当前密码">
                <el-input
                  v-model="pwd.current_password"
                  type="password"
                  show-password
                  autocomplete="current-password"
                  placeholder="现在正在用的密码"
                  :disabled="savingPwd"
                />
              </el-form-item>

              <el-form-item label="新密码">
                <el-input
                  v-model="pwd.new_password"
                  type="password"
                  show-password
                  autocomplete="new-password"
                  placeholder="至少 6 位"
                  :disabled="savingPwd"
                />
              </el-form-item>

              <el-form-item label="确认新密码">
                <el-input
                  v-model="pwd.confirm"
                  type="password"
                  show-password
                  autocomplete="new-password"
                  placeholder="再输一遍"
                  :disabled="savingPwd"
                  @keyup.enter="savePassword"
                />
              </el-form-item>
            </div>

            <div class="form-actions">
              <el-button type="primary" :loading="savingPwd" :disabled="savingPwd"
                         @click="savePassword">
                修改密码
              </el-button>
            </div>
          </el-form>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup>
import { onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as authApi from '@/api/auth'
import { useSessionStore } from '@/stores/session'

const store = useSessionStore()
const router = useRouter()

const profile = reactive({ real_name: '' })
const pwd = reactive({ current_password: '', new_password: '', confirm: '' })
const savingName = ref(false)
const savingPwd = ref(false)

let alive = true
onBeforeUnmount(() => {
  alive = false
})

watch(() => store.user?.real_name,
  (v) => { if (v != null) profile.real_name = v },
  { immediate: true })

function onNameEnter(e) {
  if (e?.isComposing || e?.keyCode === 229) return
  void saveName()
}

async function saveName() {
  if (!alive || savingName.value) return
  const userId = store.user?.id
  if (!userId) return
  const name = (profile.real_name || '').trim()
  savingName.value = true
  try {
    const data = await authApi.updateProfile({ real_name: name })
    if (store.user?.id !== userId) return
    store.applyProfile(data)
    if (!alive) return
    profile.real_name = data?.real_name ?? name
    ElMessage.success('姓名已保存')
  } catch (e) {
    if (alive && store.user?.id === userId) {
      ElMessage.error(e?.response?.data?.detail || '保存失败')
    }
  } finally {
    savingName.value = false
  }
}

async function savePassword() {
  if (!alive || savingPwd.value) return
  if (pwd.new_password !== pwd.confirm) {
    ElMessage.error('两次输入的新密码不一致')
    return
  }
  if (!pwd.current_password) {
    ElMessage.error('请输入当前密码')
    return
  }
  if (!pwd.new_password || pwd.new_password.length < 6) {
    ElMessage.error('新密码至少 6 位')
    return
  }
  const userId = store.user?.id
  if (!userId) return
  const currentPassword = pwd.current_password
  const newPassword = pwd.new_password
  savingPwd.value = true
  try {
    await authApi.changePassword({
      current_password: currentPassword,
      new_password: newPassword
    })
    if (store.user?.id !== userId) return
    pwd.current_password = ''
    pwd.new_password = ''
    pwd.confirm = ''
    if (alive) {
      await ElMessageBox.alert(
        '密码已修改。这个账号所有在用令牌都已作废（包括这一次的），请用新密码重新登录。',
        '请重新登录',
        { confirmButtonText: '去登录' }
      ).catch(() => {})
    }
    if (store.user?.id !== userId) return
    store.logout({ remote: false })
    router.push('/login')
  } catch (e) {
    // 失败时保留已填内容，避免手误输错一位当前密码或网络闪断后把三个密码框全重敲一遍。
    if (alive && store.user?.id === userId) {
      ElMessage.error(e?.response?.data?.detail || '修改失败')
    }
  } finally {
    savingPwd.value = false
  }
}
</script>

<style scoped>
.profile-page { max-width: 760px; margin: 0 auto; }
.settings-card {
  overflow: hidden;
  background: var(--cwq-surface, #fff);
  border: 1px solid var(--cwq-border);
  border-radius: 12px;
  box-shadow: var(--cwq-shadow-sm);
}
.settings-row {
  display: grid;
  grid-template-columns: 112px minmax(0, 1fr);
  gap: 24px;
  padding: 24px 26px;
  align-items: start;
}
.settings-row + .settings-row { border-top: 1px solid #eef1f5; }
.row-intro h3 { margin: 9px 0 0; color: #2f3b4d; font-size: 15px; font-weight: 650; }
.field-grid { display: grid; gap: 0 16px; }
.basic-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.password-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.pf-form :deep(.el-form-item) { margin-bottom: 16px; }
.form-actions { display: flex; justify-content: flex-start; }
@media (max-width: 760px) {
  .settings-row { grid-template-columns: 1fr; gap: 10px; padding: 20px 18px; }
  .row-intro h3 { margin-top: 0; }
  .basic-grid, .password-grid { grid-template-columns: 1fr; }
}
</style>
