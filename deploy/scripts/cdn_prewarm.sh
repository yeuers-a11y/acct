#!/usr/bin/env bash
# cdn_prewarm.sh —— 发布后把**边缘缓存**校正一遍：带 Origin 把每个资源重填一次
#
#   bash deploy/scripts/cdn_prewarm.sh <边缘基址> <前端产物目录> [Origin]
#
#   例：bash deploy/scripts/cdn_prewarm.sh https://cdn.xins.live/ /path/to/dist
#
# 退出码：
#   0 = 全部资源在边缘上都带 ACAO（或者边缘压根没 reachable，只有警告）
#   1 = 有 **.js** 资源在边缘上没有 ACAO —— 上线就是白屏，必须挡住这次发布
#   2 = 用法错
#
# ---------------------------------------------------------------------------
# 为什么需要这一步
# ---------------------------------------------------------------------------
# **OSS 的 CORS 只在「请求带 Origin」时才回 Access-Control-Allow-Origin。**
# 而边缘的缓存**只按 URL 分键**：谁先填的那份，就长期是那份（`max-age=31536000`
# 是按年算的）。
#
# 于是有两种填法：
#
#   带 Origin 的请求填进去   → 缓存里有 ACAO → 浏览器拿到能执行 ✓
#   不带 Origin 的请求填进去 → 缓存里没有 ACAO → 浏览器命中它，
#                              跨源加载的 ES module 直接被 CORS 拒掉 → **白屏**
#
# 「谁先填」本来是不确定的：监控、爬虫、安全扫描、**包括我们自己拿 curl
# 核对缓存状态**都可能不带 Origin。2026-11-22 就因为这个把入口 chunk 弄坏过
# 两次（见 docs/release-log.md）。
#
# 这一步把「谁先填」从不确定变成确定：**发布完主动带 Origin 打一遍**，
# 让边缘上缓存的就是带 ACAO 的那份。
#
# **2026-11-23 起，边缘上多了一层更靠得住的保障**：ESA 控制台给 `/assets/*`
# 配了一条「**无条件**加 Access-Control-Allow-Origin」的响应头规则（实测：
# 边缘新生成的与缓存命中的都带，**命中缓存时也带** ⇒ 上一版被污染过的条目
# 不用清缓存就一并修好了）。但**那条规则是控制台上的配置，代码管不了** ——
# 规则没配、路径条件写错、或者以后被人删掉，护栏得自己看得见问题。
#
# **关于 `Cache-Control: no-cache`**：它**不能**强制边缘回源重填（2026-11-23
# 实测：`age` 不变、还是 HIT、条目没换 —— 它只是让边缘别直接拿旧缓存凑合）。
# 真正能修掉「上一版被污染的条目」的是**控制台刷目录**或那条无条件 ACAO
# 规则，**不是这个头**。以前这里写的是「带 no-cache 就能连上一版被污染的
# 条目一起修掉」—— 那是错的，趁这次一并改掉（实测记录见 docs/release-log.md）。
#
# ---------------------------------------------------------------------------
# 为什么 .js 「缺 ACAO」「取不到」「内容类型不对」是「致命」，别的只是警告
# ---------------------------------------------------------------------------
# * `.js` —— 跨源加载的 **ES module 一律走 CORS 校验**（浏览器没有「不校验」
#   的选项）。缺 ACAO = 脚本不执行 = 白屏。挡住发布。
# * `.js` 取不到（404/403）—— 源站没有这个键（上传的桶与 CDN 的源站桶不是同一
#   个，或上传没生效）。**错误响应同样带 ACAO**（OSS 实测 404 的头里就有
#   `access-control-allow-origin: *`），所以只看 ACAO 会把它放过去 ——
#   而浏览器拿到 404 的入口 chunk，一样是白屏。同样挡住发布。
# * `.js` 的**内容类型不对**（`text/html` 之类）—— 边缘上放的根本不是这段 JS，
#   而是镜像回源时兜到的 SPA 首页（路径写错的时候）。那是「200 + 带 ACAO」，
#   只看状态码与 ACAO 会放行；而浏览器按严格 MIME 校验拒收 ES module →
#   **白屏**。同样挡住发布。
# * `.css` —— `<link rel=stylesheet>` 默认**不**走 CORS 校验，缺 ACAO 不影响
#   样式生效（但它内部引用的字体要）。只警告。
#
# ---------------------------------------------------------------------------
# 「请求失败」为什么不致命
# ---------------------------------------------------------------------------
# 请求失败是**网络问题**（边缘不可达、证书有问题），不是「边缘里的缓存不对」。
# 这两种要分开：前者不该把一次发布判死（站点反正已经用不了 CDN），后者必须。
# 全部请求都失败时只警告并放行 —— 但**上线前要人工确认一次**。
# ---------------------------------------------------------------------------
set -uo pipefail

BASE="${1:-}"
DIST="${2:-}"
ORIGIN="${3:-}"

if [[ -z "$BASE" || -z "$DIST" ]]; then
  echo "用法：bash cdn_prewarm.sh <边缘基址> <前端产物目录> [Origin]" >&2
  exit 2
fi
BASE="${BASE%/}/"
DIST="${DIST%/}"
# 桶的 CORS 规则是「来源 *」时，任何 Origin 都匹配；给了就用给的。
ORIGIN="${ORIGIN:-$BASE}"

ASSETS_DIR="$DIST/assets"
if [[ ! -d "$ASSETS_DIR" ]]; then
  echo "边缘校正：$ASSETS_DIR 不存在 —— 没有资源要校正（跳过）"
  exit 0
fi

