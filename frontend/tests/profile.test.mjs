/**
 * 个人资料页与“外部拓展”页的前端一半。
 *
 * 这一页的门面很短，但**每一处都有个具体的错法**，所以逐条钉住：
 *
 *   1. **入口在账号菜单里**，不在侧栏 —— 它不属于任何一个模块。放在侧栏里
 *      会让「这一页属于哪个模块」变得说不清。
 *   2. **标签页刷新一次之后还在**。标签的 key 是从菜单派生的，而这一页
 *      不在菜单里 —— 不单独登记的话，F5 之后标签就没了（页面还开着，
 *      「关掉这一页」的把手没了）。
 *   3. **改完密码必须清本地会话并回登录页**：服务端把该账号所有在用令牌
 *      都作废了（含这一次），留着令牌不管的话，下一个请求撞 401 才会
 *      被动发现 —— 那时人已经站在登录页上，却不知道自己为什么被踢出去。
 *   4. **改完姓名要写回 store**：顶栏那个名字是 store 里的副本，不写回
 *      就是「明明改了，界面没动」。
 *   5. **MCP 密钥独立成“外部拓展”页**，并从账号菜单进入；明文必须显示出来：
 *      它只在签发那一次响应里回来，之后
 *      谁也拿不回来 —— 只弹一句「生成成功」等于生成了一枚谁也用不了的密钥。
 *
 * 判定逻辑尽量跑**真实源码**（vite 的 ssrLoadModule），不复制逻辑 ——
 * 复制出来的等价物错了测试照样是绿的。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createPinia, setActivePinia } from 'pinia'
import { source, storage } from './src_support.mjs'

storage()
const TABS_KEY = 'cwq_tabs'
const setUser = (id) => localStorage.setItem('cwq_user', JSON.stringify({ id, username: `u${id}` }))

const { useTabsStore } = await source('/src/stores/tabs.js')

const read = (p) => fs.readFileSync(new URL(p, import.meta.url), 'utf8')
const ROUTER = read('../src/router/index.js')
const LAYOUT = read('../src/layouts/MainLayout.vue')
const VIEW = read('../src/views/ProfileView.vue')
const EXT_VIEW = read('../src/views/ExternalExtensionsView.vue')
const API = read('../src/api/auth.js')
const MCP_API = read('../src/api/mcp.js')

/**
 * 去掉注释，只留**会被渲染/执行**的那部分。
 *
 * 这一页的注释密度很高（到处在解释「为什么」），而断言「界面上没有某个词」
 * 时必须先剥掉注释 —— 注释里写着「管理面那个『吊销』」不等于界面上有它。
 * 不剥的话，下面那条断言会被**自己写的说明**绊倒。
 */
const stripComments = (src) => src
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/^\s*\/\/.*$/gm, '')

/** 界面上的字（剥掉注释）与接口层的字。 */
const EXT_SHOWN = stripComments(EXT_VIEW)
const MCP_CODE = stripComments(MCP_API)

/** 重新载入页面：新建一个 pinia，store 才会真去读一次存储 */
const reload = () => { setActivePinia(createPinia()); return useTabsStore() }

test('路由存在，标题是「个人资料」', () => {
  assert.match(ROUTER, /name: 'profile'/, '没有 /profile 这条路由')
  assert.match(ROUTER, /path: 'profile'[^\n]*meta: \{ title: '个人资料' \}/,
    '个人资料页的标题不是「个人资料」—— 标签栏上会写着别的东西')
})

test('个人资料页不要求有账套（管理员自己未必有账套）', () => {
  const line = ROUTER.match(/name: 'profile'[^\n]*/)[0]
  assert.doesNotMatch(line, /requiresBook/,
    '标了 requiresBook —— 没有账套的人（包括管理员）就进不去这一页')
})

test('个人资料页不要求管理员（人人可改自己的）', () => {
  const line = ROUTER.match(/name: 'profile'[^\n]*/)[0]
  assert.doesNotMatch(line, /adminOnly/,
    '标了 adminOnly —— 普通用户改不了自己的名字，这页就白做了')
})

