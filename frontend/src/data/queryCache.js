import { serializeQueryKey } from './queryKeys.js'

export const CACHE_DEFAULTS = Object.freeze({
  // 前端没有服务端 data_version；业务数据不应在已完成缓存中命中旧值。
  // cacheTime 保留用于写后重取和同时发出的相同查询共享结果。
  metadata: Object.freeze({ staleTime: 0, cacheTime: 600_000 }),
  list: Object.freeze({ staleTime: 0, cacheTime: 300_000 }),
  ledger: Object.freeze({ staleTime: 0, cacheTime: 300_000 }),
  immediate: Object.freeze({ staleTime: 0, cacheTime: 300_000 }),
})

const entries = new Map()
const inflight = new Map()
const listeners = new Map()
const globalListeners = new Set()
const keyVersions = new Map()
let cacheEpoch = 0

function now() {
  return Date.now()
}

function notify(key, event) {
  const fullEvent = { ...event, key: event.key ?? key }
  const set = listeners.get(key)
  for (const listener of [...(set || [])]) {
    try { listener(fullEvent) } catch { /* one subscriber must not break the cache */ }
  }
  for (const listener of [...globalListeners]) {
    try { listener(fullEvent) } catch { /* one subscriber must not break the cache */ }
  }
}

function optionsFor(options = {}) {
  const defaults = CACHE_DEFAULTS[options.profile] || CACHE_DEFAULTS.list
  return {
    staleTime: options.staleTime ?? defaults.staleTime,
    cacheTime: options.cacheTime ?? defaults.cacheTime,
    tags: Array.isArray(options.tags) ? [...new Set(options.tags.filter(Boolean))] : [],
    scope: options.scope || null,
  }
}

function isExpired(entry, time = now()) {
  return !entry || time - entry.updatedAt > entry.cacheTime
}

function isStale(entry, time = now()) {
  return !entry || entry.invalidated === true || time - entry.updatedAt >= entry.staleTime
}

function readEntry(serialized) {
  const entry = entries.get(serialized)
  if (!entry) return null
  if (isExpired(entry)) {
    entries.delete(serialized)
    notify(serialized, { type: 'evict', key: serialized })
    return null
  }
  return entry
}

function startFetch(serialized, key, query, options) {
  const current = inflight.get(serialized)
  const version = keyVersions.get(serialized) || 0
  if (current?.version === version) return current.promise
  const startedAtEpoch = cacheEpoch
  const existingAtStart = readEntry(serialized)
  const background = Boolean(existingAtStart)

  const promise = Promise.resolve().then(query).then((data) => {
    if (startedAtEpoch !== cacheEpoch || version !== (keyVersions.get(serialized) || 0)) {
      // **这一趟被作废了**：结果不再写进缓存，也不能当成「最新值」通知出去。
      //
      // 但**必须通知「这一趟结束了」** —— 以前这里是静默 return，既不发
      // success 也不发 error。等这一趟结束的监听方（换页骨架屏的
      // ``pendingInitialQueries``）就永远等不到终止事件，骨架屏永久停住，
      // 那一页点不动。
      //
      // 所以这里发一个**独立**的事件类型：不是 success（结果已经作废，
      // 不能当作最新值用），也不是 error（这一趟没出错）。
      notify(serialized, { type: 'settled', key: serialized, stale: true })
      return data
    }
    const previous = entries.get(serialized)
    const policy = optionsFor({ ...previous, ...options })
    const entry = {
      key,
      data,
      updatedAt: now(),
      invalidated: false,
      staleTime: policy.staleTime,
      cacheTime: policy.cacheTime,
      tags: policy.tags.length ? policy.tags : (previous?.tags || []),
      scope: policy.scope || previous?.scope || null,
      query,
      options: { ...options },
    }
    entries.set(serialized, entry)
    notify(serialized, { type: 'success', key: serialized, data, entry })
    return data
  }).catch((error) => {
    if (startedAtEpoch !== cacheEpoch || version !== (keyVersions.get(serialized) || 0)) {
      // 同样：**这一趟结束了**（虽然结果被作废丢弃了）。不发终止事件的话，
      // 等它结束的那一方会一直等下去（见上面那段说明）。
      notify(serialized, { type: 'settled', key: serialized, stale: true })
      throw error
    }
    const entry = entries.get(serialized)
    notify(serialized, { type: 'error', key: serialized, error, entry, background })
    throw error
  }).finally(() => {
    if (inflight.get(serialized)?.promise === promise) inflight.delete(serialized)
  })

  const requestPolicy = optionsFor(options)
  inflight.set(serialized, {
    version,
    promise,
    tags: requestPolicy.tags,
    scope: requestPolicy.scope,
  })
  notify(serialized, { type: 'fetching', key: serialized, background })
  return promise
}