ok=0
bad_js=0
bad_other=0
failed=0
# 总体时间预算：169 个资源一个一个打，边缘要是「连上了但不回话」，一个 20 秒
# 超时乘以 169 就是半小时 —— 发布不能被这个拖死。超预算就停，剩下的算
# 「没顾上」（算失败，只警告），**不**当成「缺 ACAO」（没检查过 ≠ 检查出坏）。
BUDGET="${PREWARM_BUDGET:-240}"
started="$(date +%s)"

for f in "$ASSETS_DIR"/*; do
  [[ -f "$f" ]] || continue
  now="$(date +%s)"
  if (( now - started > BUDGET )); then
    echo "  ⚠ 超过时间预算 ${BUDGET}s，剩下没顾上校正"
    failed=$((failed + 1))
    break
  fi
  name="$(basename "$f")"
  url="${BASE}assets/${name}"
  # -D - 把响应头写到 stdout；-o /dev/null 丢掉 body；-w 把状态码也带出来。
  # **必须带 Origin**：不带就会把一份「没有 ACAO」的响应填进边缘缓存。
  headers="$(curl -sS -o /dev/null -D - -m 20 -w '\n__HTTP_STATUS__%{http_code}' \
      -H "Origin: $ORIGIN" -H "Cache-Control: no-cache" \
      "$url" 2>/dev/null | tr -d '\r')"
  if [[ -z "$headers" ]]; then
    failed=$((failed + 1))
    continue
  fi
  # **状态码也要看** —— 只看 ACAO 是不够的。
  #
  # OSS 的**错误响应同样带 ACAO**（实测 404 的响应头里就有
  # ``access-control-allow-origin: *``）。于是「这个资源在 CDN 上根本不存在」
  # 会被判成「带 ACAO，一切正常」，发布照过，浏览器取入口 chunk 拿到 404
  # → ES module 不执行 → **白屏**。这道护栏最该拦的形态恰恰是它放行的形态。
  status="$(sed -n 's/^__HTTP_STATUS__//p' <<<"$headers" | tail -1)"
  if [[ -z "$status" || "$status" == "000" ]]; then
    # 连不上 / 边缘没回话 —— 网络问题，不该把一次发布判死（理由见文件头）。
    failed=$((failed + 1))
    continue
  fi
  if [[ "$status" == "404" || "$status" == "403" || "$status" == "410" ]]; then
    # **资源在边缘上取不到**：源站没有这个键（上传的桶与 CDN 的源站桶不是同一个，
    # 或上传其实没生效），或者被边缘拒了。浏览器拿到 404 的入口 chunk 就是白屏。
    if [[ "$name" == *.js ]]; then
      bad_js=$((bad_js + 1))
      echo "  ✗ $name —— 边缘回 ${status}（这个资源在 CDN 上取不到，浏览器会拿到 404）"
      echo "      ES module 取不到就等于白屏，挡住发布。"
    else
      bad_other=$((bad_other + 1))
      echo "  ⚠ $name —— 边缘回 $status"
    fi
    continue
  fi
  if [[ "$status" != "200" && "$status" != "206" && "$status" != "304" ]]; then
    # 5xx 之类：边缘自己在报错。跟「连不上」归一类 —— 只警告，不挡发布。
    failed=$((failed + 1))
    echo "  ⚠ $name —— 边缘回 ${status}（边缘自己在报错）"
    continue
  fi
  # **内容类型也要看** —— 镜像回源会把 SPA 的 index.html 写成 200 text/html
  # 存进桶（路径写错的时候）。那是「200 + 带 ACAO」，只看状态码与 ACAO 会
  # 放行，而浏览器按严格 MIME 校验拒收 ES module → **白屏**。
  # 没带 content-type 就不判（判不了），只判明确不对的。
  ctype="$(grep -i "^content-type:" <<<"$headers" | head -1 | cut -d' ' -f2- | tr -d '\r')"
  if [[ -n "$ctype" && "$name" == *.js && "$ctype" != *javascript* ]]; then
    bad_js=$((bad_js + 1))
    echo "  ✗ $name —— 边缘回 ${status}，但内容类型是「${ctype}」，不是 JS"
    echo "      浏览器按严格 MIME 校验拒收 ES module（白屏）—— 多半是镜像回源把 index.html 写进了桶"
    continue
  fi
  if [[ -n "$ctype" && "$name" == *.css && "$ctype" != *"text/css"* ]]; then
    bad_other=$((bad_other + 1))
    echo "  ⚠ $name —— 边缘回 ${status}，但内容类型是「${ctype}」，不是 CSS"
  fi
  if grep -qi "^access-control-allow-origin:" <<<"$headers"; then
    ok=$((ok + 1))
  elif [[ "$name" == *.js ]]; then
    bad_js=$((bad_js + 1))
    echo "  ✗ $name —— 边缘缓存里没有 Access-Control-Allow-Origin"
    echo "      ES module 缺这个头，浏览器会拒绝执行（白屏）"
  else
    bad_other=$((bad_other + 1))
    echo "  ⚠ $name —— 边缘缓存里没有 Access-Control-Allow-Origin（样式表/图片用不到）"
  fi
done

echo "边缘校正：$ok 个带 ACAO，$bad_js 个 JS 缺 ACAO、取不到或内容类型不对，$bad_other 个其它资源缺 ACAO、取不到或内容类型不对，$failed 个没拿到响应"
if [[ "$failed" -gt 0 ]]; then
  echo "  ⚠ 有 $failed 个请求没拿到响应（边缘不可达？）—— 没能校正，上线前请人工确认"
fi
if [[ "$ok" -eq 0 && "$failed" -gt 0 ]]; then
  echo "  ⚠ 一个响应都没拿到：边缘现在就是不可达状态，本次校正没做成（不挡发布）"
  exit 0
fi
[[ "$bad_js" -eq 0 ]]
