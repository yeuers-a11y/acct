/**
 * 「AI 直接执行」这条新路径的前端表现。
 *
 * 钉住两件事：
 *   1. 状态标签把「AI 直接执行」与「本人确认后保存」分开 —— 两者都是
 *      APPLIED，说成同一句「已保存」会让人以为自己也确认过；
 *   2. 审核页上直接执行的那一份**没有人确认过**，不能说「按你确认的」。
 *
 * 与 mcp_review_actions.test.mjs 同一套零依赖做法：vite ssrLoadModule
 * 加载真实源码。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true }, appType: 'custom', logLevel: 'error',
  optimizeDeps: { noDiscovery: true },
})
const { proposalStatusText } =
  await vite.ssrLoadModule('/src/utils/proposalStatus.js')
const { actionSummary, plainActions, ACTION_LABELS } =
  await vite.ssrLoadModule('/src/utils/proposalActions.js')

const read = (p) => fs.readFileSync(new URL(p, import.meta.url), 'utf8')
const VIEW = read('../src/views/McpReviewView.vue')

test('直接执行的状态标签与本人确认后保存不是同一句', () => {
  assert.equal(proposalStatusText('APPLIED', true), 'AI 已直接执行')
  assert.equal(proposalStatusText('APPLIED', false), '已保存')
  assert.equal(proposalStatusText('PENDING', true), '等你确认')
  assert.equal(proposalStatusText('PENDING', false), '等你确认')
})

test('审核页不把直接执行说成「按你确认的保存好了」', () => {
  assert.match(VIEW, /executed_directly/, '审核页没有区分「AI 直接执行」')
  assert.match(VIEW, /AI 已直接执行并保存好了/)
})

test('执行完的标题是过去式，不是「要…」', () => {
  const ops = [{
    action: 'carry_forward_profit',
    before: { period: '2026-11' },
    after: { period: '2026-11' },
  }]
  const waiting = actionSummary({ status: 'PENDING', operations: ops })
  const done = actionSummary({ status: 'APPLIED', operations: ops })
  assert.match(waiting.title, /要结转/, '待审时仍应是「要…」')
  assert.match(done.title, /已经结转了/, `执行完还是「${done.title}」`)
  assert.doesNotMatch(done.title, /要结转/)
})

test('执行完后右栏不再写「确认后…」', () => {
  // 同一张对照表，待审时右栏是「确认后」，执行完了就该是「现在」。
  // 两栏标题已经是「原来 / 已保存」，格子里的「确认后」会跟它打架。
  const ops = [{
    action: 'post_vouchers',
    before: {
      vouchers: [{
        voucher_no: '记-1', voucher_date: '2026-11-20',
        total_debit: '10.00', status: 'UNPOSTED', will_change: true,
      }],
    },
    after: { changed_ids: [1], target_status: 'POSTED' },
  }]
  const waiting = plainActions({ status: 'PENDING', operations: ops })[0]
  const done = plainActions({ status: 'APPLIED', operations: ops })[0]
  assert.match(waiting.rows[0].right.text, /确认后：已记账/)
  assert.match(done.rows[0].right.text, /现在：已记账/)
  assert.doesNotMatch(done.rows[0].right.text, /确认后/)
})

test('列表里反结账与结账不是同一句话', () => {
  // 一族里有两个方向相反的动作 —— 只说族的话，「反结账」会被写成「期间结账」。
  assert.notEqual(ACTION_LABELS.close_period, ACTION_LABELS.unclose_period)
  assert.notEqual(ACTION_LABELS.post_vouchers, ACTION_LABELS.unpost_vouchers)
})

await vite.close()
