#!/usr/bin/env bash
# 开发服务（后端 8000 + 前端 5173）的守护循环。
#
#   用法：dev-keepalive.sh          # 常驻前台
#         dev-keepalive.sh --once   # 检查一次就退出
#
# ---------------------------------------------------------------------------
# 它解决什么
# ---------------------------------------------------------------------------
# uvicorn 的 --reload 有一个已知形态：reloader 父进程 bind 住 :8000，worker
# 子进程死了，父进程还活着，于是**端口在监听、没人应答**，浏览器一直转圈。
# dev.sh doctor 能定点修掉它，但需要有人手动敲。
#
# 这个脚本把 doctor 变成自动的：每 30 秒探一次真实应答，探不到就修，修不好
# 就重启整个开发环境。它跑在**你的用户会话**里（tmux / 终端），
# 所以能读仓库代码、能跑 dev.sh。
#
# ---------------------------------------------------------------------------
# 为什么不用 launchd 来跑它
# ---------------------------------------------------------------------------
# macOS 的 TCC 保护 ~/Documents 下的文件内容：launchd 的作业能列目录，
# 读文件会被拒（Operation not permitted）。所以 launchd 根本执行不了
# 本仓库里的 dev.sh —— 之前那个 com.cwq.accounting 作业就是这么失败的：
# 每秒重试一次，几十 MB 日志刷出来，服务一个也没起起来。
#
# 要让 launchd 直接跑这个项目，得把仓库移出 ~/Documents（例如放在
# ~/proj/ 下），或者给负责进程开「完全磁盘访问」。两者都不是这台机器上
# 该顺手做的事，所以守护放在用户会话这一侧。
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
RUN="$ROOT/.run"
LOG="$RUN/dev-keepalive.log"
INTERVAL="${CWQ_DEV_KEEPALIVE_INTERVAL:-30}"

cd "$ROOT"
mkdir -p "$RUN"

log() {
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >>"$LOG"
}

backend_ok() {
  code=$(curl -s -m 3 -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/health 2>/dev/null)
  [ "$code" != "000" ] && [ -n "$code" ]
}

frontend_ok() {
  code=$(curl -s -m 3 -o /dev/null -w '%{http_code}' http://127.0.0.1:5173/ 2>/dev/null)
  [ "$code" != "000" ] && [ -n "$code" ]
}

check_once() {
  if backend_ok && frontend_ok; then
    return 0
  fi
  if ! backend_ok; then
    log "后端没应答 —— 跑 doctor 清理"
    ./dev.sh doctor >>"$LOG" 2>&1
  fi
  if ! backend_ok || ! frontend_ok; then
    log "还有服务不健康 —— 重启开发环境"
    ./dev.sh stop >>"$LOG" 2>&1
    sleep 1
    ./dev.sh >>"$LOG" 2>&1
    if backend_ok && frontend_ok; then
      log "  · 已恢复"
    else
      log "  · 还是不行，看 $RUN/api.log 与 $RUN/vite.log"
    fi
  fi
}

if [ "${1:-}" = "--once" ]; then
  check_once
  exit 0
fi

log "开发服务守护启动（间隔=${INTERVAL}s）"
while true; do
  check_once
  sleep "$INTERVAL"
done
