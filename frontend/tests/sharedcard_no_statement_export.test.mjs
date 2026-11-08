/**
 * 共享卡：**没有对账单的卡**也能导出账面明细账（2.5.0）。
 *
 * 这条路以前**到不了**：导出按钮只长在工作区里，而工作区在没有对账单时
 * 后端返回 ``{"empty": true}``，整个工作台不渲染 —— 用户被卡在上传对账单
 * 那一步。现在「成员账套」那一页自己就能选期间导出。
 *
 * **为什么不用浏览器**：这里要验的是「按钮在不在、点下去调的是哪个接口、
 * 传的是哪几个月」—— 用一个够用的 host 替身（h / ref / onMounted / api）
 * 把渲染树走一遍就够，跑得快，也不给 CI 加浏览器依赖。
 *
 * 跑的是**构建产物**（plugins/com.cwq.sharedcard/frontend/index.js）：
 * 那才是宿主真正加载的文件。
 */
import { existsSync } from 'node:fs'
import { test } from 'node:test'
import assert from 'node:assert/strict'

const PLUGIN_ENTRY = new URL('../../plugins/com.cwq.sharedcard/frontend/index.js', import.meta.url)
if (!existsSync(PLUGIN_ENTRY)) {
  throw new Error('共享卡插件源码不在仓库里：plugins/com.cwq.sharedcard 受 git 追踪，'
    + '缺失说明 .gitignore 或工作区出了问题')
}
const plugin = await import(PLUGIN_ENTRY.href)

/** 树里一个节点的全文（把子节点里的字符串都收上来）。 */
function textOf(node) {
  if (node === null || node === undefined || node === false) return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(textOf).join('')
  return textOf(node.children)
}

/** 铺平渲染树。 */
function flatten(node, out = []) {
  if (node === null || node === undefined || node === false) return out
  if (Array.isArray(node)) {
    node.forEach(item => flatten(item, out))
    return out
  }
  if (typeof node === 'string' || typeof node === 'number') return out
  out.push(node)
  flatten(node.children, out)
  return out
}

/** 找第一个满足条件的节点。 */
function find(node, predicate) {
  return flatten(node).find(predicate) || null
}

/** 找全部满足条件的节点。 */
function findAll(node, predicate) {
  return flatten(node).filter(predicate)
}

/**
 * 一个够用的 host 替身：管理屏只用 h / ref / onMounted / api。
 */
function fakeHost(api) {
  const mounted = []
  return {
    h: (type, props, children) => ({
      type,
      props: props || {},
      children: children === undefined ? null : children,
    }),
    ref: value => ({ value }),
    onMounted: fn => mounted.push(fn),
    onUnmounted: () => {},
    api,
    mounted,
  }
}

const CARD = {
  id: 1,
  name: '测试卡',
  bank_name: '测试银行',
  account_no: '0411',
  currency: 'CNY',
  cash_prefixes: ['1001', '1002'],
  status: 'ACTIVE',
  owner_user_id: 7,
  // **各成员账套自己的会计期间** —— 没有对账单，月份从这儿来。
  ledger_months: ['2026-08', '2026-09'],
  members: [
    { id: 11, book_id: 12, book_name: '甲账套', subject_code: '100203', subject_name: '银行存款-基本户', enabled: true },
  ],
  statements: [],
}

/** 渲染树 → 找到某个按钮（按文字）。 */
function button(tree, label) {
  const node = find(tree, item => item.type === 'button' && textOf(item) === label)
  assert.ok(node, `界面上没有「${label}」这颗按钮`)
  return node
}

/** 渲染树 → 某个工具条里的下拉（按所在容器的 class 认领）。 */
function selectIn(tree, containerClass) {
  const panel = find(tree, item => String(item.props.class || '').includes(containerClass))
  assert.ok(panel, `界面上没有 ${containerClass} 那一块`)
  const node = find(panel, item => item.type === 'select')
  assert.ok(node, `${containerClass} 里没有期间下拉`)
  return node
}

/** 让异步的事走完（导出会连续 await 几次）。 */
const settle = async () => {
  for (let index = 0; index < 5; index += 1) {
    await new Promise(resolve => setTimeout(resolve, 0))
  }
}

