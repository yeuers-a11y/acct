<template>
  <!-- 功能文档：给**使用者**（会计）看的说明书，不是给开发看的 README。
       正文是一份 Markdown（`src/docs/功能文档.md`），这里只负责排版、
       目录、图片放大与打印。 -->
  <div class="fd-page">
    <aside class="fd-toc no-print" aria-label="文档目录">
      <div class="fd-toc-head">
        <span class="fd-toc-title">目录</span>
        <span class="fd-toc-count">{{ headings.length }} 节</span>
      </div>
      <input
        v-model="keyword"
        class="fd-search"
        type="search"
        placeholder="搜索章节，如「结账」"
        aria-label="搜索章节"
      >
      <nav class="fd-toc-list">
        <a
          v-for="h in shownHeadings"
          :key="h.id"
          class="fd-toc-item"
          :class="{ 'is-sub': h.level === 3, 'is-active': activeId === h.id }"
          :href="'#' + h.id"
          @click.prevent="jumpTo(h.id)"
        >
          {{ h.text }}
        </a>
        <p v-if="!shownHeadings.length" class="fd-toc-empty">没有匹配的章节</p>
      </nav>
    </aside>

    <article class="fd-doc">
      <header class="fd-hero">
        <div class="fd-hero-kicker">使用手册</div>
        <h1 class="fd-hero-title">财务记账系统 · 功能文档</h1>
        <p class="fd-hero-sub">
          从建账、填凭证、结账，一直走到账簿、报表与打印。
          每个功能都写清「在哪里、点什么、会看到什么、要注意什么」，并配系统截图。
        </p>
        <div class="fd-hero-meta">
          <span>适用版本：当前在线版本</span>
          <span>示例数据：明远商贸有限公司（2026 年）</span>
          <el-button class="fd-print-btn" size="small" @click="printDoc">
            <el-icon><Printer /></el-icon>打印 / 存为 PDF
          </el-button>
        </div>
      </header>

      <!-- eslint-disable-next-line vue/no-v-html —— 正文是仓库里自己写的 Markdown，
           不含用户输入，不存在注入面。 -->
      <div ref="bodyEl" class="fd-markdown" @click="onBodyClick" v-html="html" />

      <footer class="fd-foot">
        <p>没找到想问的？先看第 15 章「常见问题」；仍然解决不了，请联系账套的所有者或系统维护方。</p>
        <el-button size="small" @click="backTop">回到顶部</el-button>
      </footer>
    </article>

    <!-- 点图放大：文档里的表格字小，截图必须能看全。 -->
    <div v-if="preview" class="fd-lightbox no-print" role="dialog" aria-label="查看大图" @click="preview = null">
      <img :src="preview" alt="放大的功能截图">
      <span class="fd-lightbox-hint">点击任意处关闭</span>
    </div>
  </div>
</template>

<script setup>
/**
 * 功能文档页。
 *
 * 三个决定：
 *
 * 1. **正文用 Markdown**，不写成一堆 Vue 模板 —— 文档要能整段增删、能被
 *    grep，写成标签之后改一句话都得翻三层结构。
 * 2. **图片走相对路径**：正文里写 `docs/xx.png`，图片放在 `public/docs/`
 *    下，由浏览器按当前站点根解析。
 *
 *    **刻意不补 `assetBase`**：那个前缀是给「带内容哈希的 JS/CSS」用的
 *    （走 CDN 时只有 `/assets/` 那一段搬到 CDN），而 `public/` 下的文件
 *    永远由源站发。硬拼 CDN 前缀会让线上文档的图**整片裂开**。
 * 3. **目录从标题生成**，不手写一份 —— 手写的目录改章节时必然漏。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import MarkdownIt from 'markdown-it'
import raw from '@/docs/功能文档.md?raw'
import { Printer } from '@element-plus/icons-vue'

const md = new MarkdownIt({ html: true, linkify: true, breaks: false })

// 图片：统一懒加载。路径保持相对 —— 见上面第 2 条说明。
const defaultImage = md.renderer.rules.image
md.renderer.rules.image = (tokens, idx, options, env, self) => {
  const token = tokens[idx]
  const src = token.attrGet('src') || ''
  if (src && !/^(https?:)?\/\//i.test(src) && !src.startsWith('data:')) {
    token.attrSet('src', src.replace(/^\.?\//, ''))
  }
  token.attrSet('loading', 'lazy')
  return defaultImage(tokens, idx, options, env, self)
}

// 标题加锚点 id，并顺手收集成目录。
const headings = []
let headingSeq = 0
// **heading_open 默认没有规则**（markdown-it 只给 image/code 这几个装了
// 现成的渲染器），直接取会拿到 undefined —— 一调用就 "is not a function"。
// 兜底成 renderToken：那正是 markdown-it 自己的默认行为。
const defaultHeadingOpen = md.renderer.rules.heading_open
  || ((tokens, idx, options, env, self) => self.renderToken(tokens, idx, options))
md.renderer.rules.heading_open = (tokens, idx, options, env, self) => {
  const token = tokens[idx]
  const level = Number(token.tag.slice(1))
  const inline = tokens[idx + 1]
  const text = inline ? inline.content.replace(/[*_`]/g, '').trim() : ''
  if ((level === 2 || level === 3) && text) {
    const id = `fd-sec-${++headingSeq}`
    token.attrSet('id', id)
    headings.push({ id, level, text })
  }
  return defaultHeadingOpen(tokens, idx, options, env, self)
}

const headingList = headings
const html = md.render(raw)

const keyword = ref('')
const activeId = ref(headingList[0]?.id || '')
const preview = ref('')
const bodyEl = ref(null)

const shownHeadings = computed(() => {
  const kw = keyword.value.trim()
  if (!kw) return headingList
  return headingList.filter((h) => h.text.includes(kw))
})

/** 跳转用 scrollIntoView：`.content` 是滚动容器，改 location.hash 会触发
 *  路由（hash 路由）—— 文档锚点不能走那一条。 */
