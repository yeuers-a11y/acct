#!/usr/bin/env bash
# =============================================================================
# cwq-cert-auto-fetch.sh —— 从证书源定时拉取 *.xins.live 通配符证书并安装
#
# 它补的是「取」这一段：原有的 cwq-cert-sync.sh 负责「校验 + 安装 + 重载」，
# 但取证书靠人/外部应用把文件 scp 到 /root/cert-drop/。本脚本从证书源的
# 固定下载链接取回证书与私钥，放进收件目录，再交给 sync 装上。
#
# **为什么链接是固定的、内容会变**：下载链接由第三方证书面板（老机上的 sas）
# 生成，URL 里带着不可猜的 token，内容是「该面板当前在用的」证书 ——
# 面板轮换证书后，同一个 URL 返回的就是新证书。所以「每天拉一次同一个 URL」
# 就等于「每天检查一次有没有新证书」，不需要面板额外提供轮换通知。
#
# 纪律（与 cwq-cert-sync.sh 同源，坏文件不会把线上打挂）：
#   1. 下载必须成功且是合法 PEM，否则不动现网
#   2. 证书与私钥必须成对（openssl 比对公钥）
#   3. SAN 必须覆盖 *.xins.live，且证书未过期
#   4. 与已装版本一致 -> 直接跳过（幂等，每天跑不会反复 reload）
#   5. 安装交给 cwq-cert-sync.service —— 它负责备份、nginx -t、失败回退
#
# 退出码：
#   0 —— 一切正常（含「无需更新」）
#   1 —— 下载或校验失败（现网证书原封不动）
set -uo pipefail

LOG_TAG="cwq-cert-auto-fetch"
LOG_FILE="${LOG_FILE:-/var/log/cwq-cert-auto-fetch.log}"

# ---- 可用环境变量覆盖 ----
if [[ -r /etc/default/cwq-cert-auto ]]; then
  # shellcheck disable=SC1091
  . /etc/default/cwq-cert-auto
fi

CERT_URL="${CERT_URL:-https://110.42.44.53:29653/down/bvt3UoUSFVQx.pem}"
KEY_URL="${KEY_URL:-https://110.42.44.53:29653/down/Ft93Z3yynCGI.pem}"
DROP_DIR="${DROP_DIR:-/root/cert-drop}"
CERT_DIR="${CERT_DIR:-/etc/nginx/ssl/acct.xins.live}"
SYNC_SERVICE="${SYNC_SERVICE:-cwq-cert-sync.service}"
BACKEND_DIR="${BACKEND_DIR:-/www/wwwroot/acct.xins.live/backend}"
CURL_TIMEOUT="${CURL_TIMEOUT:-30}"
# 证书源（老机上的宝塔面板）偶发在 TLS 握手阶段回 RST（curl: (35)
# Recv failure: Connection reset by peer），实测重发即可成功。
# 单次失败就告警会产生「误报」邮件，所以下载本身带重试。
CURL_RETRY="${CURL_RETRY:-3}"
CURL_RETRY_DELAY="${CURL_RETRY_DELAY:-5}"
# 证书源是老机上的**宝塔面板**，它用的是自签证书链（根 CN=堡塔）。
# 系统信任库不认它，所以把它的根证书固定下来用 --cacert 校验：
#   - 不固定 = 只能用 -k，等于放弃 TLS 校验；
#   - 固定     = 链仍被验证，且该根自签、有效期到 2033，够稳定。
# 根证书文件随本脚本一起部署在 /etc/cwq-cert-auto/ca.pem。
CA_FILE="${CA_FILE:-/etc/cwq-cert-auto/ca.pem}"
# 逃生口：宝塔重装导致根证书变了、下载一直失败时，人工临时置 1 跳过 TLS 校验。
# 内容本身仍有强校验（私钥配对 + Google 链验签 + SAN + 有效期），不是裸奔。
ALLOW_UNVERIFIED_TLS="${ALLOW_UNVERIFIED_TLS:-0}"

log() { printf '[%s] [%s] %s\n' "$(date '+%F %T')" "$LOG_TAG" "$*" >>"$LOG_FILE"; }

notify() {
  local subject="$1" body="$2"
  local py="$BACKEND_DIR/.venv/bin/python"
  [[ -x "$py" ]] || { log "WARN 找不到 $py —— 告警邮件未发出"; return 0; }
  "$py" - "$subject" "$body" <<'PY' >>"$LOG_FILE" 2>&1
import os
import sys

sys.path.insert(0, "/www/wwwroot/acct.xins.live/backend")
os.chdir("/www/wwwroot/acct.xins.live/backend")
from app.notify import events as notify_events

notify_events.dispatch("cert_expiry", sys.argv[1], sys.argv[2])
PY
  if [[ $? -ne 0 ]]; then
    log "WARN 告警邮件发送失败（已忽略）"
  else
    log "已发出告警邮件"
  fi
}

die() { log "FAIL $*"; notify "证书自动更新失败" "$*"; exit 1; }

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

# ---------------------------------------------------------------- 1. 下载
log "开始拉取证书（源：${CERT_URL}）"

CURL_CA_ARGS=()
if [[ "$ALLOW_UNVERIFIED_TLS" == "1" ]]; then
  log "WARN ALLOW_UNVERIFIED_TLS=1 —— 本次跳过证书源的 TLS 校验"
  CURL_CA_ARGS=(-k)
