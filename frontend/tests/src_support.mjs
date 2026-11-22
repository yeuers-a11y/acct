/**
 * 单测里加载 `src/` 下的浏览器模块（vite ssrLoadModule），以及一个假 localStorage。
 *
 * 单独成文件：`.vue` 模板测不了，纯逻辑（`utils/`、`router/nav.js` 一类）脱离
 * 组件跑才测得动；而裸 `import '../src/x.js'` 在 Node 里解析不了 `@/` 别名。
 */
import { createServer } from 'vite'
import { after } from 'node:test'
import { fileURLToPath } from 'node:url'

export async function source(path) {
  const server = await createServer({ root: fileURLToPath(new URL('../', import.meta.url)), logLevel: 'silent', server: { middlewareMode: true, hmr: false } })
  after(() => server.close())
  return server.ssrLoadModule(path)
}

/** 模块级的 `window.localStorage` 替身（Node 里没有）。 */
export function storage() {
  const values = new Map()
  globalThis.localStorage = { getItem: k => values.get(k) ?? null, setItem: (k, v) => values.set(k, String(v)), removeItem: k => values.delete(k) }
}