test('账号菜单按「个人资料 / 外部拓展 / 退出登录」排列', () => {
  assert.match(LAYOUT, /<el-dropdown-item command="profile">个人资料<\/el-dropdown-item>/,
    '账号菜单里没有「个人资料」这一项')
  assert.match(LAYOUT, /<el-dropdown-item command="external-extensions">外部拓展<\/el-dropdown-item>/,
    '账号菜单里没有「外部拓展」这一项')
  const profileAt = LAYOUT.indexOf('command="profile"')
  const extAt = LAYOUT.indexOf('command="external-extensions"')
  const logoutAt = LAYOUT.indexOf('command="logout"')
  assert.ok(profileAt > 0 && extAt > profileAt && logoutAt > extAt,
    '账号菜单顺序不对 —— 外部拓展应紧接在个人资料下面')
})

test('点账号菜单的「个人资料」是跳到 profile 路由，不是手写路径', () => {
  assert.match(LAYOUT, /router\.push\(\{ name: 'profile' \}\)/,
    '跳的不是路由名 —— 路由改名时这里会变成 404')
})

test('点账号菜单的「外部拓展」是跳到 external-extensions 路由', () => {
  assert.match(LAYOUT, /router\.push\(\{ name: 'external-extensions' \}\)/,
    '外部拓展没有走命名路由')
})

test('个人资料页不在侧栏里（它不属于任何一个模块）', () => {
  const nav = read('../src/router/nav.js')
  assert.doesNotMatch(nav, /name: 'profile'/,
    '「个人资料」进了菜单 —— 它会挤掉一个侧栏位置，而它本来就不属于任何模块')
})

test('开一个个人资料标签，刷新一次之后它还在', () => {
  localStorage.removeItem(TABS_KEY)
  setUser(7)
  setActivePinia(createPinia())
  const s = useTabsStore()
  // 路由对象照真实的样子给：**带 meta**。标签标题是从路由 meta 借的
  // （``this.titles[key] || route.meta?.title``）—— 这一页不在菜单里，
  // titles 里没有它，标题只能从 meta 借。
  s.open({ name: 'profile', path: '/profile', fullPath: '/profile',
           meta: { title: '个人资料' } })
  assert.equal(s.opened.length, 1)
  assert.equal(s.opened[0].title, '个人资料', '标签标题没借到 —— 标签栏上会写着 profile')

  // 重新载入（换 pinia = 重新读一次 localStorage）
  const again = reload()
  assert.equal(again.opened.length, 1,
    '刷新之后个人资料的标签没了 —— 页面还开着，但「关掉这一页」的把手没了')
  assert.equal(again.opened[0].key, 'profile')
  assert.equal(again.opened[0].title, '个人资料',
    '刷新之后标签标题空了 —— 标题是从路由 meta 借的，借不到就只剩 key')
})

test('开一个外部拓展标签，刷新一次之后它还在', () => {
  localStorage.removeItem(TABS_KEY)
  setUser(7)
  setActivePinia(createPinia())
  const s = useTabsStore()
  s.open({ name: 'external-extensions', path: '/external-extensions',
           fullPath: '/external-extensions', meta: { title: '外部拓展' } })

  const again = reload()
  assert.equal(again.opened.length, 1,
    '刷新之后外部拓展的标签没了 —— 页面还开着，但「关掉这一页」的把手没了')
  assert.equal(again.opened[0].key, 'external-extensions')
  assert.equal(again.opened[0].title, '外部拓展')
})

test('菜单里没有的 key 仍然会被丢掉（这条别被 EXTRA_KEYS 带歪）', () => {
  localStorage.removeItem(TABS_KEY)
  setUser(7)
  setActivePinia(createPinia())
  const s = useTabsStore()
  s.open({ name: 'profile', path: '/profile', fullPath: '/profile',
           meta: { title: '个人资料' } })
  s.open({ name: '早就不存在的页面', path: '/nope', fullPath: '/nope' })
  const again = reload()
  assert.equal(again.opened.length, 1, '认不出的 key 没有被丢掉 —— 菜单改名的标签会赖着不走')
  assert.equal(again.opened[0].key, 'profile')
})