elif [[ -r "$CA_FILE" ]]; then
  CURL_CA_ARGS=(--cacert "$CA_FILE")
else
  die "证书源的 CA 文件不存在：${CA_FILE}（宝塔面板自签链；用 deploy/cert-auto/bt-panel-root-ca.pem 补上）"
fi

CURL_RETRY_ARGS=(--retry "$CURL_RETRY" --retry-delay "$CURL_RETRY_DELAY" --retry-all-errors)

curl -fsS --max-time "$CURL_TIMEOUT" "${CURL_RETRY_ARGS[@]}" "${CURL_CA_ARGS[@]}" -o "$TMP/fullchain.pem" "$CERT_URL" \
  || die "下载证书失败：${CERT_URL}（若源换了根证书，补 ${CA_FILE}；实在不行临时置 ALLOW_UNVERIFIED_TLS=1）"
curl -fsS --max-time "$CURL_TIMEOUT" "${CURL_RETRY_ARGS[@]}" "${CURL_CA_ARGS[@]}" -o "$TMP/privkey.pem" "$KEY_URL" \
  || die "下载私钥失败：$KEY_URL"

[[ -s "$TMP/fullchain.pem" ]] || die "下载到的证书文件为空"
[[ -s "$TMP/privkey.pem" ]]  || die "下载到的私钥文件为空"

# ---------------------------------------------------------------- 2. 校验
openssl x509 -in "$TMP/fullchain.pem" -out "$TMP/leaf.pem" 2>/dev/null \
  || die "证书解析失败（不是合法的 PEM 证书）"
[[ -s "$TMP/leaf.pem" ]] || die "证书解析后为空（文件损坏？）"

CERT_PUB=$(openssl x509 -in "$TMP/leaf.pem" -noout -pubkey 2>/dev/null)
[[ -n "$CERT_PUB" ]] || die "无法从证书里读出公钥 —— 拒绝安装"
KEY_PUB=$(openssl pkey -in "$TMP/privkey.pem" -pubout 2>/dev/null)
[[ -n "$KEY_PUB" ]] || die "私钥解析失败 —— 拒绝安装"
[[ "$CERT_PUB" == "$KEY_PUB" ]] || die "证书与私钥不配对（公钥不一致）—— 拒绝安装"

openssl x509 -in "$TMP/leaf.pem" -noout -checkend 0 >/dev/null 2>&1 \
  || die "源上的证书已过期 —— 拒绝安装"

SAN=$(openssl x509 -in "$TMP/leaf.pem" -noout -ext subjectAltName 2>/dev/null | tr -d ' ')
grep -q "DNS:\*\.xins\.live" <<<"$SAN" \
  || die "证书不含 *.xins.live（SAN=${SAN}）—— 拒绝安装"

END=$(openssl x509 -in "$TMP/leaf.pem" -noout -enddate | cut -d= -f2)
DAYS=$(( ( $(date -d "$END" +%s) - $(date +%s) ) / 86400 ))

# ---------------------------------------------------------------- 3. 幂等
if [[ -r "$CERT_DIR/fullchain.pem" && -r "$CERT_DIR/privkey.pem" ]] \
   && cmp -s "$TMP/fullchain.pem" "$CERT_DIR/fullchain.pem" \
   && cmp -s "$TMP/privkey.pem"  "$CERT_DIR/privkey.pem"; then
  log "源上的证书与当前已装版本完全一致 —— 无需更新（到期 ${END}，剩余 ${DAYS} 天）"
  exit 0
fi

log "发现新证书：到期 ${END}（剩余 ${DAYS} 天），SAN=$SAN —— 交给 $SYNC_SERVICE 安装"

# ---------------------------------------------------------------- 4. 安装
# 放进收件目录（sync 脚本认这两个文件名），再让 systemd 起 sync 单元。
# 用 systemctl 而不是直接调脚本：**同一个 service 不会被并发执行** ——
# path unit 的 inotify 触发与本脚本的显式触发撞在一起时，systemd 会串行化。
install -d -m 700 "$DROP_DIR"
install -m 644 "$TMP/fullchain.pem" "$DROP_DIR/fullchain.pem.new"
install -m 600 "$TMP/privkey.pem"  "$DROP_DIR/privkey.pem.new"
mv -f "$DROP_DIR/fullchain.pem.new" "$DROP_DIR/fullchain.pem"
mv -f "$DROP_DIR/privkey.pem.new"  "$DROP_DIR/privkey.pem"

if ! systemctl start "$SYNC_SERVICE"; then
  die "$SYNC_SERVICE 执行失败 —— 现网证书未变（详见 $LOG_FILE 与 journalctl -u ${SYNC_SERVICE}）"
fi

# ---------------------------------------------------------------- 5. 复核
if cmp -s "$TMP/fullchain.pem" "$CERT_DIR/fullchain.pem" \
   && cmp -s "$TMP/privkey.pem"  "$CERT_DIR/privkey.pem"; then
  log "OK 新证书已安装并重载 nginx（到期 ${END}，剩余 ${DAYS} 天）"
  exit 0
fi

die "sync 跑完了，但已装的证书与下载到的不是同一份 —— 请人工检查"
