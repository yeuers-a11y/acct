#!/usr/bin/env bash
# cdn_prewarm.sh 的自测：证明它**带 Origin** 请求，并按「JS 缺 ACAO = 致命」判。
#
#   bash deploy/tests/test_cdn_prewarm.sh
#
# 退出码 0 = 全过；非 0 = 有用例没过。
#
# ---------------------------------------------------------------------------
# 为什么要单独一个文件，而不是塞进 test_deploy.sh
# ---------------------------------------------------------------------------
# test_deploy.sh 是**发布脚本**的沙箱演练（4000 行，用桩替掉 systemctl/curl 等
# 真命令）。本文件测的是**另一个脚本**（边缘校正），它要真的发 HTTP 请求 ——
# 桩 curl 记调用但不回响应，测不出「有没有带 Origin」「有没有 ACAO」。
# 所以这里用一个真的本地 HTTP 服务当边缘。
# ---------------------------------------------------------------------------
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/../scripts/cdn_prewarm.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"; [[ -n "${SRV_PID:-}" ]] && kill "$SRV_PID" 2>/dev/null' EXIT

PASS=0; FAIL=0
ok(){ echo "  OK   $1"; PASS=$((PASS + 1)); }
no(){ echo "  FAIL $1"; FAIL=$((FAIL + 1)); }

# ---------------------------------------------------------------------------
# 假的边缘：带 Origin 才回 ACAO（跟 OSS 的行为一样），并把收到的头记进日志
# ---------------------------------------------------------------------------
cat > "$TMP/edge.py" <<'PY'
import http.server, json, os, sys

LOG = os.environ["REQ_LOG"]
MODE = os.environ["EDGE_MODE"]          # "cors" | "nocors"

class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        origin = self.headers.get("Origin")
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"path": self.path, "origin": origin}) + "\n")
        # **OSS 的错误响应同样带 ACAO**（实测 404 的头里就有
        # ``access-control-allow-origin: *``）—— 只看 ACAO 的话，「资源在 CDN 上
        # 根本不存在」会被判成「一切正常」。这一档就是钉这个形态的。
        if MODE == "notfound" and self.path.endswith(".js"):
            body = b"<Error>NoSuchKey</Error>"
            self.send_response(404)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
            return
        # **镜像回源兜底**：路径写错时边缘上放的是 SPA 的 index.html ——
        # 那是「200 + 带 ACAO」，只看状态码与 ACAO 会放行，而浏览器按严格
        # MIME 校验拒收 ES module → 白屏。这一档钉的就是那个形态。
        if MODE == "htmljs" and self.path.endswith(".js"):
            body = b"<!doctype html><html><body>SPA</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
            return
        body = b"/* x */"
        self.send_response(200)
        self.send_header("Content-Type", "application/javascript")
        self.send_header("Content-Length", str(len(body)))
        if MODE == "cors" and origin:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass

http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
PY

start_edge(){   # start_edge <mode> <port>
  EDGE_MODE="$1" REQ_LOG="$TMP/req.log" python3 "$TMP/edge.py" "$2" &
  SRV_PID=$!
  for _ in $(seq 1 50); do
    if curl -sS -o /dev/null -m 1 "http://127.0.0.1:$2/ping" 2>/dev/null; then return 0; fi
    sleep 0.1
  done
  echo "  FAIL 假的边缘起不来（端口 $2）" >&2
  return 1
}
stop_edge(){ kill "$SRV_PID" 2>/dev/null; wait "$SRV_PID" 2>/dev/null; SRV_PID=""; }

# 一个最小的前端产物
DIST="$TMP/dist"
mkdir -p "$DIST/assets"
echo "console.log(1)" > "$DIST/assets/index-abc.js"
echo "body{}"        > "$DIST/assets/index-abc.css"

echo "== cdn_prewarm.sh =="

# ---------------------------------------------------------------------------
# 1) 边缘按 OSS 的行为回 ACAO → 全部通过
# ---------------------------------------------------------------------------
PORT=18801
start_edge cors "$PORT" || exit 1
: > "$TMP/req.log"
out="$(bash "$SCRIPT" "http://127.0.0.1:$PORT/" "$DIST" 2>&1)"; rc=$?
stop_edge
if [[ "$rc" -eq 0 ]]; then
  ok "边缘带 ACAO 时退出码 0"
else
  no "边缘带 ACAO 时应退出 0，实际 ${rc}：$out"
