/**
 * 凭证录入页的「插入位」上下文：什么时候作废、什么时候换号。
 *
 * 两件事都在这里钉住（都是 2026-11-01 用户报出来的）：
 *
 *  1. **点「增加凭证」后新凭证上留着上一张的内容。**
 *     「增加凭证 / 插入凭证」跳的是**同一条路由记录**（voucher-new），只是 query 变了
 *     —— MainLayout 的 viewKey 里没有 query，组件**不会重挂**。于是光盯着
 *     route.params.id 的那个 watcher 根本不触发，load() 不跑，上一张的分录、
 *     幂等键、乐观锁令牌全留在新凭证上。
 *     修法：路由 watcher 盯着「这一页指的是哪一张凭证」（pageTarget），
 *     换了凭证就把上一张的痕迹先抹干净（resetForm）。
 *
 *  2. **日期改到别的期间就不该被拒**（用户：不要限制修改时间）。
 *     插入位（占参照的号、后面的号顺位）是**期间内**的说法；跨期时这张就是
 *     目标期的一张普通凭证，号由那一期自己发 —— 所以日期一改到别的期间，
 *     页面上的号要换成那一期该发的那个。
 *
 * 这里测的是**行为**：从**真实组件源码**里抠出那几个函数跑一遍，
 * 不抄一份等价实现（抄一份只能证明抄的那份是对的）。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/voucher/VoucherEdit.vue', import.meta.url), 'utf8')

/**
 * 配平括号：跳过字符串字面量、注释与正则字面量。
 *
 * 少了这一步，源码里一句「{…}」的中文注释就能把抠出来的函数截断 ——
 * 而截断了的函数照样能 eval，只是测的是另一样东西。
 */
function matchBracket(src, start, open, close) {
  let depth = 0, quote = null, k = start
  while (k < src.length) {
    const c = src[k]
    if (quote) {
      if (c === '\\') { k += 2; continue }
      if (c === quote) quote = null
      k++
      continue
    }
    if (c === '/' && src[k + 1] === '/') {
      const nl = src.indexOf('\n', k)
      k = nl === -1 ? src.length : nl
      continue
    }
    if (c === '/' && src[k + 1] === '*') {
      const end = src.indexOf('*/', k + 2)
      k = end === -1 ? src.length : end + 2
      continue
    }
    if (c === "'" || c === '"' || c === '`') { quote = c; k++; continue }
    if (c === open) depth++
    else if (c === close) { depth--; if (depth === 0) return k }
    k++
  }
  return -1
}

/** 抠出 `function <name>(...) {...}` 的整段源码。 */
function grabFn(name) {
  const m = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(SRC)
  assert.ok(m, `源码里找不到 function ${name}(`)
  const i = m.index
  const close = matchBracket(SRC, SRC.indexOf('(', i), '(', ')')
  assert.ok(close !== -1, `${name} 的参数表没配平`)
  const bodyStart = SRC.indexOf('{', close)
  const bodyEnd = matchBracket(SRC, bodyStart, '{', '}')
  assert.ok(bodyEnd !== -1, `${name} 的函数体没配平`)
  return SRC.slice(i, bodyEnd + 1)
}

/**
 * 抠出某个 `watch(...)` 的回调（那个 async 箭头函数）整段源码。
 *
 * watcher 的回调是**内联**的，没法按函数名抠 —— 这里从 watch( 那一行往后找
 * 第一个 async 箭头，再按花括号配平取到它的结尾。
 */
function grabWatchCallback(marker) {
  const at = SRC.indexOf(marker)
  assert.ok(at !== -1, `源码里找不到 ${marker}`)
  const arrowAt = SRC.indexOf('async (', at + marker.length)
  assert.ok(arrowAt !== -1 && arrowAt - at < 400, 'watch 的回调没找着')
  const bodyStart = SRC.indexOf('{', arrowAt)
  const bodyEnd = matchBracket(SRC, bodyStart, '{', '}')
  assert.ok(bodyEnd !== -1, 'watch 回调的花括号没配平')
  return SRC.slice(arrowAt, bodyEnd + 1)
}

/** 把抠出来的源码放进一个 ctx 里跑起来（house style：状态与依赖全从外面喂）。 */
function build(src, ctx, names) {
  const decls = names.map((n) => `const ${n} = ctx.${n}`).join('\n')
  return new Function('ctx', `${decls}\nreturn (${src})`)(ctx)
}

// ---------------------------------------------------------------- periodOfDate

function buildPeriodOfDate(periods) {
  const src = grabFn('periodOfDate')
  return build(src, { store: { periods } }, ['store'])
}

test('periodOfDate：按年月找那一期，与后端 find_period 同一口径', () => {
  const periods = [
    { id: 1, year: 2026, month: 3 },
    { id: 2, year: 2026, month: 11 },
  ]
  const periodOfDate = buildPeriodOfDate(periods)
  assert.equal(periodOfDate('2026-11-15')?.id, 2)
  assert.equal(periodOfDate('2026-03-01')?.id, 1)
})

test('periodOfDate：不在本账套的会计期间里 → null（让服务端把那句话说出来）', () => {
  const periodOfDate = buildPeriodOfDate([{ id: 1, year: 2026, month: 3 }])
  assert.equal(periodOfDate('2027-01-05'), null)
  assert.equal(periodOfDate(''), null)
})

// -------------------------------------------------------------- 日期改了换号

