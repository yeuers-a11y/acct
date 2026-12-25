/**
 * 「自动制证配置」自动保存（用户 2026-11-24：填完就存，页面上不留「保存配置」按钮）。
 *
 * 自动保存最怕两件事，都在这份断言里钉住：
 *
 *  ① **凭空写一遍 / 把用户刚填的值吃掉**。回填（loadAll 把后端的值填回表单）
 *     会触发 watch —— 照单就存等于每次打开页面都写一次服务端；而回填本身
 *     也不能拿服务端的旧值盖掉用户还没落库的改动。判据统一是「表单现在的值
 *     == 已知与服务端一致的那份值」（knownConfig 快照），不比快照就存。
 *  ② **存串 / 存丢**。请求要打给**改动发生时**那本账（换账套时定时器晚到，
 *     store.bookId 已经是新的了）；A、B 连着改时，A 的响应后到不能盖掉 B 的
 *     新值 —— 所以响应一律不回填表单。
 *
 * 界面行为另有探针（tools/uitest/invoice_autosave.mjs）盯真请求；这里钉的是
 * 「代码里那几个闸门不许被拆掉」。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const VIEW = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', e.message); fail++ }
}

console.log('== 页面上不留「保存配置」按钮 ==')

t('没有保存按钮', () => {
  // 只看模板（去掉注释）：注释里写着「「保存配置」按钮去掉」是解释，不是界面。
  const tpl = VIEW.slice(VIEW.indexOf('<template>'), VIEW.indexOf('<script setup>'))
    .replace(/<!--[\s\S]*?-->/g, '')
  assert.doesNotMatch(tpl, /保存配置/, '界面上还有「保存配置」')
  assert.doesNotMatch(tpl, /@click="saveConfig/, '还在手动点保存')
  assert.doesNotMatch(VIEW, /function saveConfig\(/, '还留着手动保存的函数')
})

t('改了以后有地方告诉用户存没存上', () => {
  assert.match(VIEW, /class="config-state"/, '界面上没有状态文字')
  assert.match(VIEW, /configState\.text = '已保存'/)
  assert.match(VIEW, /configState\.text = '保存失败'/)
})

console.log('== 改了会自己存 ==')

t('watch 表单，防抖 400ms 后发请求', () => {
  assert.match(VIEW, /watch\(config,[\s\S]*?\{\s*deep:\s*true\s*\}\)/, '没在 watch 表单')
  assert.match(VIEW, /setTimeout\(flushConfigSave,\s*400\)/, '没有防抖')
  assert.match(VIEW, /invoiceApi\.saveConfig\(bookId,\s*\{/, '没调保存接口')
})

t('只读账套不写服务端', () => {
  assert.match(VIEW, /scheduleConfigSave\(\)[\s\S]*?if \(!configReady\.value \|\| !store\.canWrite\) return/,
               '保存前没拦只读账套')
})

console.log('== 回填不算改动 ==')

t('表单回填完之前不触发保存', () => {
  assert.match(VIEW, /const configReady = ref\(false\)/, '没有「已回填」的闸门')
  assert.match(VIEW, /configReady\.value = false[\s\S]*?Object\.assign\(config, cfg\)[\s\S]*?configReady\.value = true/,
               '回填期间闸门没关着')
})

t('拿「已知与服务端一致的那份值」当基线', () => {
  assert.match(VIEW, /knownConfig\s*=\s*''/, '没有基线')
  assert.match(VIEW, /configSnapshot\(\) !== knownConfig/, '没拿基线判断有没有待存的改动')
  // 基线必须在回填之后取，不然它一开始就是空的 → 打开页面就存一次
  assert.match(VIEW, /Object\.assign\(config, cfg\)[\s\S]*?knownConfig = configSnapshot\(\)/,
               '基线不是回填之后取的')
})

t('回填不拿服务端的旧值盖掉用户还没落库的改动', () => {
  // loadAll（刷新、切期间、上传完、批次解析完）都会跑。表单里有待存改动时
  // 保留它，改动照常存 —— 盖掉的话用户会以为刚敲的字被吃了。
  assert.match(VIEW,
    /const hadConfig = configReady\.value[\s\S]{0,80}?const keepEdits = hadConfig && configHasPending\(\)/,
               '没判断「有没有待存的改动」')
  assert.match(VIEW, /if \(!keepEdits && !preserveEdits\) \{[\s\S]*?Object\.assign\(config, cfg\)/,
               '回填没让开待存的改动')
  assert.match(VIEW, /if \(configHasPending\(\)\) scheduleConfigSave\(\)/, '回填后没补上那一趟保存')
})

console.log('== 请求不许串账套、不许乱序盖值 ==')

t('账套在改动发生时就记下，不看请求发出时的那本', () => {
  // 换账套时整页重挂，定时器晚到 0.4 秒 —— 那时 store.bookId 已经是新的账了，
  // 照它发就是把旧账套的税号写进新账套。
  assert.match(VIEW, /pendingBookId = store\.bookId/, '没在调度时记下账套')
  assert.match(VIEW, /const bookId = pendingBookId \|\| store\.bookId/, '没锁住账套')
  assert.match(VIEW, /invoiceApi\.saveConfig\(bookId,\s*\{\s*\.\.\.payload,\s*expected_version:/, '请求没打给锁住的那本账，或没带版本号')
})

t('响应不回填表单', () => {
  // 后端会 trim 税号；拿响应回填会把用户正在输入的内容改掉，
  // 也会把「A、B 连着改」时 B 的新值盖成 A。
  assert.doesNotMatch(VIEW, /Object\.assign\(config, Object\.fromEntries/,
               '响应回填了表单')
})

t('在飞期间又改了 → 落地后接着存', () => {
  assert.match(VIEW, /if \(configSaving\) return/, '在飞时没有让路')
  assert.match(VIEW, /if \(ok && configHasPending\(\)\) flushConfigSave\(!configReady\.value\)/,
               '落地后没补存')
})

t('失败不自动重试，但状态要变', () => {
  // 同样的内容再发一次还是同样的错，等用户再改。
  assert.match(VIEW, /let ok = false/, '没区分成功与失败')
  assert.match(VIEW, /if \(ok && configHasPending\(\)\)/, '失败也会自动重试')
  assert.match(VIEW, /configState\.text = '保存失败'/, '存失败状态没变')
})

t('存失败只弹一次红字（拦截器已经弹过），且不回滚表单', () => {
  const catchAt = VIEW.search(/}\s*catch\s*(?:\([^)]*\))?\s*\{/)
  const seg = VIEW.slice(catchAt, VIEW.indexOf('} finally {'))
  assert.doesNotMatch(seg, /ElMessage\.error\(/, '又弹了一遍红字')
  assert.doesNotMatch(seg, /Object\.assign\(config,/, '存失败把用户填的清空了')
})

console.log('== 卸载与读失败 ==')

t('卸载时把最后一趟补发到它该去的那本账', () => {
  assert.match(VIEW, /onBeforeUnmount\(\(\) => \{[\s\S]*?clearTimeout\(configTimer\)/,
               '卸载没清定时器（会写进换掉的账套）')
  assert.match(VIEW, /onBeforeUnmount\(\(\) => \{[\s\S]*?flushConfigSave\(true\)/,
               '卸载时最后 0.4 秒的输入丢了')
})

t('读不到配置就不自动保存，且要写明', () => {
  // 表单里是空默认值，存回去等于清空用户配好的科目。
  assert.match(VIEW, /catch \(err\) \{[\s\S]*?configState\.text = '配置没读到，改动暂不保存'/, '读失败没写明')
})

console.log('== 离页与失败兜底 ==')

t('刷新/关页签用 keepalive 把防抖里的最后一份发出去', () => {
  assert.match(VIEW, /window\.addEventListener\('pagehide',\s*flushConfigOnPageHide\)/, '没监听 pagehide')
  assert.match(VIEW, /window\.removeEventListener\('pagehide',\s*flushConfigOnPageHide\)/, '卸载没摘 pagehide 监听')
  assert.match(VIEW, /function flushConfigOnPageHide\(\)[\s\S]*?saveConfigOnLeave\(bookId/, 'pagehide 没走 keepalive 保存')
  assert.match(VIEW, /document\.addEventListener\('visibilitychange',\s*onVisibilityChange\)/, '没在切后台时补发')
})

t('保存失败只拦「同样的内容」，期间又改的新内容要重新排队', () => {
  assert.match(VIEW, /configSnapshot\(\) !== failedConfig/, '失败后没判断是不是新内容')
  assert.match(VIEW, /else if \(!ok && !configConflict && configHasPending\(\)/, '失败分支没接住新改动')
})

t('版本冲突停下来等刷新，不自动重试', () => {
  assert.match(VIEW, /err\?\.response\?\.status === 409/, '没识别 409 冲突')
  assert.match(VIEW, /configConflict = true/, '冲突后没停住自动保存')
  assert.match(VIEW, /if \(configConflict\) return/, '冲突后还允许调度/发送保存')
})

t('loadAll 先等在途保存落地再读配置', () => {
  assert.match(VIEW, /while \(configInFlight\) \{[\s\S]*?await configInFlight/, 'loadAll 没等在途保存')
  assert.match(VIEW, /expected_version: configVersion \?\? 0/, '保存没带版本号')
})

console.log(`\n${pass} passed, ${fail} failed`)
process.exit(fail ? 1 : 0)