function jumpTo(id) {
  const el = document.getElementById(id)
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
  activeId.value = id
}

function onBodyClick(event) {
  const target = event.target
  if (target instanceof HTMLImageElement) preview.value = target.src
}

function printDoc() {
  window.print()
}

function backTop() {
  document.querySelector('.content')?.scrollTo({ top: 0, behavior: 'smooth' })
}

// 滚动高亮当前章节：目录一长，读者需要知道自己在哪。
let observer = null
let alive = true
onMounted(async () => {
  await nextTick()
  if (!alive) return
  const root = document.querySelector('.content')
  observer = new IntersectionObserver(
    (entries) => {
      if (!alive) return
      const visible = entries.filter((e) => e.isIntersecting)
      if (visible.length) activeId.value = visible[0].target.id
    },
    { root, rootMargin: '0px 0px -75% 0px', threshold: 0 }
  )
  headingList.forEach((h) => {
    const el = document.getElementById(h.id)
    if (el) observer.observe(el)
  })
})
onBeforeUnmount(() => {
  alive = false
  observer?.disconnect()
  observer = null
})
</script>

<style scoped>
.fd-page {
  display: flex;
  align-items: flex-start;
  gap: 22px;
  max-width: 1240px;
  margin: 0 auto;
  padding: 18px 20px 48px;
}

