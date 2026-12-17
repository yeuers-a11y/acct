/**
 * 审核页的行为（页面只负责画）。
 *
 * 这里钉住的是**执行规则**，不是视觉效果：
 *   · 确认前重验：服务端此刻的预览摘要必须还是人看过的那一份，否则拒绝执行；
 *   · 提交结果不明（断网 / 超时 / 没有响应）**只查不重发** —— 确认是
 *     「执行一次」的动作，重发就是拿幂等键赌一把；
 *   · 终态（已执行 / 已驳回 / 已失效 / 已过期 / 已撤销）不再执行；
 *   · 切回前台、每 30 秒各重验一次当前状态，失效立刻反映到按钮上。
 */
import { computed, ref } from 'vue'
import * as api from '@/api/mcpProposals'
import { notifyBookChanged } from '@/utils/bookChangeBroadcast'
import { dateTimeMs } from '@/utils/datetime'
import { failureText } from '@/utils/errorText'
import { proposalRequiresPassword, unknownActions } from '@/utils/proposalActions'

/** 终态：这些状态下的提案不能再确认、也不能再驳回。 */
export const TERMINAL_STATUSES = ['APPLIED', 'REJECTED', 'STALE', 'EXPIRED', 'REVOKED']

/** 服务端把终态原样塞进 blocked_reason 时，前端要换成大白话。 */
const STATUS_BLOCK_TEXT = {
  STALE: '账上的内容已经变了，这张提案不能再执行，请重新提交',
  REVOKED: '这张提案的来源已失效，不能再执行',
  EXPIRED: '这张提案已经过期，不能再执行',
}
const MACHINE_BLOCK_REASON = /^提案状态为\s+[A-Z_]+\s*$/

/**
 * 「系统校验没通过」的文案来源。
 *
 * **已执行 / 已驳回是正常结局，不是校验失败** —— 服务端此时仍会回
 * 「提案状态为 APPLIED」，照抄成警告会让人以为这次改动没落库。
 * 所以这两种状态不产出「阻塞原因」，页面上只留状态徽标与执行回执。
 * 失效 / 撤销 / 过期同理：服务端回的机器状态不能原样念给用户。
 */
export function blockedSummary(proposal) {
  if (!proposal || proposal.can_confirm) return ''
  const status = String(proposal.status || '').toUpperCase()
  if (status === 'APPLIED' || status === 'REJECTED') return ''
  const reason = proposal.blocked_reason || ''
  const mapped = STATUS_BLOCK_TEXT[status]
  // 服务端给了人话（例如「原凭证内容已变化」）就留着；只有机器状态或空话才替换。
  if (mapped && (!reason || MACHINE_BLOCK_REASON.test(reason))) return mapped
  return reason
}

/** 页面停留在待审状态时的状态校验间隔。 */
export const REVIEW_POLL_MS = 30000

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

