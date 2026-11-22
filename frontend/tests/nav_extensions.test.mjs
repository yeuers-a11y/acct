/**
 * 共享卡对账与周期记账归在「拓展功能」下（2026-11-22 用户提的：不能放进
 * 「凭证处理」），并且**没被授权的用户整格看不见**。
 *
 * 这两条钉住的是同一件事的两头：侧栏的归类（人找得到它），
 * 与逐个授权的过滤（没点名的人不该看见一个点进去就报错的入口）。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { source } from './src_support.mjs'

const { NAV, visibleNav } = await source('/src/router/nav.js')

test('共享卡对账与周期记账都在「拓展功能」里，不在「凭证处理」里', () => {
  const ext = NAV.find((m) => m.key === 'extensions')
  assert.ok(ext, '没有「拓展功能」模块')
  assert.equal(ext.title, '拓展功能')
  assert.deepEqual(ext.items.map((i) => i.name), ['sharedcard', 'periodic'])

  const voucher = NAV.find((m) => m.key === 'voucher')
  const names = voucher.items.map((i) => i.name)
  assert.ok(!names.includes('sharedcard'), '共享卡对账还挂在「凭证处理」里')
  assert.ok(!names.includes('periodic'), '周期记账还挂在「凭证处理」里')
})

test('没授权的用户看不到「拓展功能」这一格', () => {
  assert.ok(!visibleNav(false, {}).some((m) => m.key === 'extensions'),
    '没有授权的人侧栏里还摆着「拓展功能」')
})

test('授权哪一项就只摆哪一项', () => {
  const ext = visibleNav(false, { sharedcard: true }).find((m) => m.key === 'extensions')
  assert.ok(ext, '有共享卡授权却看不到「拓展功能」')
  assert.deepEqual(ext.items.map((i) => i.name), ['sharedcard'])
})

test('授权改完会通知侧栏重取（否则看起来像没保存）', () => {
  const layout = fs.readFileSync(new URL('../src/layouts/MainLayout.vue', import.meta.url), 'utf8')
  const admin = fs.readFileSync(new URL('../src/views/system/UserAdmin.vue', import.meta.url), 'utf8')
  assert.ok(layout.includes('GRANTS_CHANGED_EVENT'), '侧栏没有监听授权变更事件')
  assert.ok(admin.includes('notifyGrantsChanged'), '用户与授权页改完没有发事件')
})