test('这一页不摆说明条（页头、字段提示、底部提示一律没有）', () => {
  // 用户 2026-10-23 定的口径：这一页开着就只该看见两张卡片。
  //
  // **为什么值得钉住**：说明条是最容易「又加回来」的东西 —— 下一个维护者
  // 觉得「这里应该说清楚」，就顺手加一句；加着加着，页面就被说明淹了。
  // 断言写在这里，才有人在想加之前先看见它。
  assert.doesNotMatch(VIEW, /class="muted form-hint"/,
    '字段下面又有提示条了 —— 要说的就做进 placeholder，或者在动作发生的那一刻说')
  assert.doesNotMatch(VIEW, /<el-alert/,
    '底部又有说明条了 —— 常驻的说明只会变成背景噪音')
  assert.doesNotMatch(VIEW, /class="page-head"/,
    '又摆起页头与那句说明了 —— 卡片自带标题，页面叫什么标签栏上已经写着')
  assert.doesNotMatch(VIEW, /class="hint"/,
    '卡片页眉又有提示了 —— 卡片自己带着标题就够')
})

test('改姓名调的是 PATCH /auth/me', () => {
  assert.match(API, /http\.patch\('\/auth\/me'/,
    '改姓名走的不是 PATCH /auth/me')
  assert.match(VIEW, /updateProfile\(\{ real_name: name \}\)/,
    '页面没有把姓名发给后端')
})

test('改密码调的是 POST /auth/me/password，且带上了当前密码', () => {
  assert.match(API, /http\.post\('\/auth\/me\/password'/, '改密码走的接口不对')
  assert.match(VIEW, /const currentPassword = pwd\.current_password/,
    '当前密码没有在点击时固定')
  assert.match(VIEW, /current_password: currentPassword/,
    '当前密码没发过去 —— 服务端验的就是它')
  assert.match(VIEW, /const newPassword = pwd\.new_password/, '新密码没有在点击时固定')
  assert.match(VIEW, /new_password: newPassword/, '新密码没发过去')
})

test('改完密码要清本地会话并回登录页', () => {
  assert.match(VIEW, /store\.logout\(\{ remote: false \}\)/,
    '改完密码没有清本地令牌 —— 令牌已经作废了，留着只会让人撞 401')
  assert.match(VIEW, /router\.push\('\/login'\)/, '改完密码没有回登录页')
})

test('改完密码**不**再发一条登出留痕（令牌已作废，那条只会 401）', () => {
  assert.doesNotMatch(VIEW, /authApi\.logout\(/,
    '发了一条登出留痕 —— 令牌此刻已经作废，那条请求注定失败')
})

test('改完姓名要写回 store（顶栏那个名字就是它）', () => {
  assert.match(VIEW, /store\.applyProfile\(/,
    '改完姓名没写回 store —— 顶栏要等下一次刷新才变，而人刚刚才改的')
  const session = read('../src/stores/session.js')
  assert.match(session, /applyProfile\(data\)/, 'store 里没有 applyProfile 这个动作')
  assert.match(session, /localStorage\.setItem\('cwq_user'/,
    'applyProfile 没有写回 localStorage —— 刷新之后名字又变回去了')
})

// --------------------------------------------------------------------- 外部拓展

console.log('== 外部拓展：MCP 密钥独立成页 ==')

test('有独立的「外部拓展」路由，且不依赖账套或管理员身份', () => {
  assert.match(ROUTER, /name: 'external-extensions'/,
    '没有外部拓展路由')
  assert.match(ROUTER, /path: 'external-extensions'[^\n]*meta: \{ title: '外部拓展' \}/,
    '外部拓展页的标签标题不对')
  const line = ROUTER.match(/name: 'external-extensions'[^\n]*/)[0]
  assert.doesNotMatch(line, /requiresBook/,
    '外部拓展不应要求账套')
  assert.doesNotMatch(line, /adminOnly/,
    '外部拓展应对每个登录用户开放')
})

test('个人资料页不再包含 MCP 密钥', () => {
  assert.doesNotMatch(VIEW, /MCP 密钥/,
    'MCP 密钥还留在个人资料页')
  assert.doesNotMatch(VIEW, /mcpApi/,
    '个人资料页还在调用 MCP 接口')
})

test('个人资料使用紧凑的设置行布局', () => {
  assert.match(VIEW, /class="settings-card"/,
    '个人资料没有统一设置卡')
  assert.match(VIEW, /class="settings-row"/,
    '个人资料没有设置行布局')
  assert.match(VIEW, /\.profile-page \{ max-width: 760px;/,
    '个人资料页仍被横向拉散')
})

test('外部拓展页有生成入口和自己的列表', () => {
  assert.match(EXT_VIEW, /<h2 class="page-title">外部拓展<\/h2>/,
    '外部拓展页没有标题')
  assert.match(EXT_VIEW, /生成密钥/,
    '没有生成密钥的入口')
  assert.match(EXT_VIEW, /mcpApi\.listMyTokens\(\)/,
    '页面没有去拉自己的密钥列表')
})

test('列自己的密钥走 GET /mcp-tokens', () => {
  assert.match(MCP_API, /http\.get\('\/mcp-tokens'/,
    '列表走的不是 GET /mcp-tokens')
})

test('生成走 POST /mcp-tokens，而且必须带上当前密码', () => {
  assert.match(MCP_API, /http\.post\('\/mcp-tokens'/, '生成走的接口不对')
  assert.match(EXT_VIEW, /current_password: mcpForm\.current_password/,
    '当前密码没发过去 —— 服务端验的就是它')
  assert.doesNotMatch(EXT_VIEW, /placeholder="例如：Claude Desktop/,
    '生成弹窗的用途输入框还留着占位提示')
  assert.doesNotMatch(EXT_VIEW, /placeholder="生成一枚永久密钥/,
    '生成弹窗的当前密码输入框还留着占位提示')
})

test('请求里没有「改谁」这个字段 —— 目标永远是本人', () => {
  assert.doesNotMatch(MCP_API, /user_id/,
    '接口里出现了 user_id —— 这一路只该动本人名下的密钥')
  assert.doesNotMatch(EXT_VIEW, /user_id/,
    '页面往上传了 user_id —— 同上')
})

test('明文必须显示出来 —— 只弹一句「生成成功」等于白生成', () => {
  assert.match(EXT_VIEW, /plainToken\.value = data\.token/,
    '返回的明文没有被显示出来 —— 这一枚密钥谁也用不了')
  assert.match(EXT_VIEW, /plainVisible\.value = true/,
    '没有把明文弹出来')
  assert.match(EXT_VIEW, /plain-token|plain-input/,
    '明文那一块没有专门的展示位')
})

test('删除一枚走 DELETE /mcp-tokens/{id}，页面不再提供全部删除', () => {
  assert.match(MCP_API, /http\.delete\(`\/mcp-tokens\/\$\{id\}`\)/,
    '删除一枚走的接口不对')
  assert.match(EXT_VIEW, /const tokenId = row\.id/)
  assert.match(EXT_VIEW, /mcpApi\.deleteMyToken\(tokenId\)/,
    '页面没有按 id 删除')
  assert.doesNotMatch(EXT_VIEW, /全部删除/,
    '外部拓展页还留着「全部删除」入口')
  assert.doesNotMatch(MCP_API, /deleteAllMyTokens/,
    '前端还留着无人使用的全部删除接口')
})

test('界面上用的是「删除」，不是「吊销」', () => {
  assert.match(EXT_SHOWN, />删除</, '没有「删除」这个动作')
  assert.doesNotMatch(EXT_SHOWN, /吊销/, '界面上还在说「吊销」')
  assert.doesNotMatch(MCP_CODE, /吊销/, '接口层还在说「吊销」')
  assert.doesNotMatch(MCP_CODE, /revoke/i,
    '接口名里还有 revoke —— 本人这一侧的两个动词都是 delete')
})

test('删除前必须先问一句（删错了就是当场断线，而且找不回来）', () => {
  assert.match(EXT_VIEW, /ElMessageBox\.confirm\(/,
    '删除没有确认框 —— 密钥永不过期，删错了当场断线')
})

test('密钥列表不显示「状态」和「可读账套」两列', () => {
  assert.doesNotMatch(EXT_VIEW, /label="状态"/,
    '「状态」列还在')
  assert.doesNotMatch(EXT_VIEW, /label="可读账套"/,
    '「可读账套」列还在')
  assert.doesNotMatch(EXT_VIEW, /row\.books\.length/,
    '页面还在渲染可读账套数量')
})

test('「最后使用」列占住剩余宽度，并且时间不换行', () => {
  assert.match(EXT_VIEW, /label="用途" width="180"/,
    '「用途」仍是自适应大列 —— 最后使用没有足够空间')
  assert.match(EXT_VIEW, /label="最后使用" min-width="260"/,
    '「最后使用」没有占住剩余宽度')
  assert.match(EXT_VIEW, /class="time-cell"/,
    '最后使用时间没有单独标记，无法保证单行显示')
  assert.match(EXT_VIEW, /\.time-cell \{ white-space: nowrap; \}/,
    '最后使用时间仍允许换行')
})

test('生成密钥后可一键复制 agent 配置提示词', () => {
  assert.match(EXT_VIEW, /const agentPrompt = ref\(''\)/,
    '没有保存 agent 配置提示词')
  assert.match(EXT_VIEW, /agentPrompt\.value = configurePrompt\(data\.token\)/,
    '生成密钥后没有生成配置提示词')
  assert.match(EXT_VIEW, /navigator\.clipboard\.writeText\(value\)/,
    '复制按钮没有写入剪贴板')
  assert.match(EXT_VIEW, /copyAgentPrompt/,
    '配置提示词没有一键复制入口')
  assert.match(EXT_VIEW, /请帮我把这个加入到你当前的 MCP 配置：/,
    '配置提示词的开头不对')
  assert.match(EXT_VIEW, /Authorization: Bearer \$\{token\}/,
    '配置提示词没有带上 MCP 密钥')
  assert.match(EXT_VIEW, /toApiUrl\('\/api\/mcp'\)/,
    '配置提示词没有按当前部署的 API 基址生成 MCP 地址')
  assert.match(EXT_VIEW, /名称：finance-data/,
    '配置提示词里的 MCP 名称不对')
  assert.doesNotMatch(EXT_VIEW, /财务记账/,
    '配置提示词里还叫「财务记账」')
  assert.doesNotMatch(EXT_VIEW, /添加后请重新连接|不要把密钥写进日志或聊天记录/,
    '配置提示词还保留着用户要求删除的说明')
  assert.doesNotMatch(EXT_VIEW, /先用大白话说业务结论，再说明范围和限制/,
    '一键配置提示词不应再附加回答方式说明')
  assert.doesNotMatch(EXT_VIEW, /这个服务只提供只读查询/,
    '配置提示词还保留着用户要求删除的说明')
})

test('两页都不摆说明条', () => {
  assert.doesNotMatch(VIEW, /<el-alert/,
    '个人资料又摆了一条常驻说明')
  assert.doesNotMatch(VIEW, /class="muted form-hint"/,
    '个人资料又出现了常驻的字段提示条')
  // 外部拓展这一条从「一个 el-alert 都不许有」收窄成「不许有常驻的说明条」：
  // 读密钥失败时必须有一条**失败时才有**的提示（审查 F64）—— 失败被渲染成
  // 「还没有 MCP 密钥」，管理员会以为密钥丢了而再生成一把，旧的那把仍在生效。
  // 判据仍是原意：说明条不许常驻，只许挂在失败态上。
  const alerts = EXT_VIEW.match(/<el-alert[^>]*>/g) || []
  for (const alert of alerts) {
    assert.match(alert, /v-if="loadError"/,
      `外部拓展又摆了一条常驻说明：${alert}`)
  }
  assert.match(EXT_VIEW, /v-else-if="!loadError"/,
    '外部拓展没有把「失败」与「空列表」分开 —— 失败时不该渲染空态')
})