test('没有对账单的卡：成员账套页能直接导出账面明细账', async () => {
  const calls = []
  const api = {
    get: (url, params) => {
      calls.push({ url, params })
      if (url === '/catalog') {
        return Promise.resolve({ books: [{ id: 12, name: '甲账套', can_write: true, year: 2026,
          subjects: [{ code: '100203', name: '银行存款-基本户', level: 3, is_leaf: true, active: true, root_code: '1002' }] }] })
      }
      if (url === '/cards') return Promise.resolve({ cards: [{ ...CARD, summary: {} }] })
      if (url === '/cards/1') return Promise.resolve(CARD)
      if (url === '/cards/1/statements') return Promise.resolve({ statements: [] })
      if (url === '/cards/1/workspace') return Promise.resolve({ empty: true })
      if (url === '/cards/1/ledger-export') {
        return Promise.resolve({ filename: '测试卡_账面明细账_2026-09.xlsx', content_base64: 'eA==' })
      }
      throw new Error('没想到会调这个接口：' + url)
    },
    post: () => Promise.reject(new Error('这条路上不该有写操作')),
  }

  const host = fakeHost(api)
  const component = plugin.default(host)
  const render = component.setup()
  await host.mounted[0]()

  // 点开那张卡 —— 它**没有对账单**。
  let tree = render()
  const card = find(tree, item => item.props.onClick && textOf(item).includes('测试卡'))
  assert.ok(card, '卡列表里找不到那张卡')
  await card.props.onClick()
  tree = render()

  // 工作区给的是「没有银行流水」的空态 —— 它得把人送去登记成员，而不是上传对账单。
  const workspace = find(tree, item => item.props.onManage)
  assert.ok(workspace, '工作区没挂上')
  // **空态自己渲染一遍**（这里替身不会真挂载组件，所以手动调它的 setup）。
  // 工作区用的是**同一个 host**（模块加载时就绑好了），所以它的 onMounted
  // 也排在 host.mounted 里。
  const workspaceSetup = workspace.type.setup({
    cardId: 1,
    onManage: workspace.props.onManage,
  })
  await host.mounted[host.mounted.length - 1]()
  const emptyTree = workspaceSetup()
  assert.match(textOf(emptyTree), /还没有银行流水/)
  // **两颗按钮**：登记成员账套 / 导入对账单 —— 原来只有一颗「导入原件 / 登记成员」，
  // 实际只会把人送去上传对账单。
  const register = button(emptyTree, '登记成员账套')
  assert.ok(button(emptyTree, '导入对账单'), '导入对账单那颗按钮不见了')
  // 点「登记成员账套」→ 进「成员账套」那一屏，**不用先传对账单**。
  register.props.onClick()
  tree = render()
  assert.match(textOf(tree), /成员账套/)

  // 这一屏上必须有「导出账面明细账」—— 它不依赖对账单。
  button(tree, '导出账面明细账').props.onClick()
  tree = render()

  // 期间下拉里的月份来自**账套自己的期间表**（不是对账单）。
  const start = selectIn(tree, 'sc-toolbar-inset')
  const options = findAll(start.children, item => item.type === 'option')
  assert.deepEqual(options.map(item => item.props.value), ['', '2026-08', '2026-09'])

  const panel = find(tree, item => String(item.props.class || '').includes('sc-toolbar-inset'))
  const selects = findAll(panel, item => item.type === 'select')
  assert.equal(selects.length, 2, '起止两个期间下拉')
  selects[0].props.onChange({ target: { value: '2026-08' } })
  selects[1].props.onChange({ target: { value: '2026-09' } })
  tree = render()

  // 导出：调的是卡级的账面明细账接口，月份就是选的那几个月。
  const previousDocument = globalThis.document
  const previousCreate = globalThis.URL.createObjectURL
  const previousRevoke = globalThis.URL.revokeObjectURL
  globalThis.document = {
    createElement: () => ({ click() {}, remove() {} }),
    body: { appendChild() {} },
  }
  globalThis.URL.createObjectURL = () => 'blob:mock'
  globalThis.URL.revokeObjectURL = () => {}
  try {
    button(tree, '导出').props.onClick()
    await settle()
  } finally {
    globalThis.document = previousDocument
    globalThis.URL.createObjectURL = previousCreate
    globalThis.URL.revokeObjectURL = previousRevoke
  }

  const exported = calls.find(item => item.url === '/cards/1/ledger-export')
  assert.ok(exported, '没有调用账面明细账导出接口')
  assert.deepEqual(exported.params, { months: '2026-08,2026-09' })
})
