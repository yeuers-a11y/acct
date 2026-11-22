import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'
import { fileURLToPath, URL } from 'node:url'

// 部署形态：**动静分离**。
//
//   VITE_BASE      —— 静态资源的公共前缀。默认 '/'（源站同源）。
//                     静态走 CDN 时设成 CDN 域名，例如
//                     `VITE_BASE=https://cdn.xins.live/ npm run build`。
//   VITE_FORMAT   —— 'iife' 时打成一个普通脚本（不是 ES module）。
//
// **为什么这个值必须在构建期定死（2026-11-22 的结论）。** 以前只有发布期
// 改写：产物保持中立（`/assets/...`），deploy 步骤改 `dist/index.html` 里的
// 地址。但 `base` 是**编译期常量** —— Vite 把它写进 JS 里的预加载助手
// （`function(e){return"/"+e}`），动态 import 的 chunk 因此仍按 `/assets/...`
// 解析到**页面所在的源**。实测一次页面加载 112 个 `/assets/` 请求，48 个走
// CDN、64 个回源站，静态分离只做了一半。
//
// 代价要认：产物从此**与部署环境绑定**（换域名要重新构建）。发布期改写仍然
// 保留，负责另一件事 —— 把 `runtime-config.js` 指回源站（Vite 会把这条也
// 改成 CDN 域名，而配置文件绝不能跟着页面走，见 emit_frontend_runtime.py）。
// 同源部署（不传 `VITE_BASE`）照旧能用，那条路完全靠发布期改写。
//
// **VITE_FORMAT=iife 是什么、什么时候用**：默认产物是 ES module，而
// **跨域加载 ES module 必须对方返回 `Access-Control-Allow-Origin`**（模块
// 脚本一律走 CORS 校验，没有「不校验」的选项）。绝大多数 CDN 都能加这个
// 响应头；但如果用的 CDN 不允许自定义响应头，就只能改成普通脚本 —— 普通
// 脚本默认不走 CORS 校验。
// 代价：iife 不能做代码分割（整包一个文件），首屏多下载一些用不到的代码。
// 本项目默认仍用 ES module（首屏只下需要的 chunk 更省流量）。

const FORMAT = (process.env.VITE_FORMAT || '').toLowerCase()
const iife = FORMAT === 'iife'

export default defineConfig({
  base: process.env.VITE_BASE || '/',
  plugins: [
    vue(),
    // Element Plus 按需引入：模板里用到的 el-* 才进包，样式跟着组件一起按需进。
    // 组件和指令（v-loading）都由解析器接管，所以 main.js 里不再整包注册。
    Components({
      resolvers: [ElementPlusResolver()],
      dts: false
    })
  ],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url))
    }
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true }
    }
  },
  // 阈值压回 500：整包注册时 1.1MB 正好卡在 1200 以下，告警形同虚设。
  // 现在按需引入后入口只有几百 KB，500 才是能真正报警的线。
  build: {
    outDir: 'dist',
    chunkSizeWarningLimit: 500,
    ...(iife ? {
      // 单入口 + 全部内联 = 一个普通脚本。跨域加载它不需要 CORS 响应头。
      rollupOptions: { output: { format: 'iife', inlineDynamicImports: true } }
    } : {})
  }
})