function buildDateWatcher(over = {}) {
  const src = grabWatchCallback('watch(() => form.voucher_date,')
  const ctx = {
    voucherId: { value: 0 },
    insertCtx: { value: null },
    form: { voucher_date: '', voucher_no: '' },
    periodOfDate: buildPeriodOfDate([]),
    store: { periods: [], bookId: 1 },
    api: { nextVoucher: async () => ({ voucher_no: '' }) },
    ...over,
  }
  return { watcher: build(src, ctx, Object.keys(ctx)), ctx }
}

test('日期改到别的期间 → 号换成那一期该发的（插入位是期间内的事）', async () => {
  let asked = null
  const { watcher, ctx } = buildDateWatcher({
    insertCtx: { value: { period_id: 1, voucher_no: '记0006' } },
    form: { voucher_date: '2026-11-15', voucher_no: '记0006' },
    periodOfDate: buildPeriodOfDate([{ id: 1, year: 2026, month: 10 }, { id: 2, year: 2026, month: 11 }]),
    api: {
      nextVoucher: async (bookId, periodId) => {
        asked = { bookId, periodId }
        return { voucher_no: '记0001' }
      },
    },
  })
  await watcher('2026-11-15')
  assert.deepEqual(asked, { bookId: 1, periodId: 2 }, '没去问那一期该发什么号')
  assert.equal(ctx.form.voucher_no, '记0001', '号还摆着别家期间的那个')
})

test('日期还在参照那一期 → 号不动（插入位那个号）', async () => {
  let asked = 0
  const { watcher, ctx } = buildDateWatcher({
    insertCtx: { value: { period_id: 1, voucher_no: '记0006' } },
    form: { voucher_date: '2026-10-20', voucher_no: '记0006' },
    periodOfDate: buildPeriodOfDate([{ id: 1, year: 2026, month: 10 }]),
    api: { nextVoucher: async () => { asked++; return { voucher_no: '记0001' } } },
  })
  await watcher('2026-10-20')
  assert.equal(asked, 0, '还在同一期，不该去重新问号')
  assert.equal(ctx.form.voucher_no, '记0006')
})

test('日期改回参照那一期 → 号还回插入位那个', async () => {
  const { watcher, ctx } = buildDateWatcher({
    insertCtx: { value: { period_id: 1, voucher_no: '记0006' } },
    form: { voucher_date: '2026-10-20', voucher_no: '记0001' },
    periodOfDate: buildPeriodOfDate([{ id: 1, year: 2026, month: 10 }]),
  })
  await watcher('2026-10-20')
  assert.equal(ctx.form.voucher_no, '记0006')
})

test('已落库的凭证改日期 → 不碰号（那条路走服务端的换号）', async () => {
  let asked = 0
  const { watcher, ctx } = buildDateWatcher({
    voucherId: { value: 12 },
    insertCtx: { value: { period_id: 1, voucher_no: '记0006' } },
    form: { voucher_date: '2026-11-15', voucher_no: '记0006' },
    periodOfDate: buildPeriodOfDate([{ id: 1, year: 2026, month: 10 }, { id: 2, year: 2026, month: 11 }]),
    api: { nextVoucher: async () => { asked++; return { voucher_no: '记0001' } } },
  })
  await watcher('2026-11-15')
  assert.equal(asked, 0)
  assert.equal(ctx.form.voucher_no, '记0006')
})

// ------------------------------------------------ 换了凭证就抹干净上一张的痕迹

function buildRouteWatcher(over = {}) {
  const src = grabWatchCallback('watch(() => [store.bookId, store.periodId, store.currentYear, pageTarget.value],')
  const calls = []
  const ctx = {
    store: { bookId: 1, createdVoucher: { bookId: 1, id: 7 } },
    formBookId: { value: 1 },
    flushIfDirty: async () => { calls.push('flush'); return true },
    resetForm: () => { calls.push('reset') },
    route: { name: 'voucher-new' },
    load: async () => { calls.push('load') },
    nextTick: (fn) => fn(),
    syncGridWidth: () => {},
    ...over,
  }
  return { watcher: build(src, ctx, Object.keys(ctx)), ctx, calls }
}

test('路由 watcher 必须盯着「这一页指的是哪一张凭证」', () => {
  // 光盯 route.params.id 是不够的：「增加凭证」跳的是同一条路由记录，
  // 只是 query 变了 —— 组件不重挂，params.id 一个字没动。
  const at = SRC.indexOf('watch(() => [store.bookId, store.periodId, store.currentYear,')
  assert.ok(at !== -1, '路由 watcher 没找着')
  const line = SRC.slice(at, SRC.indexOf('\n', at))
  assert.ok(line.includes('pageTarget.value'), '路由 watcher 没盯 pageTarget —— 换凭证时它不会触发')
})

test('参照凭证换了（新开一张）→ 上一张的痕迹先抹干净', async () => {
  const { watcher, ctx, calls } = buildRouteWatcher()
  await watcher(
    [1, 10, 2026, 'voucher-new||9297:after'],
    [1, 10, 2026, 'voucher-new||'],
  )
  assert.ok(calls.includes('reset'), '没抹上一张的痕迹 —— 新凭证上会留着上一张的内容')
  assert.equal(ctx.store.createdVoucher, null, '「刚建出来的那张」记号说的还是上一张')
  assert.ok(calls.includes('load'), '没重载这张凭证')
})

test('只是切了期间（不是换凭证）→ 不抹表单（抹了会把人填到一半的数丢掉）', async () => {
  const { watcher, calls } = buildRouteWatcher()
  await watcher(
    [1, 11, 2026, 'voucher-new||9297:after'],
    [1, 10, 2026, 'voucher-new||9297:after'],
  )
  assert.ok(!calls.includes('reset'), '切期间就把人填的数抹了')
})
