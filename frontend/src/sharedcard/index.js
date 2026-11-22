/**
 * 共享卡对账 —— 宿主页面。
 *
 * **它从前是插件前端**：跑在宿主页面里、靠 `host` 拿 Vue 的渲染函数与接口
 * 客户端。插件平台撤掉之后，那层 `host` 由宿主自己搭 —— **页面代码一行没改**，
 * 只是接口客户端从「插件命名空间」换成了「宿主自己的 `/api/sharedcard`」。
 *
 * `page.js` 是从前插件打包产物里搬过来的那份实现（自包含 ESM），
 * 它要的 `host` 只有五样东西：`h`、`ref`、`onMounted`、`onUnmounted`、`api`。
 */
import * as Vue from 'vue'

import { sharedcardClient } from './api'
import createSharedCard from './page'
import './style.css'

const host = Object.freeze({
  h: Vue.h,
  ref: Vue.ref,
  computed: Vue.computed,
  onMounted: Vue.onMounted,
  onUnmounted: Vue.onUnmounted,
  watch: Vue.watch,
  api: sharedcardClient(),
})

export default createSharedCard(host)
