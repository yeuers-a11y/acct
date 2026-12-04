/**
 * 「税务申报比对 → 上传文件夹」的文件挑选与批量上传
 * （src/views/tax/folder_upload.js，**线上那份源码**）：
 *
 *  ① 只挑 PDF（大小写不敏感），子目录里的也一样 —— 递归是浏览器给的，
 *     `webkitdirectory` 会把整棵目录树摊平成一个文件列表；
 *  ② 并发压到 3 份 —— 一份 PDF 的解析是 CPU 密集的，开满会把后端堵死；
 *  ③ 一份坏的不拖累其余：逐个成败，失败的名字用相对路径（看得出在哪个子目录）。
 *
 * 这几条都是「错了不报错、只是少传了东西」的类型，手点一遍看不出来。
 */
import assert from 'node:assert/strict'

import {
  displayName, pickPdfs, uploadFolder,
} from '../src/views/tax/folder_upload.js'

const fake = (name, relPath = '') => ({ name, webkitRelativePath: relPath })

let pass = 0, fail = 0
const t = async (name, fn) => {
  try { await fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', e.message); fail++ }
}

console.log('== 只挑 PDF ==')

await t('非 PDF 不要，大小写不敏感', () => {
  assert.deepEqual(pickPdfs([fake('a.pdf'), fake('B.PDF'), fake('图.jpg')]).map((f) => f.name),
    ['a.pdf', 'B.PDF'])
})

await t('子目录里的 PDF 也算（浏览器已把目录树摊平）', () => {
  const files = [
    fake('增值税.pdf', '2024年/增值税.pdf'),
    fake('年报.pdf', '2024年/子目录/年报.pdf'),
  ]
  assert.equal(pickPdfs(files).length, 2)
})

await t('给人看的名字带相对路径', () => {
  assert.equal(displayName(fake('年报.pdf', '根/年报.pdf')), '根/年报.pdf')
  assert.equal(displayName(fake('年报.pdf')), '年报.pdf')
})

console.log('== 批量上传 ==')

await t('一份坏的不拖累其余：好的入库、坏的记下来', async () => {
  const result = await uploadFolder(
    [fake('好.pdf'), fake('坏.pdf'), fake('也坏.pdf')],
    {
      upload: async (f) => {
        if (f.name !== '好.pdf') {
          throw { response: { data: { detail: `「${f.name}」里没有可参与比对的申报表` } } }
        }
      },
    },
  )
  assert.equal(result.ok, 1)
  assert.equal(result.failed.length, 2)
  assert.equal(result.failed[0].name, '坏.pdf')
  assert.match(result.failed[0].error, /没有可参与比对/)
})

await t('并发不超过 limit', async () => {
  let inFlight = 0, peak = 0
  const files = Array.from({ length: 10 }, (_, i) => fake(`f${i}.pdf`))
  await uploadFolder(files, {
    limit: 3,
    upload: async () => {
      inFlight += 1
      peak = Math.max(peak, inFlight)
      await new Promise((r) => setTimeout(r, 1))
      inFlight -= 1
    },
  })
  assert.ok(peak <= 3, `同时在飞 ${peak} 份，超了 3`)
  assert.ok(peak > 1, `并发根本没起来（peak=${peak}）`)
})

await t('进度回调带总数：done/total', async () => {
  const seen = []
  await uploadFolder([fake('a.pdf'), fake('b.pdf')], {
    upload: async () => {},
    onProgress: (done, total) => seen.push([done, total]),
  })
  assert.deepEqual(seen.sort(), [[1, 2], [2, 2]])
})

console.log(`\n通过 ${pass} / 失败 ${fail}`)
process.exit(fail ? 1 : 0)