export const queryCache = {
  /** Return a live snapshot without starting a request. */
  peek(key) {
    const serialized = serializeQueryKey(key)
    const entry = readEntry(serialized)
    if (!entry) return null
    return {
      key: entry.key,
      data: entry.data,
      updatedAt: entry.updatedAt,
      stale: isStale(entry),
      // 「因为有写操作而作废」和「只是放久了过期」是两回事：
      // 前者要立刻主动重取命中的条目（界面不能停在写之前）；
      // 后者只影响事件语义。两者在读取侧都已经表现为「回网络」。
      invalidated: entry.invalidated === true,
      age: now() - entry.updatedAt,
      tags: [...entry.tags],
      scope: entry.scope,
    }
  },

  has(key) {
    return Boolean(this.peek(key))
  },

  /** The invalidation generation used to reject a pre-write in-flight read. */
  version(key) {
    return `${cacheEpoch}:${keyVersions.get(serializeQueryKey(key)) || 0}`
  },

  /** Start or join one request. The promise is shared by all callers of the key. */
  fetch(key, query, options = {}) {
    const serialized = serializeQueryKey(key)
    const existing = readEntry(serialized)
    const policy = optionsFor(options)
    if (existing) {
      // Preserve the most recent policy/tags when a later component supplies them.
      existing.staleTime = policy.staleTime
      existing.cacheTime = policy.cacheTime
      if (policy.tags.length) existing.tags = policy.tags
      if (policy.scope) existing.scope = policy.scope
      existing.query = query
      existing.options = { ...existing.options, ...options }
    }
    return startFetch(serialized, key, query, options)
  },

  subscribe(key, listener) {
    const serialized = serializeQueryKey(key)
    let set = listeners.get(serialized)
    if (!set) {
      set = new Set()
      listeners.set(serialized, set)
    }
    set.add(listener)
    return () => {
      set.delete(listener)
      if (!set.size) listeners.delete(serialized)
    }
  },

  subscribeAll(listener) {
    globalListeners.add(listener)
    return () => globalListeners.delete(listener)
  },

  /**
   * 作废缓存条目。
   *
   * 三种选法 —— **给了标签或 key 就按它们挑；两样都没给，就是「这一册里全作废」**：
   *   · `key` / `keys` —— 就这几条；
   *   · `tags` —— 带这些标签的全部；
   *   · `scope` + `bookId` —— 这一册里的全部（顶栏「刷新当前页」走这条）。
   */
  invalidate({ key, keys, tags = [], scope, bookId } = {}) {
    const exact = new Set([...(keys || []), ...(key ? [key] : [])].map(serializeQueryKey))
    const wantedTags = new Set(tags)
    const bookScope = bookId === undefined || bookId === null ? null : `book:${bookId}`
    const removed = []
    // **「要作废哪几条」只问标签和 key；scope/bookId 是「在哪一册里作废」。**
    //
    // 以前把 scope 也算进了 hasSelector，于是顶栏那个「刷新当前页」按钮
    // （`invalidate({ scope: 'book', bookId })` —— 不带标签也不带 key）
    // 落进了「必须命中某个标签或某个 key」的分支，而它一个都没给 ——
    // 于是**一条都作废不了**：点刷新 → 页面重挂 → 重新读 → 读到的是
    // 没被作废的缓存 → 界面上还是原来那一屏，网络面板里连一趟新请求都没有。
    // 只有按浏览器的 F5 才作数（整页 reload 把内存里那份缓存一起带走了）。
    //
    // 现在：给了标签或 key 就按它们挑；两样都没给就是「这一册里全作废」。
    const hasSelector = exact.size > 0 || wantedTags.size > 0
    const versioned = new Set()
    for (const [serialized, entry] of entries) {
      const exactMatch = exact.has(serialized)
      const tagMatch = wantedTags.size > 0 && [...wantedTags].some((tag) => entry.tags.includes(tag))
      const scopeMatch = scope ? entry.scope === scope : true
      const bookMatch = bookScope ? entry.tags.includes(bookScope) || entry.scope === bookScope : true
      if ((!hasSelector || exactMatch || tagMatch) && scopeMatch && bookMatch) {
        // Keep the last usable value so active pages can continue rendering it while
        // the invalidated query is fetched again in the background.
        keyVersions.set(serialized, (keyVersions.get(serialized) || 0) + 1)
        versioned.add(serialized)
        entry.invalidated = true
        entry.updatedAt = now()
        removed.push(serialized)
        notify(serialized, { type: 'invalidate', key: serialized })
      }
    }
    for (const [serialized, request] of inflight) {
      if (versioned.has(serialized)) continue
      const tagMatch = wantedTags.size > 0 && [...wantedTags].some((tag) => request.tags?.includes(tag))
      const scopeMatch = scope ? request.scope === scope : true
      const bookMatch = bookScope
        ? request.tags?.includes(bookScope) || request.scope === bookScope
        : true
      const exactMatch = exact.has(serialized)
      if ((!hasSelector || exactMatch || tagMatch) && scopeMatch && bookMatch) {
        keyVersions.set(serialized, (keyVersions.get(serialized) || 0) + 1)
        versioned.add(serialized)
      }
    }
    // **「作废之后把每条旧查询原样重发一遍」在这里被删掉了（2026-11-08）。**
    //
    // 原来这里有一圈 ``for (… refresh) void startFetch(…)``：作废时把每条
    // 缓存条目里存着的 ``entry.query`` 重新发一趟，想让缓存「写完之后是新数」。
    //
    // 它从来没起到那个作用 —— ``CACHE_DEFAULTS`` 里四个 profile 的
    // ``staleTime`` 全是 0，``isStale()`` 因此恒为真，``client.js`` 的读取侧
    // 永远回网络（那边的注释也写了这一点）。也就是说**这份缓存从不作读源**，
    // 重取回来的数据写进条目之后没有任何人会读到它：``useCachedQuery`` 那套
    // 订阅机制全仓没有一个页面在用。
    //
    // 而它付出的代价是实打实的：一次凭证自动保存（700ms 防抖）就重放
    // 会话里攒下的**每一条**命中查询。生产日志实测 19:40–20:05 的 1693 条
    // 请求里，769 条 ``ledger/voucher-balances``（每条都是一次整本账聚合）
    // 就是这么来的 —— 59 次写 × 每次约 22.7 条，98% 落在写后同一簇里。
    //
    // 页面「写完之后要看到新数」靠的**不是**这里，是各页面自己在写完之后的
    // 显式重载。缓存作废本身仍然照常：``keyVersions`` 照旧递增，
    // **写之前在途的旧响应照样会被丢弃**（见 ``startFetch`` 里的版本比较）。
    //
    // shortcut: 这里不再主动预热缓存；哪天 ``staleTime`` 调成大于 0
    // （让缓存真的作读源），需要把「写后预热」按需补回来，否则写完的第一屏
    // 会先拿到旧值再自己过期。
    return removed.length
  },

  remove({ scope, bookId } = {}) {
    const bookScope = bookId === undefined || bookId === null ? null : `book:${bookId}`
    const removed = []
    const versioned = new Set()
    for (const [serialized, entry] of entries) {
      const scopeMatch = !scope || entry.scope === scope
      const bookMatch = !bookScope || entry.tags.includes(bookScope)
      if (scopeMatch && bookMatch) {
        entries.delete(serialized)
        keyVersions.set(serialized, (keyVersions.get(serialized) || 0) + 1)
        versioned.add(serialized)
        removed.push(serialized)
        notify(serialized, { type: 'invalidate', key: serialized })
      }
    }
    for (const [serialized, request] of inflight) {
      if (versioned.has(serialized)) continue
      const scopeMatch = !scope || request.scope === scope
      const bookMatch = !bookScope || request.tags?.includes(bookScope) || request.scope === bookScope
      if (scopeMatch && bookMatch) {
        keyVersions.set(serialized, (keyVersions.get(serialized) || 0) + 1)
      }
    }
    return removed.length
  },

  clear() {
    const keys = [...entries.keys()]
    cacheEpoch += 1
    entries.clear()
    inflight.clear()
    keyVersions.clear()
    for (const key of keys) notify(key, { type: 'invalidate', key })
    return keys.length
  },

  size() {
    return entries.size
  },

  _resetForTests() {
    cacheEpoch += 1
    entries.clear()
    inflight.clear()
    listeners.clear()
    globalListeners.clear()
    keyVersions.clear()
  },
}

export default queryCache
