# 发布流水

**这份文件是什么**：每次发布到生产机之后，在这里留一条记录。

**为什么要有它**：2026-11-01 起，产物**在本地出**、GitHub 只做备份存档
（见 ARCHITECTURE §11.19.5）。发布可能完全在本地完成，**这份流水就是唯一
的发布记录** —— 哪一版上了生产、跑了哪些闸门、哪些没跑、留下了什么问题。

**每条记录至少写清三件事**：上了什么（版本 + commit）、跑了哪些闸门（**没跑的
也要写**）、留下了什么已知问题。**没跑的闸门不写，就等于默认它过了** ——
这是这类流水最常见的失真方式。

---

## 2026-11-01 · `777cddfa666e` → 生产机 43.138.178.174

**版本**：`777cddfa666eb07a16d9009d940c7d3d831be208`（分支 `master`）
**产物**：本地出（`dist-artifacts/`，五个文件），CI 打包命令与本地逐字相同
**发布结果**：✅ 成功，退出码 0，日志 `/root/deploy-777cddfa666e.log`

### 上了什么

| 内容 | 提交 |
|---|---|
| 打印模板「基础模板」设为出厂默认（仓库 + 本地库 + 生产库三处一致） | `1304afc` |
| 打印弹窗标签「打印顺序优化」→「顺序优化」（只改文案）；发票打印默认打开 | `b3b297e` |
| 发票打印 150 → 300 DPI + 24 MiB 字节闸 + **灰度渲染**（不降清晰度） | `0cf1aaa` |
| 生产机 2 GB 主机内存上限（640M/768M）+ 1 GB swap | `e8381f9` |
| 发布流程改为本地出产物，GitHub 只做存档 | `6b3b8e8` `8a8be2f` |
| 打包剔除 AppleDouble + 产物洁净性检查 | `e848e39` `777cddf` |

### 闸门

| 闸门 | 结果 |
|---|---|
| 后端全量 pytest | ✅ 4259 passed / 0 failed / 10 skipped |
| 前端 `node --test` + `vite build` | ✅ 292 pass / 0 fail，dist 2.6 MB |
| 文档三闸（regroup / toc / refs） | ✅ 全绿，regroup 重建后逐字未变 |
| 发布脚本沙箱演练 `deploy/tests/test_deploy.sh` | ✅ 242 条断言全过 |
| 产物洁净性 `tools/check-artifact-clean.py` | ✅ 无 AppleDouble / `.DS_Store` / 编译缓存 |
| 产物与 CI 等价（解包后内容逐字节比对） | ✅ 三份 tarball 内容指纹一致 |
| `docker` job | ⚠️ **本次未跑** —— 构建要联网装依赖，离线环境跑不了 |
| `plugin-browser` job | ⚠️ **本次未跑** —— 验的是插件的构建与授权闭环，插件不在本次产物里（走管理页单独安装） |
| CI 本身 | ⚠️ **未跑** —— 发布当天 GitHub 不可达（代理 1082 未监听）。CI 仍会跑，但按新规它只是独立复核，不阻塞发布 |

### 生产验证

- `cwq-api` active，`/api/health` 200，插件三个全 READY
- `runtime-config.js` 含 `777cddfa666e`，`frontend/dist` → `releases/dist-777cddfa666e-20261101-125101`
- 现网 `app/invoice/print_pages.py` 与产物内那份 sha256 一致（`0deecd5f…`）
- **灰度渲染在生产实测**（同一张 64 页真票 `batch_12.pdf` 第 1 页，300 DPI）：

  | | 灰度（现网路径） | 真彩（同参数对照） |
  |---|---|---|
  | 只比渲染 | 21 ms | 29 ms |
  | 完整流程（渲染 + 切行 + PNG 编码） | **56 ms** | 112 ms |
  | PNG 字节 | **126,278** | 322,532 |
  | PNG 头 | 2481×1654 / 位深 8 / **颜色类型 0（灰度）** | 2481×1654 / 位深 8 / 颜色类型 2 |

  → 完整流程快 **50%**，体积小 **61%**。
- **生产界面实测**（浏览器打开 https://acct.xins.live，已登录）：

  - 控制台 **0 条 error/warn**；
  - 打印弹窗三项**实测值**（label 的 `for` 与控件 `id` 一一对应，不是靠位置猜的）：
    打印模板 = **基础模板（默认）**；顺序优化 `aria-checked="true"`（开）；
    倒序打印 `aria-checked="false"`（关）；发票打印 `aria-checked="true"`（**开**）；
  - 预览里**发票原件真的渲染出来了**（记0030 下方接着电子发票：二维码 + 发票号
    26352000002246942626 + 印章）；
  - **请求参数直接印证默认值**（nginx access.log）：
    `?period_id=341&voucher_ids=6752&template_id=9&orientation=portrait&print_order=optimized&reverse=false&print_invoices=true`
    —— `template_id=9` 是基础模板、`print_order=optimized` 是顺序优化开、
    `reverse=false` 是倒序关、**`print_invoices=true` 是发票打印默认开**；
  - **响应体积**（同一台 nginx 的 access.log）：

    | 预览请求 | 响应体 |
    |---|---|
    | `voucher_ids=1881`（该凭证没挂发票） | 4,594 字节 |
    | `voucher_ids=6752`（挂 1 张发票） | 160,831 字节 |

    差值 156,237 字节 ≈ 一张 300 DPI 灰度发票页的 base64；同样一张若仍是真彩，
    约 430 KB —— **差了近 3 倍**。

- schema 版本 `0049_bank_statement_review_set`（head）—— **本次未执行任何新迁移**
- 生产库打印模板默认值：VOUCHER scope = **基础模板**（#9 全局 + #10 user 10）

### 这次踩的坑（都已在仓库里修掉并留了闸门）

1. **文档段号契约红**：新增 §11.19.5 没登记进 `tools/archdoc-sections.json`，
   且小节标题的日期尾注被手写重了（regroup 会把标题里的尾注归位到正文首行，
   与正文里手写的那份重复）。`node tools/archdoc-refs.mjs --update` 登记 + 删掉
   重复的那一行即可。
2. **本地出的产物在生产上解不开**（发布第一次死在第 4 步）：
   macOS 的 bsdtar 会给带 xattr 的文件**自动生成 AppleDouble 伴随文件**（`._xxx`）
   并写进归档，Linux 的 GNU tar 会把它们**当普通文件解出来** ——
   `migrations/versions/` 下多出 259 个 `._*.py`，alembic 当迁移脚本加载，
   撞上 NUL 字节，报 `source code string cannot contain null bytes`。
   **本地自己查不出来**（bsdtar 读回归档时自动剥离它们，`tar -tzf` 是干净的），
   所以加了 `tools/check-artifact-clean.py`（用 Python `tarfile`，忠实列成员）。
   修法是 `COPYFILE_DISABLE=1` ——**`--exclude='._*'` 排不掉**，因为那些成员是
   打包时从 xattr **动态合成**的虚拟成员，根本不经过 exclude 匹配。

### 已知问题 / 限制

- 灰度渲染后**发票图没有颜色**。分辨率不变（300 DPI），只是 RGB → 8 位灰度。
- SWAP 已配好（1 G，`vm.swappiness=10`）但**没做压力实测** —— 没有制造内存压力去验证
  它真的接住了。
- 打印预览每次切开关仍会**重拉整份 HTML**（打印预览本来就是整页结构，这是已知取舍）。
- GitHub 推送因代理未监听**仍未完成**，待网络恢复后补 `git push origin master`（纯存档，不影响生产）。
