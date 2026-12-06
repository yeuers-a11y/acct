#!/usr/bin/env bash
# 安装/卸载「本地开发库常驻」这一套：数据库保活 + 每日自动备份。
#
#   用法：devdb-install.sh              # 安装并立即生效
#         devdb-install.sh --uninstall  # 卸载（不动容器本身）
#
# ---------------------------------------------------------------------------
# 这一套到底解决什么
# ---------------------------------------------------------------------------
# 目标：机器重启之后，开发库（Postgres 容器 cwq-pg）自己回来，数据不丢，
# 并且每天有一份全量备份兜底。分三层：
#
#   1) 容器 `--restart unless-stopped`（已就位）：docker 守护进程会拉它。
#   2) OrbStack 登录自启（已就位）：机器重启后 docker 守护进程自己起来。
#   3) 本脚本装的 launchd 保活作业：兜住「容器被人 stop 了」「容器在跑但
#      数据库不接连接」「OrbStack 比作业起得晚」这三种没人管的情况。
#
# 另外加上每日 03:10 的自动备份，产物落在 data/dbbackup/（不进 git）。
#
# ---------------------------------------------------------------------------
# 为什么 launchd 作业的脚本放在 /Users/Shared/cwq 而不是仓库里
# ---------------------------------------------------------------------------
# macOS 的 TCC 会保护 ~/Documents 下的**文件内容**（能列目录，读内容被拒）。
# launchd 作业读不到仓库里的脚本，所以要把副本装到非受保护目录。
# 仓库里这份是"源"，装的时候拷过去；改逻辑请改仓库这份再重装。
set -uo pipefail

export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
INSTALL_DIR="/Users/Shared/cwq"
LOG_DIR="$INSTALL_DIR/logs"
AGENT_DIR="$HOME/Library/LaunchAgents"
UID_NUM="$(id -u)"

echo "仓库根：$REPO_ROOT"
echo "安装到：$INSTALL_DIR"

if [ "${1:-}" = "--uninstall" ]; then
  for label in com.cwq.devdb-backup.timer com.cwq.devdb-backup com.cwq.devdb-keepalive; do
    launchctl bootout "gui/$UID_NUM/$label" 2>/dev/null && echo "  · 已停用 $label"
    python3 -c "import os,sys; p=sys.argv[1]; os.path.exists(p) and os.remove(p)" \
      "$AGENT_DIR/$label.plist" 2>/dev/null
  done
  echo "卸载完成（容器本身仍在跑，数据没动）"
  exit 0
fi

mkdir -p "$INSTALL_DIR" "$LOG_DIR" "$AGENT_DIR"

for script in devdb-keepalive.sh devdb-backup.sh; do
  cp -f "$REPO_ROOT/deploy/scripts/$script" "$INSTALL_DIR/$script" || exit 1
  chmod +x "$INSTALL_DIR/$script"
  echo "  · 装好 $script"
done

# 保活作业：常驻循环，脚本自己会 sleep，退出即被拉起。
# 每日备份也由它负责 —— 这台机器上 launchd 的 StartCalendarInterval
# agent 加载会失败（Input/output error），StartInterval 正常，所以"到点
# 备份"放在脚本内部按小时判断，比另开一个定时作业省事也可靠。
cat >"$AGENT_DIR/com.cwq.devdb-keepalive.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.cwq.devdb-keepalive</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$INSTALL_DIR/devdb-keepalive.sh</string>
  </array>
  <key>WorkingDirectory</key><string>$INSTALL_DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>CWQ_CONTAINER</key><string>cwq-pg</string>
    <key>CWQ_BACKUP_DIR</key><string>$REPO_ROOT/data/dbbackup</string>
    <key>CWQ_BACKUP_SCRIPT</key><string>$INSTALL_DIR/devdb-backup.sh</string>
    <key>CWQ_LOG_DIR</key><string>$LOG_DIR</string>
  </dict>
  <key>StandardOutPath</key><string>$LOG_DIR/keepalive.out.log</string>
  <key>StandardErrorPath</key><string>$LOG_DIR/keepalive.err.log</string>
</dict>
</plist>
EOF

for label in com.cwq.devdb-keepalive com.cwq.devdb-backup com.cwq.devdb-backup.timer; do
  launchctl bootout "gui/$UID_NUM/$label" 2>/dev/null
done

launchctl bootstrap "gui/$UID_NUM" "$AGENT_DIR/com.cwq.devdb-keepalive.plist" && echo "  · 保活作业已启动"

echo
echo "看一眼状态："
echo "  launchctl list | grep com.cwq.devdb"
echo "  tail -f $LOG_DIR/keepalive.log"