fi
# **核心断言**：每一个请求都必须带 Origin —— 不带就把一份「没有 ACAO」的
# 响应填进边缘缓存，那正是白屏的成因。
without_origin="$(grep -c '"origin": null' "$TMP/req.log" || true)"
if [[ "$without_origin" == "0" ]]; then
  ok "每个请求都带了 Origin 头（$(wc -l < "$TMP/req.log") 个请求）"
else
  no "有 $without_origin 个请求没带 Origin —— 那等于给边缘缓存下毒"
fi

# ---------------------------------------------------------------------------
# 2) 边缘不给 ACAO → .js 缺 ACAO 必须挡住发布（退出 1）
# ---------------------------------------------------------------------------
PORT=18802
start_edge nocors "$PORT" || exit 1
out="$(bash "$SCRIPT" "http://127.0.0.1:$PORT/" "$DIST" 2>&1)"; rc=$?
stop_edge
if [[ "$rc" -eq 1 ]]; then
  ok "JS 缺 ACAO 时退出码 1（挡住发布）"
else
  no "JS 缺 ACAO 时应退出 1，实际 ${rc}：$out"
fi
if grep -q "index-abc.js" <<<"$out"; then
  ok "输出点名了缺 ACAO 的 JS 文件"
else
  no "输出没点名缺 ACAO 的文件：$out"
fi

# ---------------------------------------------------------------------------
# 2b) 边缘对 .js 回 404（**错误响应也带 ACAO**）→ 一样要挡住发布
# ---------------------------------------------------------------------------
# 这是那道护栏最该拦、却差点放行的形态：只看 ACAO 的话，「资源在 CDN 上根本
# 不存在」会被判成「一切正常」，浏览器取入口 chunk 拿到 404 → 白屏。
PORT=18803
start_edge notfound "$PORT" || exit 1
out="$(bash "$SCRIPT" "http://127.0.0.1:$PORT/" "$DIST" 2>&1)"; rc=$?
stop_edge
if [[ "$rc" -eq 1 ]]; then
  ok "JS 取不到（404）时退出码 1（挡住发布）"
else
  no "JS 取不到（404）时应退出 1，实际 ${rc}：$out"
fi
if grep -q "404" <<<"$out"; then
  ok "输出点名了 404"
else
  no "输出没提 404：$out"
fi

# ---------------------------------------------------------------------------
# 2c) 边缘回 200，但 .js 的内容类型是 text/html（镜像回源兜到了 SPA 首页）
# ---------------------------------------------------------------------------
# 这是「200 + 带 ACAO」的形态：状态码对、ACAO 也在，但**放的根本不是 JS**。
# 浏览器按严格 MIME 校验拒收 ES module → 白屏。挡发布。
PORT=18804
start_edge htmljs "$PORT" || exit 1
out="$(bash "$SCRIPT" "http://127.0.0.1:$PORT/" "$DIST" 2>&1)"; rc=$?
stop_edge
if [[ "$rc" -eq 1 ]]; then
  ok "JS 内容类型不对（text/html）时退出码 1（挡住发布）"
else
  no "JS 内容类型不对时应退出 1，实际 ${rc}：$out"
fi
if grep -q "text/html" <<<"$out"; then
  ok "输出点名了内容类型"
else
  no "输出没提内容类型：$out"
fi

# ---------------------------------------------------------------------------
# 3) 边缘完全不可达 → 只警告，不挡发布（网络问题不是「缓存不对」）
# ---------------------------------------------------------------------------
out="$(bash "$SCRIPT" "http://127.0.0.1:18899/" "$DIST" 2>&1)"; rc=$?
if [[ "$rc" -eq 0 ]]; then
  ok "边缘不可达时退出码 0（只警告，不挡发布）"
else
  no "边缘不可达时应退出 0，实际 ${rc}：$out"
fi
if grep -q "不可达" <<<"$out"; then
  ok "输出说明了「边缘不可达」"
else
  no "输出没说明边缘不可达：$out"
fi

# ---------------------------------------------------------------------------
# 4) 用法错 → 退出 2
# ---------------------------------------------------------------------------
bash "$SCRIPT" >/dev/null 2>&1; rc=$?
if [[ "$rc" -eq 2 ]]; then
  ok "缺参数时退出码 2"
else
  no "缺参数时应退出 2，实际 $rc"
fi

echo
echo "通过 $PASS / 失败 $FAIL"
[[ "$FAIL" == "0" ]]