/* ── 左侧目录 ─────────────────────────────────────────────────────── */
.fd-toc {
  position: sticky;
  top: 0;
  flex: 0 0 232px;
  max-height: calc(100vh - 130px);
  overflow: auto;
  padding: 14px 10px 18px;
  border: 1px solid var(--cwq-hairline);
  border-radius: 12px;
  background: #fff;
}
.fd-toc-head {
  display: flex; align-items: baseline; justify-content: space-between;
  padding: 0 6px 8px;
}
.fd-toc-title { font-size: 13px; font-weight: 650; color: var(--cwq-chrome-strong); }
.fd-toc-count { font-size: 11px; color: #98a2b3; }
.fd-search {
  width: 100%;
  margin-bottom: 8px;
  padding: 7px 10px;
  border: 1px solid var(--cwq-border);
  border-radius: 8px;
  font-size: 12.5px;
  outline: none;
  background: #fbfcfe;
}
.fd-search:focus { border-color: var(--cwq-primary); background: #fff; }
.fd-toc-list { display: flex; flex-direction: column; gap: 1px; }
.fd-toc-item {
  display: block;
  padding: 6px 9px;
  border-radius: 7px;
  color: #475467;
  font-size: 12.5px;
  line-height: 1.45;
  text-decoration: none;
  transition: background .14s, color .14s;
}
.fd-toc-item:hover { background: #f1f5fb; color: var(--cwq-primary); }
.fd-toc-item.is-sub { padding-left: 20px; font-size: 12px; color: #667085; }
.fd-toc-item.is-active { background: #eaf1fe; color: var(--cwq-primary); font-weight: 600; }
.fd-toc-empty { padding: 8px 9px; font-size: 12px; color: #98a2b3; }

/* ── 正文 ─────────────────────────────────────────────────────────── */
.fd-doc {
  flex: 1;
  min-width: 0;
  max-width: 940px;
  background: #fff;
  border: 1px solid var(--cwq-hairline);
  border-radius: 14px;
  box-shadow: 0 1px 3px rgb(16 24 40 / 4%);
  padding: 28px 40px 36px;
}
.fd-hero { padding-bottom: 18px; border-bottom: 1px solid var(--cwq-hairline); margin-bottom: 8px; }
.fd-hero-kicker {
  display: inline-block;
  padding: 2px 9px;
  border-radius: 999px;
  background: #eef4ff;
  color: var(--cwq-primary);
  font-size: 11.5px;
  font-weight: 650;
  letter-spacing: .04em;
}
.fd-hero-title { margin: 10px 0 6px; font-size: 26px; letter-spacing: -.02em; color: #101828; }
.fd-hero-sub { margin: 0; color: #475467; font-size: 14px; line-height: 1.8; }
.fd-hero-meta {
  display: flex; flex-wrap: wrap; align-items: center; gap: 14px;
  margin-top: 12px; color: #98a2b3; font-size: 12px;
}
.fd-print-btn { margin-left: auto; }

.fd-foot {
  display: flex; align-items: center; justify-content: space-between; gap: 16px;
  margin-top: 34px; padding-top: 16px;
  border-top: 1px solid var(--cwq-hairline);
  color: #98a2b3; font-size: 12.5px;
}

/* Markdown 正文排版。用 :deep 是因为内容来自 v-html。 */
.fd-markdown :deep(h2) {
  margin: 40px 0 14px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--cwq-hairline);
  font-size: 21px;
  color: #101828;
  letter-spacing: -.01em;
  scroll-margin-top: 14px;
}
.fd-markdown :deep(h3) {
  margin: 26px 0 10px;
  font-size: 16.5px;
  color: #1d2939;
  scroll-margin-top: 14px;
}
.fd-markdown :deep(p) { margin: 10px 0; color: #344054; font-size: 14px; line-height: 1.9; }
.fd-markdown :deep(ul),
.fd-markdown :deep(ol) { margin: 8px 0 12px; padding-left: 22px; color: #344054; }
.fd-markdown :deep(li) { margin: 5px 0; font-size: 14px; line-height: 1.85; }
.fd-markdown :deep(strong) { color: #101828; }
.fd-markdown :deep(code) {
  padding: 1px 5px;
  border-radius: 4px;
  background: #f2f4f7;
  color: #b54708;
  font-size: 12.5px;
}
.fd-markdown :deep(a) { color: var(--cwq-primary); }
.fd-markdown :deep(blockquote) {
  margin: 14px 0;
  padding: 10px 14px;
  border-left: 3px solid #f7b27a;
  border-radius: 0 8px 8px 0;
  background: #fffaf3;
  color: #7a4a12;
}
.fd-markdown :deep(blockquote p) { margin: 4px 0; color: inherit; font-size: 13.5px; }
.fd-markdown :deep(table) {
  width: 100%;
  margin: 14px 0 18px;
  border-collapse: collapse;
  font-size: 13px;
}
.fd-markdown :deep(th),
.fd-markdown :deep(td) {
  padding: 7px 10px;
  border: 1px solid var(--cwq-hairline);
  text-align: left;
  vertical-align: top;
  line-height: 1.7;
}
.fd-markdown :deep(th) { background: #f8fafc; color: #344054; font-weight: 650; }
.fd-markdown :deep(td) { color: #475467; }

/* 截图：整幅展示、可点开大图。 */
.fd-markdown :deep(p > img) {
  display: block;
  width: 100%;
  margin: 12px 0 4px;
  border: 1px solid var(--cwq-hairline);
  border-radius: 10px;
  box-shadow: 0 2px 8px rgb(16 24 40 / 6%);
  cursor: zoom-in;
}
.fd-markdown :deep(p:has(> img)) { margin: 8px 0; }
.fd-markdown :deep(p:has(> img) em) {
  display: block;
  margin-top: 6px;
  color: #98a2b3;
  font-size: 12px;
  text-align: center;
  font-style: normal;
}
.fd-markdown :deep(hr) { margin: 28px 0; border: 0; border-top: 1px solid var(--cwq-hairline); }

/* ── 大图预览 ─────────────────────────────────────────────────────── */
.fd-lightbox {
  position: fixed;
  inset: 0;
  z-index: 3000;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 28px;
  background: rgb(15 23 42 / 82%);
  cursor: zoom-out;
}
.fd-lightbox img {
  max-width: 96vw;
  max-height: 88vh;
  border-radius: 8px;
  box-shadow: 0 12px 40px rgb(0 0 0 / 40%);
}
.fd-lightbox-hint { color: rgb(255 255 255 / 65%); font-size: 12px; }

@media (max-width: 1080px) {
  .fd-toc { display: none; }
  .fd-doc { padding: 22px 20px 28px; }
}

@media print {
  .fd-toc, .fd-hero-meta, .fd-foot, .fd-lightbox { display: none !important; }
  .fd-page { display: block; padding: 0; }
  .fd-doc { border: 0; box-shadow: none; max-width: none; padding: 0; }
  .fd-markdown :deep(p > img) { break-inside: avoid; box-shadow: none; }
  .fd-markdown :deep(h2), .fd-markdown :deep(h3) { break-after: avoid; }
}
</style>
