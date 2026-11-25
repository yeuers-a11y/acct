import { createApp } from 'vue'
import { createPinia } from 'pinia'
// Element Plus 改成按需引入之后（见 vite.config.js 的 ElementPlusResolver），
// 全局 CSS 不再整包 import。ElMessage / ElMessageBox 这些是**命令式**调用，
// 不出现在任何模板里，解析器扫不到，样式得在这里单独带进来 ——
// 漏了的话报错/确认框会以「完全没有样式」的裸 HTML 弹出来。
import 'element-plus/es/components/message/style/css'
import 'element-plus/es/components/message-box/style/css'

import App from './App.vue'
import router from './router'
// 令牌层**先于** main.css 载入：main.css 里用到的 --cwq-* 都由 tokens.css
// 定义（语义名 + 旧名兼容桥）。顺序反了的话，main.css 里那句 `:root`
// 会把兼容桥覆盖掉。
import './styles/tokens.css'
import './styles/main.css'
import { onUnauthorized, onMfaReauth, onArchiveExpired, onArchiveActivity } from './api/client'
import {
  onBookChanged, EXTERNAL_CHANGE_EVENT, SUBJECT_CHANGED_EVENT,
} from './utils/bookChangeBroadcast'
import { FOREGROUND_REFRESH_EVENT } from './composables/useForegroundRefresh'
import queryCache from './data/queryCache'
import ledgerCache from './data/ledgerCache'
import { useSessionStore } from './stores/session'
import { installWarnLog } from '@/utils/warnLog'

const pinia = createPinia()
const app = createApp(App)
// 不再 app.use(ElementPlus)：整包注册会把 1111KB 塞进阻塞式入口包，
// 而登录页其实只用得着 el-input / el-button。
// 语言（locale）改由 App.vue 的 <el-config-provider> 提供 ——
// 那是按需引入下配 locale 的正规位置，效果与原来的
// app.use(ElementPlus, { locale: zhCn }) 一致。
app.use(pinia)
const session = useSessionStore(pinia)
app.use(router)

// 401 的善后交给 store 在这里装配，而不是让 client.js 直接 import session
// —— 那是 client → session → api/auth → client 的环，ESM 下不报错，
// 只是静默拿到 undefined。见 api/client.js 里 onUnauthorized 的注释。
onUnauthorized(() => session.logout())

// 高危动作撞到「近期二次验证」闸门时：引导管理员走一遍重新验证，
// 通过之后由拦截器**自动重试**那个被拦下的动作。
// 同样地，client.js 不能直接 import store（那是环），所以在这里注入。
onMfaReauth(() => session.requestMfaReauth())

// 会话到期时的善后：退回公开的那一批账套。client.js 不能直接 import store
// （那是环），所以在这里注入。
onArchiveExpired(() => { session.exitArchivedMode({ toBooks: true }).catch(() => {}) })

// 一趟指向某本账的请求：先看会话有没有过期，用得上就续上。
onArchiveActivity((bookId) => session.touchArchiveActivity(bookId))

// 别的标签页确认了一张 AI 提案（或改了这本账）：作废这本账的业务缓存，
// 让**只读页**原地重取（不重挂），**编辑页**不重挂、不丢未保存的输入。
// 跨浏览器那条路走服务端版本轮询（见 composables/useDataVersionWatch.js）。
onBookChanged((payload) => {
  const changedBookId = Number(payload?.bookId) || 0
  if (!changedBookId) return
  queryCache.invalidate({ scope: 'book', bookId: changedBookId })
  // **只有科目表变了**才动那份科目树副本。明细账那一页把科目树存在本地
  // （用户 2026-11-23 定的规矩：进页面不刷新）—— 记一张凭证不该把它作废，
  // 那等于每次记账都让这一页下次进页面重新拉一遍。
  const reason = String(payload?.reason || '')
  if (reason === 'subject-changed' || reason === 'mcp-proposal') {
    ledgerCache.invalidateBook(changedBookId)
    window.dispatchEvent(new CustomEvent(SUBJECT_CHANGED_EVENT, {
      detail: { bookId: changedBookId },
    }))
  }
  if (Number(session.bookId) !== changedBookId) return
  window.dispatchEvent(new CustomEvent(FOREGROUND_REFRESH_EVENT))
  window.dispatchEvent(new CustomEvent(EXTERNAL_CHANGE_EVENT, { detail: { bookId: changedBookId } }))
})

// **提示留痕**：装在挂载之前，这样第一屏弹出的提示也记得到。
// 包的是 ElMessage.warning/error/info —— 界面上弹出来的提示全走这三个口。
installWarnLog()

app.mount('#app')
