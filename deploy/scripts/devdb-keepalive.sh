#!/usr/bin/env bash
# 本地开发库（Postgres 容器 cwq-pg）的保活守护。
#
#   用法：devdb-keepalive.sh          # 常驻前台循环（launchd 拉起用）
#         devdb-keepalive.sh --once   # 只检查一次就退出（排查用）
#
# ---------------------------------------------------------------------------
# 为什么需要它（而 Docker 的 restart policy 不是已经够了？）
# ---------------------------------------------------------------------------
# 容器已经设了 `--restart unless-stopped`，正常情况下 docker 守护进程会自己
# 把它拉回来。这个脚本补的是**没人管的那一段**：
#
#   * OrbStack / docker 守护进程在机器重启后晚于本脚本启动 → 脚本这时
#     只能干等，等 docker 起来后再把容器拉起。
#   * 容器被人 `docker stop` 了 —— restart policy 对「手动 stop」是尊重的，
#     不会自己复活。这里会把它拉回来。
#   * 容器还在跑但**数据库不接连接**（比如 initdb 卡住、磁盘满、OOM）——
#     restart policy 看不出来，但后端连不上库，一样是"库挂了"。
#     所以这里额外做 pg_isready 探测。
#
# ---------------------------------------------------------------------------
# 为什么这个脚本要放在非受保护目录里跑
# ---------------------------------------------------------------------------
# 这台机器上 launchd 的作业**读不了 ~/Documents 下的文件**（macOS 对
# Documents/Desktop/Downloads 的 TCC 保护：能列出目录名，读文件内容会被
# 拒 —— Operation not permitted）。所以 launchd 真正执行的必须是
# /Users/Shared/cwq/ 下的副本（本仓库这份是源，装的时候拷过去）。
#
# 反过来说，脚本本身只需要 **docker CLI + 写文件**，这两件事 launchd 都做得到：
#   * docker CLI 在 /usr/local/bin/docker；
#   * docker socket 在 ~/.orbstack/run/docker.sock，不在 TCC 保护范围内。
# 实测确认过，所以这个方案是真的能跑通的，不是纸上谈兵。
set -uo pipefail

export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

CONTAINER="${CWQ_CONTAINER:-cwq-pg}"
INTERVAL="${CWQ_KEEPALIVE_INTERVAL:-60}"
LOG_DIR="${CWQ_LOG_DIR:-/Users/Shared/cwq/logs}"
BACKUP_HOUR="${CWQ_BACKUP_HOUR:-3}"
BACKUP_SCRIPT="${CWQ_BACKUP_SCRIPT:-/Users/Shared/cwq/devdb-backup.sh}"
STATE_FILE="${CWQ_STATE_FILE:-/Users/Shared/cwq/logs/backup-day.txt}"

mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/keepalive.log"

log() {
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >>"$LOG"
}

docker_ok() {
  command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1
}

container_running() {
  [ "$(docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null)" = "true" ]
}

container_exists() {
  docker inspect "$CONTAINER" >/dev/null 2>&1
}

db_ready() {
  docker exec "$CONTAINER" pg_isready -U "${CWQ_PG_USER:-cwq}" -d "${CWQ_PG_DB:-cwq}" >/dev/null 2>&1
}

start_container() {
  log "容器没在跑，拉起 $CONTAINER"
  if docker start "$CONTAINER" >/dev/null 2>&1; then
    log "  · 已拉起"
  else
    log "  · 拉起失败：$(docker start "$CONTAINER" 2>&1 | tail -1)"
  fi
}

restart_container() {
  log "容器在跑但数据库不接连接，重启 $CONTAINER"
  docker restart "$CONTAINER" >/dev/null 2>&1 && log "  · 已重启" || log "  · 重启失败"
}

check_once() {
  if ! docker_ok; then
    log "docker 不可用（OrbStack 还没起来？）—— 等下一轮"
    return 0
  fi
  if ! container_exists; then
    log "容器 $CONTAINER 不存在 —— 提醒一句：dev.sh 依赖这个容器，需要重建"
    return 0
  fi
  if ! container_running; then
    start_container
    return 0
  fi
  if ! db_ready; then
    restart_container
    return 0
  fi
  return 0
}

maybe_backup() {
  # 每天到点备份一次。判据有两个，缺一不可：
  #   * 现在的小时数 == 备份小时（默认 3 点）；
  #   * 今天还没备份过（看状态文件里记的上次备份日期）。
  #
  # 为什么不用 launchd 的 StartCalendarInterval 来定时：在这台机器上
  # StartCalendarInterval 的 agent 加载会直接失败（Input/output error），
  # 而 StartInterval 正常。所以"到点"这件事放在脚本里判断更省事。
  [ -x "$BACKUP_SCRIPT" ] || return 0
  local hour now_day last_day
  hour="$(date '+%H')"
  now_day="$(date '+%Y%m%d')"
  [ "$hour" = "$(printf '%02d' "$BACKUP_HOUR")" ] || return 0
  last_day="$(cat "$STATE_FILE" 2>/dev/null || true)"
  [ "$last_day" = "$now_day" ] && return 0
  log "到点（$hour:00），跑一次每日备份"
  if "$BACKUP_SCRIPT" >>"$LOG" 2>&1; then
    printf '%s' "$now_day" >"$STATE_FILE"
    log "  · 每日备份完成"
  else
    log "  · 每日备份失败（见上）"
  fi
}

if [ "${1:-}" = "--once" ]; then
  check_once
  maybe_backup
  tail -n 5 "$LOG" 2>/dev/null
  exit 0
fi

log "保活守护启动（容器=${CONTAINER}，间隔=${INTERVAL}s）"
while true; do
  check_once
  maybe_backup
  sleep "$INTERVAL"
done