export function useProposalReview(bookId, proposalId, options = {}) {
  const pollMs = options.pollMs ?? REVIEW_POLL_MS
  const recoverAttempts = options.recoverAttempts ?? 5
  const recoverWaitMs = options.recoverWaitMs ?? 2000
  /**
   * 当前看的是哪一张提案。
   *
   * **可换**（retarget）：审核页里点「同账套的相似提案」会跳到另一张提案，
   * 路由参数变了但组件不会重建 —— 不换目标就会拿着上一张的 id 继续轮询、
   * 甚至拿上一张的摘要去确认另一张。
   */
  const target = { bookId, proposalId }
  /** 当前看的是哪一张提案（换目标后，旧请求的迟到响应必须被丢掉）。 */
  const targetKey = () => `${target.bookId}::${target.proposalId}`
  /** 与审核深链接同一条口径：正整数账套 + 8~128 位提案号。 */
  const PROPOSAL_ID_RE = /^[A-Za-z0-9_-]{8,128}$/
  function targetIsValid() {
    const id = Number(target.bookId)
    return Number.isSafeInteger(id) && id > 0
      && PROPOSAL_ID_RE.test(String(target.proposalId ?? ''))
  }
  const proposal = ref(null)
  const loading = ref(false)
  const loadError = ref('')
  const busy = ref(false)
  /** 提交结果不明：页面显示「正在核实执行结果」，期间只查不重发。 */
  const verifying = ref(false)
  /**
   * 服务端的内容已经和人看过的不一样了（摘要变了）。
   *
   * **不能悄悄把右栏换成新的**：那等于让人确认一份没看过的预览。这里只亮
   * 「原预览已失效」，保留旧快照供解释；要接着办必须显式重新加载、重新审核。
   */
  const staleDetected = ref(false)
  /**
   * **状态没核实到**：上一次提交没收到回执，短核实也没问出结论；或者连
   * 状态都没能查（网络断了、服务端没应答）。
   *
   * 这跟 ``staleDetected`` 不是一回事：那条是「服务端的内容变了，人看过的那
   * 份已经作废」—— 有确切答案；这条是**没有答案**。所以它不锁死确认按钮
   * （锁死就是两颗灰按钮，页面看着像死了），而是摆一句实话 + 一个
   * 「重新加载」的路。
   */
  const stateUnknown = ref(false)
  /** 每轮状态校验刷新的时钟（剩余有效期跟着走）。 */
  const now = ref(Date.now())
  let timer = null
  let focusHandler = null
  let visibilityHandler = null
  /**
   * 换目标的代数：每次 retarget 加一。
   *
   * 只比「当前目标是哪一张」不够 —— 用户可能 A → B → A，旧目标的迟到响应
   * 回来时 key 又对上了。代数只增不减，旧请求一律作废。
   */
  let generation = 0
  /**
   * 提案快照回填代次：加载、轮询、确认与驳回共享。
   *
   * 同一张提案也会有请求交错：旧轮询晚于确认回执返回时，把已执行改回
   * 待审；两次轮询乱序时，先发的结果盖住后发的。任何权威写入或新一趟
   * 状态读取都推进这一代次，旧快照不得再落页。
   */
  let snapshotSeq = 0
  /** 组件是否仍存活；dispose() 后所有在途操作都不再落回页面。 */
  let alive = true

  const status = computed(() => String(proposal.value?.status || '').toUpperCase())
  const terminal = computed(() => TERMINAL_STATUSES.includes(status.value))
  const remainingMs = computed(() => {
    const expires = dateTimeMs(proposal.value?.expires_at)
    return expires === null ? null : expires - now.value
  })
  // 终态（已执行/已驳回/已失效…）的提案即使时间过了也不算「过期」——
  // 那会让人以为已保存的改动没落库。只有还能确认的提案才谈倒计时。
  const expired = computed(() => !terminal.value && remainingMs.value !== null && remainingMs.value <= 0)
  /**
   * 这次确认要不要复核当前密码。
   *
   * **由服务端决定**：提案里冻结的 `requires_password`。首期提案恒为需要，
   * 服务端没带这个字段时也按需要处理（fail-closed）。
   */
  const requiresPassword = computed(() => proposalRequiresPassword(proposal.value))
  /**
   * 提案里本页不认识的动作。
   *
   * **不认识 = 禁确认**：这一页没法把那条改动讲清楚，让人确认一份没看懂的
   * 内容，比不让他确认更糟。
   */
  const unknownAction = computed(() => unknownActions(proposal.value)[0] || '')
  const canConfirm = computed(() => Boolean(
    proposal.value?.can_confirm && !terminal.value && !staleDetected.value
      && !expired.value && !busy.value && !verifying.value
      && !unknownAction.value
  ))

  function applyProposal(data) {
    if (!alive || !data || typeof data !== 'object') return null
    snapshotSeq += 1
    proposal.value = data
    if (terminal.value) verifying.value = false
    // **拿到权威快照了，「没核实到」这句话就不成立** —— 状态是查到了的
    // （哪怕查到的答案是「不能确认」，那也是有答案）。
    stateUnknown.value = false
    return data
  }

  /**
   * 确定性回执可能是「提案本身」，也可能包一层 `{proposal}`；都不认就重读。
   *
   * @returns {Promise<object|null>} 写回页面的权威快照；`null` = 期间换了目标，
   *   这份回执属于上一张提案，已丢弃。
   */
  async function applyConfirmResponse(response, gen) {
    const data = response?.proposal || response
    if (data && typeof data === 'object' && (data.status || data.result)) {
      if (!alive || gen !== generation) return null
      applyProposal(data)
      staleDetected.value = false
      return data
    }
    const fresh = await refresh({ silent: true }).catch(() => null)
    if (!alive || gen !== generation) return null
    return fresh
  }

  async function refresh({ silent = true } = {}) {
    if (!alive || !targetIsValid()) return null
    const gen = generation
    const key = targetKey()
    const snapshot = ++snapshotSeq
    let data
    try {
      data = await api.getProposal(target.bookId, target.proposalId, { silent })
    } catch (error) {
      if (!alive || snapshot !== snapshotSeq || gen !== generation || key !== targetKey()) return null
      throw error
    }
    // 等待期间用户换了一张提案：这份回执是**上一张**的，丢掉。
    if (!alive || snapshot !== snapshotSeq || gen !== generation || key !== targetKey()) return null
    const applied = applyProposal(data)
    // 显式重读 = 人重新看一眼这份预览；失效标记到这儿才算解除。
    staleDetected.value = false
    return applied
  }

  async function refreshQuietly() {
    // 无效目标（脏路由/被清空的参数）不发请求，轮询也不发。
    if (!alive || !targetIsValid()) return
    const gen = generation
    const key = targetKey()
    const book = target.bookId
    const pid = target.proposalId
    const snapshot = ++snapshotSeq
    try {
      const fresh = await api.getProposal(book, pid, { silent: true })
      if (!alive || !fresh || typeof fresh !== 'object') return
      if (snapshot !== snapshotSeq || gen !== generation || key !== targetKey()) return
      // 摘要变了 = 人看过的右栏已经不是服务端此刻要执行的内容：
      // 只亮失效，**不用新快照覆盖**，否则确认的会是没看过的那一份。
      if (proposal.value && fresh.preview_digest !== proposal.value.preview_digest) {
        staleDetected.value = true
        return
      }
      applyProposal(fresh)
    } catch {
      // 状态校验失败不改变页面（详情仍按「不可确认」显示，见 canConfirm）
    }
  }

  async function load() {
    if (!alive) return
    const gen = generation
    loading.value = true
    loadError.value = ''
    // **别在发请求之前就清失效标记**：请求失败时（网络断了、服务端没应答）
    // 页面还留着那份**已经作废**的预览，而标记被清了就等于把确认键点亮 ——
    // 人会拿着看过的那份去确认一个服务端已经不认的摘要。
    // refresh() 成功时会自己清。
    try {
      await refresh({ silent: false })
    } catch (error) {
      if (alive && gen === generation) loadError.value = failureText(error, '加载失败')
    } finally {
      // 旧目标的加载不能把新目标的「正在加载」提前关掉。
      if (alive && gen === generation) loading.value = false
    }
  }

  /**
   * 确认执行。
   *
   * @param {string} password 本次密码复核用；只随这一趟请求发出，不留存。
   *   **免密码的动作可以传空** —— 要不要复核由服务端提案行上冻结的策略决定。
   * @returns {Promise<{ok:boolean, reason?:string}>}
   *   reason：``busy``（上一趟还在提交/核实）/ ``stale``（预览/状态已变）/
   *   ``password`` / ``terminal`` / ``unknown-action``（本页不认识这个动作）/
   *   ``retargeted``（期间换了提案或审核页已卸载，这一趟作废）/
   *   ``rejected``（服务端明确拒绝）/ ``unknown``（结果不明，正在核实）。
   */
  async function confirm(password) {
    if (!alive) return { ok: false, reason: 'retargeted' }
    if (!proposal.value) return { ok: false, reason: 'missing' }
    // 重复提交在这里拦住：结果不明时**只查不重发**，不能靠按钮禁用来保证。
    if (busy.value || verifying.value) return { ok: false, reason: 'busy' }
    if (terminal.value) return { ok: false, reason: 'terminal' }
    // 本页讲不清楚的动作一律不确认。
    if (unknownAction.value) return { ok: false, reason: 'unknown-action' }
    if (requiresPassword.value && !String(password || '').trim()) {
      return { ok: false, reason: 'password' }
    }
    const gen = generation
    // 这一趟从开始到结束都钉在**这一张**提案上；期间换目标就整趟作废。
    const book = target.bookId
    const pid = target.proposalId
    snapshotSeq += 1
    busy.value = true
    try {
      // 先记下人看过的那份摘要，再去服务端取**此刻**的权威状态 ——
      // 顺序反了就成了「拿刷新后的摘要当人看过的」。
      // 这一趟**不写回页面**：摘要不一样时页面必须停在人看过的那一份上。
      const reviewedDigest = proposal.value.preview_digest
      let fresh
      try {
        fresh = await api.getProposal(book, pid, { silent: true })
      } catch {
        if (!alive || gen !== generation) return { ok: false, reason: 'retargeted' }
        // **没拿到快照 = 状态没核实到**。别按「有没有 response」分流：
        // 404 / 403 / 5xx 都是**读不到**，不是「服务端给了权威答复」——
        // 只有 200 且是提案本身才算答复。读不到就摆「重新加载」的路，
        // 别让人去点一个根本没出现的按钮。
        stateUnknown.value = true
        return { ok: false, reason: 'stale' }
      }
      if (!alive || gen !== generation) return { ok: false, reason: 'retargeted' }
      if (!fresh || typeof fresh !== 'object') {
        staleDetected.value = true
        return { ok: false, reason: 'stale' }
      }
      if (String(fresh.status || '').toUpperCase() === 'APPLIED') {
        // 权威状态已经是「已执行」（上一趟其实成功了 / 别人先确认了）。
        // 这不是 stale —— 说「什么都没保存」是错的。
        applyProposal(fresh)
        staleDetected.value = false
        notifyBookChanged(book, 'mcp-proposal')
        return { ok: true, recovered: true }
      }
      if (fresh.preview_digest !== reviewedDigest) {
        staleDetected.value = true
        return { ok: false, reason: 'stale' }
      }
      if (!fresh.can_confirm) {
        // 摘要没变、只是不可执行了（被驳回/过期/权限被撤）：这是权威状态，照实显示。
        applyProposal(fresh)
        return { ok: false, reason: 'stale' }
      }
      try {
        const payload = { preview_digest: fresh.preview_digest }
        // **免密码的动作不带 password 字段**：复核与否是服务端提案行上冻结
        // 的策略，客户端塞一个空串不该把它变成一次密码校验。
        if (String(password || '')) payload.password = password
        const response = await api.confirmProposal(book, pid, payload)
        if (!alive || gen !== generation) {
          // 请求已经成功落到发起账套：即使视图回执要丢弃，别的标签页也得作废缓存。
          notifyBookChanged(book, 'mcp-proposal')
          return { ok: false, reason: 'retargeted' }
        }
        await applyConfirmResponse(response, gen)
        // 换过目标时 applyConfirmResponse 会丢弃回执；只认代数，避免把「回执形状陌生
        // + 重读取不到」误判成换目标。写入已成功，照发起账套发通知（不是新账套）。
        if (!alive || gen !== generation) {
          notifyBookChanged(book, 'mcp-proposal')
          return { ok: false, reason: 'retargeted' }
        }
        // 通知的是**这一趟**操作的账套；换过目标后不能拿初始 bookId 去通知。
        notifyBookChanged(book, 'mcp-proposal')
        return { ok: true }
      } catch (error) {
        if (!alive || gen !== generation) return { ok: false, reason: 'retargeted' }
        if (error?.response) {
          // 服务端明确拒绝（摘要旧了、已被别人处理、密码不对……）：
          // 把权威状态拉回来，按钮跟着变。
          await refreshQuietly()
          if (!alive || gen !== generation) return { ok: false, reason: 'retargeted' }
          return { ok: false, reason: 'rejected', error }
        }
        // **没有响应 = 结果不明**：可能已经执行成功，也可能没有。
        // 不重发、不换幂等键，只查权威状态（且只查**这一张**）。
        verifying.value = true
        const outcome = await recoverUnknown({ gen, book, proposalId: pid })
        if (outcome.discarded) return { ok: false, reason: 'retargeted' }
        if (outcome.recovered) return { ok: true, recovered: true }
        if (outcome.status) return { ok: false, reason: 'not-applied', status: outcome.status }
        return { ok: false, reason: 'unknown' }
      }
    } finally {
      // 旧目标的 finally 不能清掉新目标正在提交的 busy。
      if (alive && gen === generation) busy.value = false
    }
  }

  /**
   * 结果不明后的核实：短轮询几次详情。
   *
   * **返回「保存成功了吗」，而不是「有没有到终态」** —— 已驳回/已失效/已过期
   * 也是终态，但那些终态恰恰意味着**没有保存**。把两者混为一谈，页面就会
   * 在什么都没存的情况下告诉用户「已保存」。
   *
   * 核实永远只问**发起这一趟的那张提案**（gen/book/proposalId 在开始时钉住）；
   * 期间换了目标就丢弃，不能顺手把新目标的页面/忙碌状态改掉。
   *
   * @returns {Promise<{recovered: boolean, status: string, discarded?: boolean}>}
   *   recovered=true → 已保存；status 非空 → 已到终态但没保存（那张提案没成）；
   *   discarded=true → 期间换了目标，这一趟不再作数。
   */
  async function recoverUnknown({
    attempts = recoverAttempts, waitMs = recoverWaitMs, gen, book, proposalId: pid,
  } = {}) {
    for (let i = 0; i < attempts; i += 1) {
      await delay(waitMs)
      if (!alive || gen !== generation) return { recovered: false, status: '', discarded: true }
      try {
        const fresh = await api.getProposal(book, pid, { silent: true })
        if (!alive || gen !== generation) return { recovered: false, status: '', discarded: true }
        if (!fresh || typeof fresh !== 'object') continue
        const applied = applyProposal(fresh)
        staleDetected.value = false
        const status = String(applied?.status || '').toUpperCase()
        if (status === 'APPLIED' || (Array.isArray(applied?.result) && applied.result.length)) {
          verifying.value = false
          // 结果不明之后的真实成功也要让别的标签页作废缓存，不能只在页面里悄悄变绿。
          notifyBookChanged(book, 'mcp-proposal')
          return { recovered: true, status }
        }
        if (TERMINAL_STATUSES.includes(status)) {
          // 到了终态，但**不是已保存** —— 提案没成，账没动。
          verifying.value = false
          return { recovered: false, status }
        }
        // 服务端还停在待审：**不代表失败**（别的标签页可能正在执行），继续核实。
      } catch {
        // 网络还没恢复，下一轮再试
        if (!alive || gen !== generation) return { recovered: false, status: '', discarded: true }
      }
    }
    if (!alive || gen !== generation) return { recovered: false, status: '', discarded: true }
    // 短核实用完了，还是没结论：**放开按钮**。
    //
    // 硬撑着不放，两颗按钮就一直灰着 —— 页面看着像死了，用户除了刷新没别的
    // 办法，而「结果不明」本来就不是「不能操作」。放开是安全的：服务端拿
    // 提案行当幂等边界（``_execute`` 里 ``with_for_update`` +
    // ``populate_existing``，已执行的直接返回**原回执**不再执行业务），
    // 再点一次确认不会把同一张提案落两遍。
    verifying.value = false
    stateUnknown.value = true
    return { recovered: false, status: '' }
  }

  /** 驳回（不改业务数据，只关掉提案）。 */
  async function reject() {
    if (!alive) return { ok: false, reason: 'retargeted' }
    if (!proposal.value) return { ok: false, reason: 'missing' }
    if (busy.value || verifying.value) return { ok: false, reason: 'busy' }
    if (terminal.value) return { ok: false, reason: 'terminal' }
    const gen = generation
    const book = target.bookId
    const pid = target.proposalId
    snapshotSeq += 1
    busy.value = true
    try {
      const digest = proposal.value.preview_digest
      const response = await api.rejectProposal(book, pid, { preview_digest: digest })
      // 提案列表/审核页在同账套的其他标签页里也要跟着变。
      notifyBookChanged(book, 'mcp-proposal')
      if (!alive || gen !== generation) return { ok: false, reason: 'retargeted' }
      await applyConfirmResponse(response, gen)
      if (!alive || gen !== generation) return { ok: false, reason: 'retargeted' }
      return { ok: true }
    } catch (error) {
      if (!alive || gen !== generation) return { ok: false, reason: 'retargeted' }
      await refreshQuietly()
      if (!alive || gen !== generation) return { ok: false, reason: 'retargeted' }
      return { ok: false, reason: 'rejected', error }
    } finally {
      if (alive && gen === generation) busy.value = false
    }
  }

  /**
   * 换一张提案（页内跳到另一张：相似提案列表、重新打开另一条链接）。
   *
   * **必须换目标**：路由参数变了但组件不重建 —— 沿用旧 id 会拿着上一张的
   * 摘要去确认另一张，那是在没人看过的那份预览上落库。
   */
  async function retarget(nextBookId, nextProposalId) {
    if (!alive) return null
    // 先换代：任何在途请求从这里开始作废（包括 A → B → A 回到同一张）。
    generation += 1
    snapshotSeq += 1
    target.bookId = nextBookId
    target.proposalId = nextProposalId
    proposal.value = null
    staleDetected.value = false
    verifying.value = false
    busy.value = false
    // 「没核实到」是**上一张**提案的事，别带到新目标上去。
    stateUnknown.value = false
    // 脏路由/无效参数：只清页面，不发请求，轮询也会被 targetIsValid 拦住。
    if (!targetIsValid()) return null
    return load()
  }

  /** 切回前台 / 每 30 秒：重验一次状态。只订阅、不重挂页面。 */
  function start() {
    if (!alive) return
    stop()
    focusHandler = () => {
      if (!alive) return
      now.value = Date.now()
      void refreshQuietly()
    }
    visibilityHandler = () => {
      if (typeof document === 'undefined' || !document.hidden) focusHandler()
    }
    if (typeof window !== 'undefined' && window.addEventListener) {
      window.addEventListener('focus', focusHandler)
    }
    if (typeof document !== 'undefined' && document.addEventListener) {
      document.addEventListener('visibilitychange', visibilityHandler)
    }
    timer = setInterval(() => {
      if (!alive) return
      now.value = Date.now()
      if (typeof document !== 'undefined' && document.hidden) return
      if (terminal.value) return
      void refreshQuietly()
    }, pollMs)
    // Node 里的定时器会把进程钉住；浏览器没有这个方法。
    timer?.unref?.()
  }

  function stop() {
    snapshotSeq += 1
    if (timer) clearInterval(timer)
    timer = null
    if (focusHandler && typeof window !== 'undefined' && window.removeEventListener) {
      window.removeEventListener('focus', focusHandler)
    }
    if (visibilityHandler && typeof document !== 'undefined' && document.removeEventListener) {
      document.removeEventListener('visibilitychange', visibilityHandler)
    }
    focusHandler = null
    visibilityHandler = null
  }

  /**
   * 页面卸载：停掉轮询，并让所有在途确认、驳回与核实循环整趟作废。
   *
   * 与 stop() 分开：stop() 只是暂停轮询，之后仍可 start()；
   * 一旦离开页面，旧实例就不该再发写请求或改写自己的状态。
   */
  function dispose() {
    if (!alive) return
    alive = false
    generation += 1
    stop()
  }

  return {
    proposal,
    loading,
    loadError,
    busy,
    verifying,
    staleDetected,
    stateUnknown,
    now,
    status,
    terminal,
    expired,
    remainingMs,
    canConfirm,
    requiresPassword,
    unknownAction,
    load,
    confirm,
    reject,
    refresh,
    retarget,
    start,
    stop,
    dispose,
  }
}
