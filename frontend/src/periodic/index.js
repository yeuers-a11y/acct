/**
 * 周期记账 —— 宿主页面。
 *
 * **它从前是插件前端**：跑在宿主页面里、靠 `host` 拿 Vue 的渲染函数与接口
 * 客户端。插件平台撤掉之后，那层 `host` 由宿主自己搭 —— **页面代码一行没改**，
 * 只是接口客户端从「插件命名空间」换成了「宿主自己的 `/api/periodic`」，
 * 账套清单从插件服务换成了宿主自己的 `GET /api/periodic/books`。
 *
 * `page.js` 是从前插件源码里搬过来的那份实现（自包含 ESM），它要的 `host`
 * 是：`h`、`ref`、`computed`、`watch`、`onMounted`、`onUnmounted`、`api`、
 * 外加 `bookId()`（顶栏正在看的那本账）。
 */
import * as Vue from 'vue'

import { useSessionStore } from '../stores/session'
import { periodicClient } from './api'
import createPeriodic from './page'
import './style.css'

const host = Object.freeze({
  h: Vue.h,
  ref: Vue.ref,
  computed: Vue.computed,
  onMounted: Vue.onMounted,
  onUnmounted: Vue.onUnmounted,
  watch: Vue.watch,
  api: periodicClient(),
  bookId: () => useSessionStore().bookId,
  year: () => useSessionStore().currentYear,
})

export default createPeriodic(host)
