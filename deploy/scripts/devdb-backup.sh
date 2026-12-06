#!/usr/bin/env bash
# 本地开发库的全量备份（pg_dump -Fc）+ 保留策略。
#
#   用法：devdb-backup.sh              # 备份一次
#         devdb-backup.sh --prune 14   # 备份后只保留最近 14 天的每日备份
#
# 备份落在仓库的 data/dbbackup/ 下（该目录已被 .gitignore 忽略，不会进版本库）。
# 容器名、库名、账号都能用环境变量覆盖，默认跟 dev.sh 用的开发库一致。
#
# ---------------------------------------------------------------------------
# 关于"保留策略"为什么默认不在保活脚本里跑
# ---------------------------------------------------------------------------
# 删旧备份需要**列目录**，而 launchd 的作业列不了 ~/Documents 下的目录
# （TCC 保护，见 devdb-keepalive.sh 里的说明）。所以：
#
#   * 备份（写文件）—— launchd 能做，交给每日定时任务；
#   * 清理（列目录 + 删文件）—— 在你自己的终端里跑 --prune，
#     那里有完整的文件访问权限。
#
# 别把这个动作交给 launchd，那会得到一个每次都失败又刷日志的作业。
set -uo pipefail

export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

CONTAINER="${CWQ_CONTAINER:-cwq-pg}"
PG_USER="${CWQ_PG_USER:-cwq}"
PG_DB="${CWQ_PG_DB:-cwq}"
LOG_DIR="${CWQ_LOG_DIR:-/Users/Shared/cwq/logs}"

# 备份目录的默认值得分两种情况：
#   * 这份脚本在仓库里（deploy/scripts/ 下）→ 落在仓库的 data/dbbackup，
#     跟着仓库走，最顺手；
#   * 这是装到 /Users/Shared/cwq 的副本 → launchd 传进来的 CWQ_BACKUP_DIR
#     才是准的（install.sh 注入的是仓库路径）；没传就落到内盘目录。
SELF_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -n "${CWQ_BACKUP_DIR:-}" ]; then
  BACKUP_DIR="$CWQ_BACKUP_DIR"
elif [ -d "$SELF_DIR/../../data" ]; then
  BACKUP_DIR="$(cd "$SELF_DIR/../.." && pwd)/data/dbbackup"
else
  BACKUP_DIR="/Users/Shared/cwq/backups"
fi

mkdir -p "$BACKUP_DIR" "$LOG_DIR"
LOG="$LOG_DIR/backup.log"

log() {
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" | tee -a "$LOG"
}

if ! docker inspect "$CONTAINER" >/dev/null 2>&1; then
  log "✗ 容器 $CONTAINER 不存在"
  exit 1
fi

DAY="$(date '+%Y%m%d')"
STAMP="$(date '+%Y%m%d-%H%M%S')"
DAILY="$BACKUP_DIR/cwq-$DAY.dump"
LATEST="$BACKUP_DIR/cwq-latest.dump"

if docker exec "$CONTAINER" pg_dump -U "$PG_USER" -d "$PG_DB" -Fc >"$DAILY" 2>>"$LOG"; then
  cp -f "$DAILY" "$LATEST" 2>/dev/null && log "✓ 每日备份：$DAILY"
  log "  · 最新副本：$LATEST"
else
  log "✗ 备份失败（pg_dump 报错见上）"
  exit 1
fi

# 可选：清理旧备份（要在有目录读权限的会话里跑，通常是你的终端）。
PRUNE=""
for arg in "$@"; do
  case "$arg" in
    --prune=*) PRUNE="${arg#--prune=}" ;;
    --prune)
      shift
      PRUNE="${1:-14}"
      break
      ;;
  esac
done

if [ -n "$PRUNE" ] && [ "$PRUNE" -gt 0 ] 2>/dev/null; then
  removed=0
  for f in $(ls -1t "$BACKUP_DIR"/cwq-*.dump 2>/dev/null | tail -n "+$((PRUNE + 1))"); do
    rm -f "$f" && removed=$((removed + 1))
  done
  log "  · 清理旧备份：删除 $removed 份（保留最近 $PRUNE 天）"
fi
