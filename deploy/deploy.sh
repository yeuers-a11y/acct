#!/usr/bin/env bash
# 发布脚本。五个铁律：
#   1. 先验证再切流量 —— 产物取不到就不重启
#   2. 备份上一版，回滚是改回来而不是重新编译
#   3. 表结构变更只由 Alembic 负责，迁移前必须先备份数据库
#   4. 备份失败就不迁移
#   5. 依赖与迁移的依据必须是**这一版**的代码，不是上一版留在现网的文件
#
# 第 6 条铁律（2026-10-20 补）：
#   6. **切换必须原子，被打断必须能退回去** —— 换产物是一次 rename，
#      不是「旧的让开、新的顶上」两次 rename；脚本全程有 trap，
#      出事把代码与前端产物换回上一版。
#      详见下面「出事时的自动回退」那一段。
#
# ---------------------------------------------------------------------------
# **第 1 条的铁律变了，闸门没变弱。**
# ---------------------------------------------------------------------------
# 原来这里是「git pull → pytest -q → pnpm build → 迁移 → 切产物 → 重启」，
# 也就是**生产机自己就是构建机**。实测（压测基线报告 2026-10-15）那条路径是
# 生产机上最重的一步：pytest.ini 默认 ``-n 6``，6 个并行 worker 各自要建一个
# 独立 PG 库（conftest 按 PYTEST_XDIST_WORKER 加库名后缀），再叠 pnpm install
# 与 vite build。它要求生产机常驻 Node.js / pnpm / pytest 三套只为发版存在的
# 工具链，还让发版尖峰有机会把机器压垮。
#
# 现在改成：CI（.github/workflows/ci.yml 的 build-artifacts job）出产物，
# 生产机只负责取产物 → 解包到暂存 → 装运行时依赖 → 迁移 → 切产物 → 重启。
#
# 顺序里的**「解包到暂存」是第 5 条铁律的兑现方式**，2026-10-18 之前它不存在，
# 于是装依赖与迁移读的都是现网里上一版留下的文件。详见第 3 步的说明。
#
# **「先跑测试再切流量」并没有被削弱，只是闸门换了位置。** build-artifacts
# job 的 ``needs: [backend, frontend]`` 意味着：产物存在 = 后端全量 pytest
# 与前端测试/构建都已通过。所以这里的「取产物」就是新的闸门 ——
# **取不到就 exit 1，什么都不动**。backend job 里那道「护栏必须真的被执行」
# 和「用例数下限」的校验，同样因为这条 needs 而成为上线前置条件。
#
# **部署机不再需要** node / pnpm / pytest / postgresql-client 之外的构建工具：
# 只有 pg_dump（备份用）与 git（可选，仅用于记录版本）还需要。
set -euo pipefail

# ---------------------------------------------------------------------------
# 脚本自身的目录：**必须在任何 cd 之前定死**。
# ---------------------------------------------------------------------------
# 为什么要专门记这个：后面要找 unit 模板（deploy/systemd/）时，用的曾经是
# ``$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/systemd``。那个写法**在调用
# 时刻**才求值，而 `dirname` 拿到的是**相对路径**时（`bash ./deploy.sh`），
# `cd . && pwd` 落到的是**当时的工作目录** —— 脚本第 3 步 `cd "$APP"`、
# 第 4 步 `cd "$APP/backend"` 早就把 CWD 改掉了，于是它去找的是
# ``$APP/backend/systemd``（不存在）。
#
# 后果不是「unit 没装上」这么轻描淡写的一件事：
#   * 调度看门狗的 timer 装不上 —— 外部调度服务停掉时没有任何通知；
#   * **每日备份的 timer 在全新主机上装不上** —— 而它装不上时**不报错**
#     （老主机上旧 unit 还在，enable 照样成功），于是那台机器从上线起
#     就一直没有自动备份，直到有人手工发现。
#     2026-10-20 生产上就撞上了：发布日志说「定时备份已启用」，而
#     /etc/systemd/system 里那个 unit 的时间戳还是前一天的 —— 它压根没被
#     重装过，只是碰巧还在。
#
# 绝对路径调用时这个写法恰好是对的，所以沙箱（用绝对路径）一直是绿的，
# 缺陷只在生产上以相对路径调用时才现形。修法是**一次定死、提前取**：
# 此刻 CWD 还是调用者所在目录，`dirname ./deploy.sh` 解析出来的就是脚本
# 真正所在的地方。
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

APP=${APP_DIR:-/opt/cwq}
# 服务账号：产物解压之后归位给谁。跟 unit 文件里的 User= 保持一致。
: "${SERVICE_USER:=cwq}"
# 定时备份的关停标记。存在即不启用（详见 enable_backup_timer 里的说明）。
: "${BACKUP_TIMER_OFF_MARKER:=$APP/.backup-timer-off}"
# unit 与备份的落地位置。参数化的理由不是洁癖：沙箱演练以非 root 身份跑，
# 往 /etc/systemd/system 与 /opt/cwq/backups 写都会 Permission denied，于是
# enable_backup_timer 直接 return 1 —— 而它以前没有任何断言，这个失败
# 一直没人看见。与 APP_DIR / ARTIFACT_DIR 同一套做法。
: "${SYSTEMD_UNIT_DIR:=/etc/systemd/system}"
# **默认必须是 ``$APP/backups``，不能是写死的 /opt/cwq/backups**。
#
# **为什么**：备份 unit 的模板里写的是 /opt/cwq/backups，而渲染时先替换
# ``/opt/cwq/backups`` → ``$BACKUP_DIR``、再替换 ``/opt/cqw`` → ``$APP``。
# 于是**装出来的 unit 实际写的是 ``$APP/backups``**（第二段替换把第一段的结果
# 又吃了一遍）。而体检那一步查的是 ``$BACKUP_DIR`` 的**原值** —— 默认的
# /opt/cwq/backups 永远是空的。
#
# **后果**：每次发版都报一句「备份目录里一个备份产物都没有 —— 定时备份可能从未
# 成功跑过」，而备份**每天都在产出**（十几 MB 的 db-*.sql）。误报一次还能忍，
# 天天误报就等于教人忽略这条告警 —— 真出事了也不会有人看。
#
# **判据**：体检要查**备份真正落地的地方**，不是某个写死的默认路径。
# 运维显式给了 BACKUP_DIR 就用它（那条 unit 就真的写那儿），没给就查
# ``$APP/backups`` —— 那才是 unit 实际写的地方。
: "${BACKUP_DIR:=$APP/backups}"
# --------------------------------------------------------------------------
# 站点级发布参数（可选）
# --------------------------------------------------------------------------
# **为什么要有这个文件。** 动静分离那几个值（静态基址、API 基址…）是**站点级**
# 的属性 —— 每次发布都得一样。但它们现在只能靠传环境变量带进来，而发布是
# 别人（脚本、CI、运维）触发的：漏传一次，产物就退回同源部署
# （资源地址从 CDN 域名变回源站）。那个失败**不报错**：页面照样能用，
# 只是静态资源又从源站出带宽 —— 于是「动静分离开着」这件事悄悄没了。
#
# 所以：**站点级的值写在站点目录里的一个文件里**，发布时读它。
# 显式传进来的环境变量仍然优先（`: "${VAR:=...}"` 的语义不变）——
# 临时换一次基址不用改文件。
#
# 文件不存在就是「什么都不配」= 原来的同源部署，行为逐字不变。
# 格式就是 shell 变量赋值（每行一个），不执行任何逻辑。
if [[ -f "$APP/.deploy.env" ]]; then
  # shellcheck disable=SC1090
  . "$APP/.deploy.env"
  # 这里不能用 log() —— 它定义在下面，而本段必须在那几个 : "${...:=}" 之前跑完。
  echo "[$(date '+%F %T')] 已读取站点级发布参数：$APP/.deploy.env"
fi
# --------------------------------------------------------------------------
# 动静分离：这份部署的「静态走 CDN、动态留源站」参数
# --------------------------------------------------------------------------
# **默认值 = 同源部署**，也就是「什么都不配就什么都不变」：
#   CWQ_API_BASE   —— API 在哪。默认 /api（源站同源）。
#   CWQ_ASSET_BASE —— 静态资源（JS/CSS）在哪。默认 /（源站同源）。
#   CWQ_ORIGIN     —— 源站地址。给了就把 runtime-config.js 的引用写成
#                     **源站的绝对地址**（页面托管在别处时需要）。
#
# 这三个值**不写进构建产物**：CI 每个 commit 只构建一份产物，同一份产物要能
# 装到不同环境（生产 / 预发 / 本地）。烤进产物等于「换环境要重新构建」，
# 而发布流程的约定是「取产物 → 装上去」。所以它们在**发布时**写进
# dist/runtime-config.js（见下面第 5 步的「装配运行时配置」）。
#
# **CDN 形态怎么填**（以静态资源挂 CDN、页面与 API 留在源站为例）：
#   CWQ_ASSET_BASE=https://cdn.example.com/
#   CWQ_ORIGIN=https://acct.example.com
# 此时页面与 API 同源 → **后端不需要开 CORS**；只有 CDN 上的 ES module
# 需要跨域响应头（nginx 的 /assets/ 已经带上了）。
: "${CWQ_API_BASE:=/api}"
: "${CWQ_ASSET_BASE:=/}"
: "${CWQ_ORIGIN:=}"
# 静态资源是否上传到 OSS（CDN 的源站）。**默认不传** —— 多数形态用「CDN 回源」
# 就行，源站每个文件只回源一次，带宽已经省下来了。开这个开关意味着
# 「源站一个静态字节都不出」。
: "${CWQ_CDN_UPLOAD:=0}"
KEEP=3
# 分支不写死（仓库默认分支改名时，写死的名字会让发布脚本在 ``set -e`` 下
# 直接失败 —— 而那是最不该失败的时候）。发布模式不再 checkout 分支，
# 这个变量保留是为了 ``--check-only`` 与运维排查时仍能回答「现在跑的是哪条线」。
: "${DEPLOY_BRANCH:=}"
BRANCH="$DEPLOY_BRANCH"
RELEASES="$APP/.releases"

# ---------------------------------------------------------------------------
# 产物从哪来
# ---------------------------------------------------------------------------
# 默认用 GitHub CLI 从 Actions 拉本次 commit 的产物。装 gh 并登录一次
# （GH_TOKEN 环境变量，或 ``gh auth login``）即可。
#
# **可以完全绕开 gh**：把三个文件（两个 tar.gz + manifest.txt + SHA256SUMS）
# 下载到任意目录，然后用 ``ARTIFACT_DIR`` 指过去。这条路径让部署可以
# 走内网镜像、对象存储、或人工上传 —— 脚本不关心来源，只校验产物本身。
: "${ARTIFACT_DIR:=}"
: "${REPO:=$(cd "$APP" 2>/dev/null && git config --get remote.origin.url || echo '')}"

# ARTIFACT_REF 决定「取哪条线上的 CI 产物」。
#
# **它以前是个死变量。** 原先这里写死 ``:=main``，但下面 fetch_artifacts
# 里那两条 gh 命令**都没带 --branch / --ref**，于是 gh 取的是「仓库默认
# 分支的最近一次运行」。ARTIFACT_REF 只出现在一行 log 里 —— 设成什么、
# 甚至不设，取到的产物都一样。
#
# 后果不是取不到产物，而是**取到另一条线的产物却不报错**：默认分支刚跑完
# 一次 CI，而你要发的是别的分支，脚本会安安静静把默认分支那份装上去。
# 发布脚本里最不能出的错就是这种「装上了、但装的不是你要的那个」。
# （本仓库当时就没有 main 分支 —— 这个默认值从一开始就是错的。）
#
# 所以：值必须真的传进 gh 命令，且默认值不再写死。写死的分支名在换默认
# 分支时会静默指向错误的产物；这里从远端问出默认分支，问不出来就要求
# 操作者显式给，不猜。ARTIFACT_DIR 那条路不经过 gh，不需要这个值。
# 显式给 ARTIFACT_REF 就用它；否则从远端问默认分支。
# 只在走 gh 路径时才问：ARTIFACT_DIR 那条路压根不经过 gh，为了一个用不上的值
# 多打一次网络请求没有意义（离线环境还会平白卡住）。
if [[ -z "$ARTIFACT_DIR" ]]; then
  : "${ARTIFACT_REF:=$(gh repo view "$REPO" --json defaultBranchRef -q .defaultBranchRef.name 2>/dev/null || echo '')}"
fi

log() { echo "[$(date '+%F %T')] $*"; }

die() { echo "[$(date '+%F %T')] ❌ $*" >&2; exit 1; }

# ---------------------------------------------------------------------------
# 目标机守卫：本项目只在 43.138.178.174 上部署
# ---------------------------------------------------------------------------
# **为什么要有这道闸**：本项目历史上部署过三台机器 ——
#   8.155.171.57（旧机，与 tax/work/ai 等 9 个子域共用的宝塔主机）
#   110.42.44.53（更早的一版，/opt/cwq 布局）
#   43.138.178.174（当前唯一生产机）
# 前两台已经在 2026-10-24 清理完毕：代码、数据库、systemd unit、
# nginx 站点配置全部移除，站点域名 acct.xins.live 已由 CDN（ESA）回源到
# 新机。两台旧机上还跑着本项目的话会出现两个要命的后果：
#   * **两边同时领调度任务**（scheduler tick）—— 同一张待办被跑两遍；
#   * **两边各自推进自己的库** —— 数据分叉，之后无论回滚到哪台都是错的。
#
# 这道闸把「部署到旧机」从「能跑但危险」变成「直接失败」。
# 判据用**公网出口 IP**，不是 hostname 也不是内网地址：
#   * hostname 会随云厂商改（老机是 iZf8zah6zow0n8277dekxvZ，新机是 VM-0-15-debian），
#     拿它当判据等于「换个名字就绕过闸门」；
#   * 内网地址在 NAT 后面拿不到，而出口 IP 才是这台机对外的身份。
# 出口 IP 取法：优先读本机网卡上的 IPv4（快、离线可用），
# 取不到再退到向外部服务问一次（慢、可能不通）。
#
# **沙箱与测试怎么办**：deploy/tests/test_deploy.sh 在沙箱里以非 root 身份跑，
# 那台机器的出口 IP 当然不是生产机。所以闸门可以被显式关掉：
#   CWQ_ALLOW_ANY_HOST=1 deploy.sh     —— 只在沙箱/演练环境用。
# 生产环境**不要**设这个变量；它存在的唯一目的是让本地演练能跑通。
#
# 另有一个「授权标记文件」的机制：目标机上放一个
#   /etc/cwq-deploy-target
# 内容是本机被授权的 IP。存在且与出口 IP 一致 → 放行。
# 这样「谁是生产机」这件事**写在目标机自己的磁盘上**，
# 而不是散落在发布脚本的参数里 —— 换机器时改这一个文件即可，
# 不用改代码，也改不漏（代码里的名单与实际部署可以各说各话）。
: "${CWQ_DEPLOY_TARGET_FILE:=/etc/cwq-deploy-target}"
: "${CWQ_ALLOW_ANY_HOST:=0}"
# 已下线的机器。写在这里是**第二道**防线 —— 第一道是标记文件。
# 清理已经做完，但名单留着：万一将来有人把旧机的快照恢复回来，
# 或者手动重建目录，这道名单会拦住发布。
CWQ_RETIRED_HOSTS="8.155.171.57 110.42.44.53"

# 本机对外的 IPv4。
#
# **必须用公网出口 IP，不能用网卡上的地址。** 云主机普遍是 NAT 布局：
# 网卡上只有内网地址（当前生产机是 10.1.0.15），而它对外的身份是
# 弹性公网 IP（43.138.178.174）。拿网卡地址当判据的话：
#   * 新机上算出来是 10.1.0.15，与授权标记永远对不上 —— 合法发布被误杀；
#   * 老机上算出来也是内网地址，**认不出它是 8.155.171.57** ——
#     那正是这道闸最该拦住的那一台。
#
# 所以顺序是：**先问外部服务拿出口 IP**（这就是本机对外的身份），
# 拿不到再退回网卡地址（这时至少能拦住「网卡上就是公网 IP」的老机形态）。
#
# 外部服务**要多试几个**：单一站点不通就整条守卫失效了 ——
# 实测 api.ipify.org 在当前生产机上不通（DNS 能解析，但连接无响应），
# 而 ifconfig.me / checkip.amazonaws.com / ipinfo.io 都正常。
#
# **CWQ_HOST_IP 可以显式指定**：沙箱里 curl 是桩（记录调用用的），
# 拿不到真 IP；测试要验「识别成某台机时的行为」就得能注入。
# 注入只影响这一处判据，不影响脚本的其他行为。
#
# **但它是个逃生口，所以必须出声。** 这一处判据就是目标机守卫的**全部依据**：
# 注成被授权的 IP（43.138.178.174），标记文件那道与内置名单那道就都过了 ——
# 于是「以为在 A 机、实际在 B 机」（两个库各自推进、调度任务被领两遍）
# 又被放行了一次。豁免本来就设计成安静放行的，而这一条安静不得。
# 它已登记在 backend/app/core/escape_hatches.py 的部署侧逃生口清单里。
#
# **告警必须走 stderr。** 这个函数的返回值是被
# ``this_ip="$(host_public_ip)"`` **命令替换**接走的 —— 而 ``log`` 写的是
# stdout，一行告警会被一起捕获进 ``this_ip``，于是判据变成
# 「告警文字 + IP」，标记文件比较必然不符，**生产机被误拦**。
# （实测踩过：目标机守卫那一节 4 条用例当场变红，症状正是「生产机被误拦了」。）
host_public_ip() {
  if [[ -n "${CWQ_HOST_IP:-}" ]]; then
    echo "[$(date '+%F %T')] ⚠️  CWQ_HOST_IP=${CWQ_HOST_IP} —— 目标机身份判据被注入（仅限沙箱/演练）" >&2
    printf '%s' "$CWQ_HOST_IP"
    return 0
  fi
  local ip=""
  for u in https://ifconfig.me/ip https://checkip.amazonaws.com https://ipinfo.io/ip https://api.ipify.org; do
    ip=$(curl -s --max-time 5 "$u" 2>/dev/null | tr -d '[:space:]' | head -c 64)
    # 只要拿到像 IPv4 的东西就停手。
    if [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
      printf '%s' "$ip"
      return 0
    fi
  done
  # 外部查询全失败：退回网卡地址（可能是内网，也可能是老机那种直连公网）。
  ip=$(ip -4 -o addr show 2>/dev/null | awk '{split($4,a,"/"); if (a[1] !~ /^127\./ && a[1] != "") {print a[1]; exit}}' || true)
  printf '%s' "$ip"
}

check_deploy_target() {
  # 沙箱/演练：显式放行。
  [[ "$CWQ_ALLOW_ANY_HOST" == "1" ]] && {
    log "  ⚠️  CWQ_ALLOW_ANY_HOST=1 —— 跳过目标机校验（仅限沙箱/演练）"
    return 0
  }

  local this_ip=""
  this_ip="$(host_public_ip)"

  # ---- 第一道：下线主机名单。**永远先查这一道** ----
  #
  # 为什么不能被标记文件绕过：标记文件是「这台机被授权了」的意思，
  # 而下线名单是「这台机明确不许发布」。万一有人把生产机的标记文件
  # 拷到老机上（或者从快照里恢复出一份），先查下线名单才能拦住。
  # **授权不能推翻禁令。**
  local retired
  for retired in $CWQ_RETIRED_HOSTS; do
    if [[ -n "$this_ip" && "$this_ip" == "$retired" ]]; then
      die "本机（${this_ip}）是已下线的老生产机 —— acct.xins.live 已迁至 43.138.178.174。
     在这里发布会让两个库各自推进、调度任务被领两遍。
     本项目只在 43.138.178.174 上部署。"
    fi
  done

  # ---- 第二道：本机身份必须能被确认 ----
  #
  # **这一道是第三道（标记文件）的前提。**
  #
  # 原来的比较写成 ``[[ -n "$this_ip" && "$authorized" != "$this_ip" ]]`` ——
  # ``this_ip`` 为空时整个比较被**短路跳过**，于是代码直接打印
  # 「目标机授权标记：xxx ✅」并放行。
  #
  # 那个空值不是理论上的：host_public_ip 的四个查询站点全不通**是实测过的**
  # （api.ipify.org 在当前生产机上不通），而网卡上没有非回环 IPv4 的机器
  # （NAT + 只留 lo 的容器）也确实存在。两者同时发生 → this_ip 为空 →
  # **只要 /etc/cwq-deploy-target 存在且内容非空，任何机器都能过这道闸**。
  #
  # 而这道闸拦的正是「部署到旧机 → 两个库各自推进、调度任务被领两遍」
  # （文件头那份清单）。**认不出本机身份，就不能谈「标记文件说了算」** ——
  # 那正是 fail-open。
  #
  # 沙箱演练的出口：CWQ_ALLOW_ANY_HOST=1（脚本开头那道闸已经处理）。
  if [[ -z "$this_ip" ]]; then
    die "认不出本机出口 IP（ifconfig.me / checkip.amazonaws.com / ipinfo.io /
     api.ipify.org 都不通，且网卡上没有非回环 IPv4）—— **无法确认本机身份**，拒绝发布。
     这道闸拦的是「以为在 A 机、实际在 B 机」：两个库各自推进、调度任务被领两遍。
     要发布就在目标机上放好 ${CWQ_DEPLOY_TARGET_FILE}（内容为该机 IP），
     并确认这台机能查得到自己的出口 IP；
     沙箱演练可用 CWQ_ALLOW_ANY_HOST=1 跳过本检查。"
  fi

  # ---- 第三道：目标机授权标记 ----
  #
  # 标记文件写着本机被授权的 IP，且必须与本机出口 IP 一致。
  # 内容不一致说明标记文件过期了 —— 那正是「以为在 A 机、实际在 B 机」的场景，
  # 必须拦下来，而不是「标记文件说了算」。
  if [[ -r "$CWQ_DEPLOY_TARGET_FILE" ]]; then
    local authorized
    authorized="$(tr -d '[:space:]' < "$CWQ_DEPLOY_TARGET_FILE")"
    if [[ -z "$authorized" ]]; then
      die "${CWQ_DEPLOY_TARGET_FILE} 是空的 —— 目标机授权标记无效，拒绝发布。
     写上本机被授权的 IP（当前生产机是 43.138.178.174），或删掉该文件改用内置名单。"
    fi
    if [[ "$authorized" != "$this_ip" ]]; then
      die "目标机授权标记与本机不符：${CWQ_DEPLOY_TARGET_FILE} 写的是 ${authorized}，本机出口 IP 是 ${this_ip:-未知}。
     这是「以为在 A 机、实际在 B 机」的场景 —— 拒绝发布。
     确认要在本机部署，就改该文件的内容；不是本机就别在这跑。"
    fi
    log "  目标机授权标记：${authorized} ✅"
    return 0
  fi

  # ---- 第四道：没有标记文件时退回内置名单 ----
  if [[ "$this_ip" != "43.138.178.174" ]]; then
    die "本机出口 IP 是 ${this_ip:-未知}，不是生产机 43.138.178.174 —— 拒绝发布。
     本项目只在 43.138.178.174 上部署。沙箱演练可用 CWQ_ALLOW_ANY_HOST=1 跳过。"
  fi

  log "  目标机校验：本机 ${this_ip} ✅"
}

check_deploy_target

# ---------------------------------------------------------------------------
# 应用根目录：只能是 /opt/cwq（除非显式放行）
# ---------------------------------------------------------------------------
#
# **为什么这条要在这里挡，而不是「装完再说」。**
#
# nginx 的 root 是**写死**的：``root /opt/cwq/frontend/dist;``
# （deploy/nginx/acct.xins.live.conf:272、deploy/nginx/cwq.conf:295）。
# deploy.sh 只会把 systemd unit 里的 /opt/cwq 渲染成 $APP
# （render_unit），**nginx 配置不在那个渲染范围内** ——
# 于是 APP_DIR 一换，systemd unit 与 $APP/frontend/dist 都切到新目录，
# 而 **nginx 仍然服务旧目录** → 线上跑的是**上一版前端**
# （表现是「界面看着没变」），若 /opt/cwq 已经不在了则整站静态资源 404。
#
# 而发布**照样会打印「✅ 发布完成」** —— 因为体检只打后端
# （/api/health），从不取一次前端首页。
#
# 为什么不干脆把 nginx 配置也纳入渲染范围（那样就不用挡）：
#   * 这台机上 acct.xins.live 有**两份**落点（/etc/nginx/conf.d/ 与宝塔的
#     /www/server/panel/vhost/nginx/），装错地方就是两个 server_name
#     相同的 server 块 —— nginx 会报 conflicting server name 而起不来；
#   * 这台机同时跑着另外 11 个子域与 3 个 Docker 容器，
#     让发布脚本去改全局 nginx 配置的爆炸半径太大。
# 所以这里选**明确地拒绝**，而不是「看着发布成功」。
#
# **第二台机器**（ARCHITECTURE §11.7.9 提到的那种：应用根放在别处、
# nginx 已按本机布局手工配好）用 CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1 放行 ——
# 名字与 CWQ_ALLOW_ANY_HOST=1 同一套风格。
# ---------------------------------------------------------------------------
: "${CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR:=0}"
if [[ "$APP" != "/opt/cwq" ]]; then
  if [[ "$CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR" == "1" ]]; then
    log "  ⚠️  CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1 —— 放行非标准应用根 ${APP}"
    log "     nginx 的 root 写死在 /opt/cwq/frontend/dist，**不会**跟着渲染。"
    log "     请确认这台机器的 nginx 已经指向 ${APP}/frontend/dist（发布后的体检会验）。"
    # **只给放行开关是不够的**：APP 默认是 /opt/cqw，不给 APP_DIR 的话脚本会
    # 在第 3 步去找 /opt/cwq/backend/.env —— 找不到就中止（现网毫发无损，但
    # 白跑一趟，而且报错那句话说的是「找不到 .env」，没指向真正的原因）。
    if [[ -z "${APP_DIR:-}" ]]; then
      log "     ⚠️  没给 APP_DIR —— APP 用的还是默认值 /opt/cwq。"
      log "        本机的应用根是 ${APP}，请把 APP_DIR=${APP} 一起给上。"
    fi
  else
    die "APP_DIR=${APP} 不是 /opt/cwq —— 拒绝发布。
     nginx 的 root 写死在 /opt/cwq/frontend/dist（deploy/nginx/*.conf），
     换根目录后 nginx 会继续服务旧目录：线上跑的是上一版前端（表现为「界面看着没变」），
     而发布**照样会打印「✅ 发布完成」**。
     第二台机器（nginx 已按本机布局手工配好）要把**两个变量都给**：
       APP_DIR=/本机应用根 CWQ_DEPLOY_ALLOW_NONSTANDARD_APP_DIR=1 deploy.sh
     **两个都要给**：只给放行开关的话 APP 仍然是 /opt/cwq，脚本会在第 3 步
     找不到 .env 而中止（现网毫发无损，但白跑一趟）。
     **现网代码、前端产物与服务均未改动。**"
  fi
fi

# ---------------------------------------------------------------------------
# 出事时的自动回退（trap）
# ---------------------------------------------------------------------------
# 脚本原来**一个 trap 都没有**（``grep -n 'trap' deploy.sh`` 零命中）。
# 发布被打断时（SSH 断连、systemd TimeoutStartSec、Ctrl-C），脚本停在半路，
# 而现网停在半路的状态是：
#   * 前端：旧的让开了、新的还没顶上 → **整站 404**（不是「旧版」，是「没有」）；
#   * 后端：tar 解到一半 → 旧代码与新代码混在一起；
#   * 库：可能已经迁了一半。
# 下面这套 trap 把「停在哪一步」变成「回到哪一步」。
#
# **回退的范围是刻意划的**：代码与前端产物回退（无损、几秒），
# **库不回退**。库的回退是「把 dump 灌回去」，而 db_backup.py 的
# --restore 是**往一个空库里灌**（pg_dump 的 plain 格式不带 DROP，
# 往现有库上灌会撞 "relation already exists"）—— 真要回退必须先清空
# schema，那是一次不可逆的、会把备份之后的写入全部丢掉的操作，
# 不该由脚本在失败现场自动做。脚本只把该做的命令原样打出来。
#
# 回退到什么程度由 ROLLBACK_SCOPE 决定（每个阶段自己开/关）：
#   none     —— 不回退（服务已经起来了：新版本已经上线，回退是另一件事）
#   frontend —— 回退前端产物
#   code     —— 回退前端产物 + 后端代码
#
# **依赖（.venv）的回退不在 ROLLBACK_SCOPE 里**，它有自己的判据 ——
# 「现网代码此刻是旧版还是新版」，见 code_is_old_version 的注释。
ROLLBACK_SCOPE=none
VENV_SNAPSHOT_DIR=""     # 现网 venv 的快照目录（空 = 没快照，不需要回退）
FRONT_PREV_LINK=""     # 切换前 dist 软链指向的相对路径（空 = 之前不是软链）
FRONT_PREV_DIR=""      # 切换前 dist 是真实目录时的落点（首次改造用）
DB_MIGRATED=0          # 迁移是否已经成功过（决定回退报告里怎么措辞）
SCHEMA_REV=""          # 迁移之后的 alembic revision（失败报告里说清「库到哪了」）
SCHEMA_REV_BEFORE=""   # 迁移**之前**的 revision（判「这次迁移到底动没动库」）
# 服务**有没有被碰过**（restart/stop/start 之后置 1）。
# 失败报告要说「服务现在是停的、socket 仍在监听 ⇒ 现象是 504 不是 502」，
# 但那句话**只在真的碰过服务时才有意义** —— 预检失败那种形态服务一秒都没停。
SERVICE_TOUCHED=0
# 现网后端代码**有没有已经被换成新版**：
#   0 = 还没覆盖（或覆盖失败）⇒ 现网代码仍是旧版
#   1 = 覆盖成功             ⇒ 现网代码已是新版
# 依赖回退的判据靠它 —— 理由见 code_is_old_version。
CODE_SWITCHED=0

# 原子换软链：一次 rename(2)，中间没有「目标不存在」的窗口。
#
# **不用 `ln -sfn`**：它是 unlink + symlink 两步，两步之间链接是空的 ——
# 正是这里要消灭的那种窗口。
# **不用裸 `mv`**：目标是**指向目录的软链**时，BSD 与 GNU 的 mv 都会把源
# 移进那个目录里（落成 dist/dist/index.html），而不是替换掉软链 ——
# 本脚本原来踩的就是这一类坑的同类。
# GNU 用 `mv -T`（--no-target-directory），BSD 用 `mv -h`：两者都是
# 「把源改名覆盖到目标上」，一次 rename，原子。
atomic_symlink_swap() {
  local target="$1" link="$2"
  local tmp="${link}.swap.$$"
  rm -f "$tmp"
  ln -s "$target" "$tmp"
  if mv -T "$tmp" "$link" 2>/dev/null; then
    return 0
  fi
  mv -h "$tmp" "$link"
}

rollback_frontend() {
  # 情形一：旧布局转换到一半（真实目录已经挪走、软链还没就位）
  if [[ -n "${FRONT_PREV_DIR:-}" && -d "${FRONT_PREV_DIR}" && ! -e "$APP/frontend/dist" ]]; then
    log "  ↩ 回退前端：把真实目录搬回原位（${FRONT_PREV_DIR}）"
    mv "${FRONT_PREV_DIR}" "$APP/frontend/dist" && FRONT_PREV_DIR=""
    return $?
  fi
  # 情形二：正常布局 —— 把软链指回上一版（同样是一次 rename，仍然原子）
  if [[ -n "${FRONT_PREV_LINK:-}" ]]; then
    log "  ↩ 回退前端：dist 软链指回 ${FRONT_PREV_LINK}"
    atomic_symlink_swap "${FRONT_PREV_LINK}" "$APP/frontend/dist"
    return $?
  fi
  return 0
}

# ---------------------------------------------------------------------------
# 「回退库」的**完整可执行**流程（打印用）
# ---------------------------------------------------------------------------
#
# **为什么不能只打印一行 ``db_backup.py --restore --file <dump>``。**
#
# dump 是 ``pg_dump --format=plain`` 且**不带 --clean**
# （backend/scripts/db_backup.py 的 dump_command），里面全是 ``CREATE TABLE``。
# 往一个**已经有数据**的库里灌会撞 ``relation "xxx" already exists``；
# 而恢复命令带 ``--single-transaction`` 与 ``ON_ERROR_STOP=1``
# → 首个错误就**整份**恢复回滚，**一张表都灌不进去**，退出码非零。
#
# 仓库自己的测试注释写的就是这件事
# （backend/tests/test_db_backup_restore.py：「真实恢复就是往空库里灌。
# 往一个已经有数据的库里灌会撞 CREATE TABLE already exists」）。
#
# **还有第二个、更隐蔽的理由（2026-10-25 补）：库里若已经有 schema，
# entry 侧的一整排触发器就在位上。**
#
# 审计报告 §3.15 新加了一条库层护栏：「已记账凭证的分录不许增删改」，
# 它挂在 entry 的 BEFORE INSERT/UPDATE/DELETE 上 —— 而**恢复就是往库里
# 插 entry 行**。往一个**触发器已经武装**的库里灌数据，entry 侧的触发器
# 都会响：实测先撞上的是 fn_entry_sync（它要按 voucher_id 回查凭证，
# 而凭证行还没灌进来 → 报「凭证不存在」），已记账护栏紧随其后。
# 两者都会让整份恢复回滚（psql --single-transaction → 一张表都灌不进去）。
#
# 而正常的 plain 格式 dump **不会**踩到这一条 —— pg_dump 把**触发器放在
# 数据段之后**才装，灌数据时护栏还没装上。所以这条性质是「pg_dump 的格式
# 约定」托着的，不是碰巧没撞上。哪天有人图省事改成 --data-only 灌进现成的库，
# 退路就会在**真出事的那天**才断 —— 而这是系统唯一的退路。
#
# 于是照抄那一行命令的运维只会得到一次「恢复失败」，而真正的退路
# （清空 schema 再灌）会丢掉备份之后的全部写入 —— 脚本必须把**两步**
# 都写出来，并把「不可逆」说清楚。
#
# **清空 schema 这一步不自动执行**：它会丢数据，不该由脚本在失败现场
# 替运维做这个决定。脚本只负责把能抄的命令原样打出来。
print_db_restore_procedure() {
  local dump="$1"
  log "       步骤 1：清空 public schema（**不可逆** —— ${dump} 之后的写入全部丢失）"
  log "         cd $APP/backend && .venv/bin/python $APP/deploy/scripts/db_schema_reset.py"
  log "       步骤 2：把 dump 灌回去（**这一步会把 schema 对齐到当前版本**）"
  log "         cd $APP/backend && .venv/bin/python scripts/db_backup.py --restore --file ${dump}"
  log "       （步骤 1 会把 schema 上的授权一并丢掉，灌完之后要重新确认账号权限）"
  log "       （步骤 2 的退出码 4 = **数据回来了但 schema 没对齐**：护栏没在位，必须人工补迁移）"
  # 为什么步骤 2 要提「对齐 schema」：护栏（entry 的行号唯一约束、
  # 「已记账凭证的分录不许增删改」那条触发器）是**迁移**带上去的，不是 dump
  # 里自带的 —— dump 只记录「备份那一刻库里有什么」。恢复一份迁移之前的备份，
  # 库里就没有护栏，而 psql 退出码是 0（成功）、日志里一句提示都没有。
  # 于是恢复出来的库**看着是好的**，而 §3.15 的三层保护在里面全部失效
  # （实测能静默改掉一张已记账凭证的金额、能让重复行号入库，且借贷仍然平）。
  # 所以恢复命令把「schema 在 head」并进了成功判据：对不上就是非零退出。
}

# ---------------------------------------------------------------------------
# 「库已经前进，而现网跑的还是上一版」—— 这两件事必须分开说
# ---------------------------------------------------------------------------
#
# trap 里那段「库已迁移，不要直接重启服务」只在**代码被回退**之后才打
# （ROLLBACK_SCOPE=code）。但迁移之后的**两道新闸**（启动预检、套接字检查）
# 失败时，现网代码根本没被换过 —— trap 走的是「发布已生效」那条分支
# （ROLLBACK_SCOPE 仍是 none），于是那句警告**永远不打印**。
#
# 而那正是最需要它的时刻：库已经前进到新 revision，跑着的还是上一版代码，
# 上一版拒绝在比自己新的 schema 上启动（启动闸门 fail-closed）。
# 谁在这时候 systemctl restart 一下，服务就再也起不来了。
#
# **判据不能是「迁移跑过了」（DB_MIGRATED=1）。**
# 迁移跑过 ≠ 库前进了：这一版没有新迁移时 upgrade head 是**空操作**，
# 而「库没前进」时喊「不要直接重启服务」会把人引到最贵的那条路上
# （清空 schema 再灌 dump —— 丢写入）。
# 所以判据是**现网正在跑的那份代码能不能接受现在的库** —— 拿 preflight 自己问
# （它对「库比代码新」是 fail-closed 的，退出码 3）。
# 退出码 0 = 兼容 = 重启安全；其它退出码（含 1/4：预检自己坏了、数据库连不上）
# 一律按「不能证明兼容」处理 —— 说错方向的代价（多一次不必要的恢复）比
# 漏说（服务再也起不来）小得多。
warn_db_migrated(){
  [[ "${DB_MIGRATED:-0}" == "1" ]] || return 0
  local rc=0
  ( cd "${APP:?}/backend" && "${VENV}/bin/python" scripts/preflight.py ) >/dev/null 2>&1 || rc=$?
  if [[ $rc -eq 0 ]]; then
    log "  ℹ️  迁移跑过了；现网这份代码也能接受现在的库（预检退出码 0）—— 重启服务是安全的。"
    return 0
  fi
  if [[ $rc -eq 5 ]]; then
    log "  ℹ️  库没问题；现网代码起不来是因为缺 avifenc（预检退出码 5）——"
    log "     装 libavif-bin 之后重启就是安全的。"
    return 0
  fi
  log "  ⚠️  库已经前进到新版本（${SCHEMA_REV:-<未知>}），而现网跑的仍是上一版（现网代码的预检退出码 ${rc}）"
  log "     **不要直接重启服务**（上一版代码拒绝在比自己新的 schema 上启动：启动闸门 fail-closed）"
  log "     两个出路："
  log "       1) 修好之后重新发布一次（迁移幂等，alembic 从当前 revision 接着走）—— 推荐"
  log "       2) 回退库（**先清空 schema**，会丢掉备份之后的写入）："
  print_db_restore_procedure "${RELEASES:-<无>}/${STAMP:-<无>}/database-before-migration.sql"
}

rollback_code() {
  # 从本次快照里把后端代码换回上一版。
  #
  # **只换产物里有的那几样**（app/scripts/migrations/alembic.ini/
  # requirements.lock/pytest.ini）：.env、.venv、logs/、data/
  # 是运行时状态，产物里根本没有，也不该被一次回退抹掉。
  local snap="${RELEASES:-}/${STAMP:-}/backend"
  [[ -n "${STAMP:-}" && -d "$snap" ]] || return 0
  log "  ↩ 回退后端代码：从 ${snap} 恢复"
  local p
  for p in app scripts migrations alembic.ini requirements.lock pytest.ini; do
    [[ -e "$snap/$p" ]] || continue
    rm -rf "${APP:?}/backend/$p"
    cp -a "$snap/$p" "$APP/backend/$p"
  done
  return 0
}

# ---------------------------------------------------------------------------
# 依赖回退：把现网 venv 换回本次发布**之前**的那一份
# ---------------------------------------------------------------------------
#
# **判据是「现网代码此刻是旧版还是新版」，不是「这次失败了没」。**
#
# 依赖是在**第 3 步**装的（pip install 进现网那个 .venv），
# 而代码切换在**第 5 步** —— 中间隔着数据库备份与迁移。
# 于是有一段窗口：现网代码是**旧的**、venv 却已经是**新的**。
#
# 那一段的失败（备份失败、迁移失败）原本**一行回退都不做**
# （ROLLBACK_SCOPE 还是 none）—— 于是现网停在「旧代码 + 新依赖」：
#   * 进程还在跑内存里的旧代码，**表面完全正常**；
#   * 但**下一次 systemctl restart** 就是旧代码配新依赖；
#   * 而发布日志里写着「已回退到上一版」—— 不，它连这句话都没有，
#     它只是失败了，而失败现场里 venv 是新的。
#
# **「旧代码 + 新依赖」与「新代码 + 旧依赖」是同一个毛病的两个方向。**
#
# 后者更隐蔽，也正是本条修法一度在**另一条路径**上重新引入的：
# 发布**已经生效**之后失败 —— 前端可达性体检不过（§3.41）、
# TRUSTED_PROXIES 为空（§3.44）—— 这两道闸都落在**服务重启之后**，
# 那时 ROLLBACK_SCOPE 已经是 none（代码不回退，保持新版）。
# 如果依赖照旧回退，现网就变成**新代码 + 旧依赖**：
#   * 进程还跑着内存里的旧代码（表面完全正常）；
#   * 但**下一次 systemctl restart** 就是新代码配旧依赖 ——
#     那正是本条缺陷的原始失败场景，被本条的修法在另一条路径上又引进来。
#
# 所以判据只能是**同版本**这一条不变量：
#
#   现网代码是旧版  ⇒  依赖也必须是旧版（一起回退）
#   现网代码是新版  ⇒  依赖也必须是新版（**不许**回退）
#
# **代码是不是旧版，由两件事共同决定**（见 code_is_old_version）：
# 覆盖有没有成功（CODE_SWITCHED），以及这一阶段会不会把代码回退
# （ROLLBACK_SCOPE）。两者都答「否」时，发布就已生效、代码保持新版。
#
# **为什么用「覆盖铺开」而不是「删了重拷」。**
# rm -rf 之后 cp -a 之间有一个「.venv 不存在」的窗口 —— 那一刻重启服务
# 就会起不来。覆盖铺开没有这个窗口，而且**可重复执行**（幂等）：
# 再跑一次，结果一样。
#
# 残留：新版本多装出来的、上一版没有的包会留在 venv 里。
# 它们不会被旧代码用到（锁文件是上一版那份），留着无害；
# 换来的是「不需要网络就能回退」（重装依赖要连 PyPI，网络不通时
# 恰恰是最需要回退的时候）。
# 现网代码此刻是**旧版**吗？
#
# 两个输入：
#   CODE_SWITCHED  —— 覆盖有没有成功（1 = 现网已经是新版代码）
#   ROLLBACK_SCOPE —— 这一阶段会不会把代码换回上一版
#
# 合成一条不变量：**代码与依赖必须同版本**。
#   * 覆盖还没成功（CODE_SWITCHED=0）⇒ 现网代码没被动过，还是旧版
#     ⇒ 依赖必须换回旧版（否则是「旧代码 + 新依赖」）。
#   * 覆盖成功了，但这一阶段会把代码回退（ROLLBACK_SCOPE=code）
#     ⇒ 回退之后是旧版 ⇒ 依赖也必须换回旧版。
#   * 覆盖成功了，且这一阶段不回退代码（ROLLBACK_SCOPE=none）
#     ⇒ 发布已生效，现网是新版 ⇒ 依赖**保持新版**，不许回退。
#
# 注意 on_exit 里的调用顺序：**依赖回退在代码回退之前**做，
# 而本函数读的 ROLLBACK_SCOPE 是**on_exit 进来时**的值 ——
# 代码回退还没有把它改掉，所以这里读到的就是「这一阶段会不会回退代码」，
# 与 on_exit 后面真正执行 rollback_code 的判断**是同一个值**。
code_is_old_version(){
  [[ "$CODE_SWITCHED" != "1" || "${ROLLBACK_SCOPE}" == "code" ]]
}

rollback_venv() {
  local snap="$VENV_SNAPSHOT_DIR"
  [[ -n "$snap" && -d "$snap" ]] || return 0
  [[ -d "${APP:?}/backend/.venv" ]] || return 0
  log "  ↩ 回退运行时依赖：从 ${snap} 恢复 .venv"
  # **逐个文件原子替换**，不是「就地覆盖」。
  #
  # 原来的 ``cp -a "$snap/." .venv/`` 是**就地写**：目标文件被 O_TRUNC 打开
  # 后重写。.venv 里全是 .so 与入口脚本，而**正在跑的服务进程正映射着它们**
  # —— 就地覆盖会把同一个 inode 的内容改成半截，正在跑的 worker 可能当场
  # SIGBUS/SIGSEGV ⇒ **回退自己制造了一次 5xx**。
  #
  # 现在：先 cp 到**同目录**的临时名，再 ``mv`` 覆盖。rename 是原子的，
  # 旧 inode 原封不动（跑着的进程继续用它），而 .venv 在任何时刻都是完整的。
  # 目录只 mkdir、不替换 —— 保持原来「铺开合并」的语义（新版多装出来的包
  # 留着无害，见上面那段注释）。
  local f rel dst tmp
  while IFS= read -r -d '' f; do
    rel="${f#$snap/}"
    dst="${APP:?}/backend/.venv/$rel"
    if [[ -d "$f" && ! -L "$f" ]]; then
      mkdir -p "$dst" || return 1
      continue
    fi
    mkdir -p "$(dirname "$dst")" || return 1
    tmp="${dst}.rollback.$$.tmp"
    rm -f "$tmp"
    cp -a "$f" "$tmp" || { rm -f "$tmp"; return 1; }
    mv -f "$tmp" "$dst" || { rm -f "$tmp"; return 1; }
  done < <(find "$snap" -mindepth 1 -print0 2>/dev/null)
  return 0
}

on_exit() {
  local rc=$?
  # 回退过程本身不许再失败：trap 里的一次失败会把原始退出码吃掉，
  # 而「发布失败」这个信号比「回退也失败」更重要。
  set +e
  trap - EXIT

  # ---- 依赖回退：**先做**，判据是「现网代码是不是旧版」 ----
  #
  # 理由见 code_is_old_version 与 rollback_venv 的注释：
  # **代码与依赖必须同版本**。
  # 依赖在第 3 步就被改写了，而代码切换在第 5 步 —— 中间任何一步失败，
  # 现网都会停在「旧代码 + 新依赖」上，而下一次重启就是那个组合；
  # 反过来，发布**已经生效**之后再失败（ROLLBACK_SCOPE=none），
  # 代码保持新版，依赖也必须保持新版 ——
  # 否则现网变成「新代码 + 旧依赖」，下一次 systemctl restart 一样炸。
  if [[ $rc -ne 0 && -n "${VENV_SNAPSHOT_DIR:-}" ]]; then
    if code_is_old_version; then
      rollback_venv || log "  ⚠️ 运行时依赖回退失败 —— 现网 venv 可能还是新版依赖"
    else
      log "  ⏭ 发布**已生效**（现网代码已是新版）—— **不回退运行时依赖**"
      log "     代码与依赖必须同版本：代码是新版而依赖换回旧版，"
      log "     下一次 systemctl restart 就是「新代码 + 旧依赖」。"
    fi
  fi

  # 成功退出、或本阶段明确不回退 → 原样退出，别碰现网。
  [[ $rc -eq 0 || "${ROLLBACK_SCOPE}" == "none" ]] && return $rc
  log "❌ 发布中断（退出码 ${rc}）—— 开始回退"
  rollback_frontend || log "  ⚠️ 前端回退失败：$APP/frontend/dist 现在是 $(readlink "$APP/frontend/dist" 2>/dev/null || echo '<不存在>')"
  if [[ "$ROLLBACK_SCOPE" == "code" ]]; then
    rollback_code || log "  ⚠️ 后端代码回退失败"
  fi
  if [[ "${SERVICE_TOUCHED:-0}" == "1" ]]; then
    # 这一段只在**真的碰过服务**之后才打。区别很重要：
    #   * 没碰过服务（预检/闸门失败）⇒ 服务一直在跑，线上是上一版，什么都没坏；
    #   * 碰过而失败 ⇒ 服务是**停的**形态。
    log "   **服务现在是「停的」形态**（重启失败或之后又出事了）。"
    # 现象按**现网装的形态**说，不按这一版想要什么说：
    # socket 激活（套接字归 systemd）⇒ 端口还在 listen ⇒ 服务不应答就是 504
    #   （但「起不来」超过启动限额后端口会被关掉 ⇒ 立刻 502，见下面）；
    # 老形态（套接字归进程）      ⇒ 进程一死端口就没人监听 ⇒ 502。
    if socket_form_installed; then
      log "     socket 激活下套接字**仍在监听**，nginx 的现象按服务坏成什么样分两种："
      log "       * **进程在跑但不应答**（挂死，2026-11-08 那种）⇒ 请求挂到"
      log "         proxy_read_timeout（本机 180 秒）才回 **504**；"
      log "       * **进程起不来**（崩、依赖装不上、预检失败）⇒ 前 ~50 秒也是"
      log "         「连得上、没应答」，之后**服务的启动限额**被撞满"
      log "         （StartLimitBurst=5 / 300 秒，RestartSec=10）⇒ systemd 把这个"
      log "         socket 单元一并判 failed（Result=service-start-limit-hit）、"
      log "         **监听套接字被关掉** ⇒ 变成**立刻 502** 而且**不自愈**。"
      log "         救法（**只 restart socket 不够** —— service 的 failed 状态还在、"
      log "         限额没清）："
      log "           systemctl reset-failed cwq-api cwq-api.socket"
      log "           systemctl restart cwq-api.socket"
      # **「restart socket」与「restart service」必须分开说**：两者在这里的
      # 风险完全不同。套接字归 socket 单元，重启它不碰代码；重启**服务**跑的是
      # 上一版代码，而库可能已经被这次发布推前了 —— 那一步必然失败在启动预检上。
      if [[ "${DB_MIGRATED:-0}" == "1" ]]; then
        log "           **不要 restart cwq-api**：库可能已经被这次发布推到新版本，"
        log "           上一版代码会拒绝在它上面启动（见下面「库可能已迁到新版本」那段）。"
        log "           socket 恢复之后，服务会被下一个入站连接按需拉起 ——"
        log "           在库处理好之前，它每次都会在启动预检上再失败一次。"
      else
        log "           systemctl restart cwq-api   # 或等下一个入站连接按需拉起"
      fi
      log "     **还有一个例外**：服务只是被 stop（不是起不来）⇒ 下一个入站连接"
      log "       会由 systemd 按需拉回来 ⇒ 请求是**延迟后的 200**，不是 504。"
      log "     想让 :8000 **彻底没人监听**（立刻回 502 而不是挂 180 秒）："
      log "       systemctl stop cwq-api.socket cwq-api"
      log "       ← **停服务要连 socket 一起停**：只停 service 不会释放端口"
      log "         （Requires 只从 socket 传播到 service，反过来不成立），"
      log "         而 socket 激活是按需启动的，下一个入站连接会由 systemd 重新"
      log "         把服务拉起来。"
    else
      log "     现网还是老形态（套接字归应用自己 bind）：进程死了 :8000 就没人监听"
      log "       ⇒ nginx 的现象是 **502**（connect() 被拒），**不是 504**。"
      log "     想确认端口确实空着：ss -lntp | grep ':8000'   # 应当没有任何输出"
    fi
    # **「拉起上一版」这句必须两个分支共用、而且要先问库。** 上一版代码在
    # 比自己新的 schema 上会 fail-closed（启动预检），重启一次服务就再也起不来 ——
    # 下面 DB_MIGRATED 那段说的正是这件事。两句并排出现在同一份报告里时，
    # 先读到的是错的那句。
    if [[ "${DB_MIGRATED:-0}" == "1" ]]; then
      log "     **先别重启**：库可能已经被这次发布推到新版本（或 revision 读不到，"
      log "       按「可能动过」处理），上一版代码拒绝在比自己新的 schema 上启动"
      log "       （启动预检 fail-closed）。处置见下面的「库可能已迁到新版本」那段。"
    elif socket_form_installed; then
      log "     拉起上一版：systemctl restart cwq-api"
      log "       （**先 reset-failed**：服务撞过启动限额之后，5 分钟内的 restart"
      log "         会被直接拒绝 ⇒ systemctl reset-failed cwq-api cwq-api.socket；"
      log "         socket 激活下**这一步不再产生 502 窗口** —— 套接字一直在）"
    else
      log "     拉起上一版：systemctl restart cwq-api（老形态下这一步就是一次 502 窗口）"
    fi
  fi
  if [[ "$DB_MIGRATED" == "1" ]]; then
    # 判据是「**这一次发布可能**把库往前推了」：revision 真的变了 ⇒ 置 1；
    # 两次探测有一次读不到（空串）也算 —— 证明不了「没动」，就不能说没动。
    # upgrade 是空操作、两个 revision 都读得到且相等的那一版不会喊 —— 喊了
    # 会把人引到「清空 schema 再灌 dump」那条会丢写入的路上。
    # **已知的盲区**：库是**上一次**发布推上去的、而那次也被回退了，这次的
    # 空操作回退就不会提醒。那种形态下重启会失败在启动预检上（fail-closed），
    # 不会静默出事，所以这里不为此多跑一次预检。
    log "  ⚠️ 库**可能已经迁到新版本**（这次发布的迁移跑过；revision 变了，或"
    log "     两次探测有一次读不到 —— 读不到时不假装「没动」），**没有回退**。"
    log "     库的回退是「清空 schema 再把 dump 灌回去」，会丢掉备份之后的写入，"
    log "     不该由脚本在失败现场自动做。"
    log "     代码与前端已换回上一版，而**上一版代码拒绝在新 schema 上启动**"
    log "     （启动闸门 fail-closed）—— **不要直接重启服务**。"
    log "     两个出路："
    log "       1) 修好之后重新发布一次（迁移幂等，alembic 会从当前 revision 接着走）—— 推荐"
    log "       2) 回退库（**先清空 schema**，会丢掉备份之后的写入）："
    print_db_restore_procedure "${RELEASES:-<无>}/${STAMP:-<无>}/database-before-migration.sql"
  fi
  log "   现场保留在 ${RELEASES:-<无>}/${STAMP:-<无>} 与 ${APP}/.incoming.* / ${APP}/.backend.incoming.*"
  exit $rc
}
trap on_exit EXIT
# INT/TERM 转成退出码，让 EXIT trap 统一处理（默认行为是直接死掉，
# trap 一次都不会跑 —— 那正是「停在一半」的原因）。
trap 'exit 130' INT
trap 'exit 143' TERM

# --------------------------------------------------------------------------
# 产物的取得与校验
# --------------------------------------------------------------------------

fetch_artifacts() {
  local dest="$1"

  if [[ -n "$ARTIFACT_DIR" ]]; then
    # 人工投放：只要四个文件在就算数，来源不追究
    local missing=0
    for f in manifest.txt SHA256SUMS; do
      [[ -f "$ARTIFACT_DIR/$f" ]] || { echo "  缺 $f"; missing=1; }
    done
    compgen -G "$ARTIFACT_DIR/*.tar.gz" > /dev/null || { echo "  缺 *.tar.gz"; missing=1; }
    [[ $missing -eq 0 ]] || die "ARTIFACT_DIR=${ARTIFACT_DIR} 里没有完整的一套产物。
   内容应当是：cwq-backend-<sha>.tar.gz、cwq-frontend-<sha>.tar.gz、
   manifest.txt、SHA256SUMS（build-artifacts job 产出）。"
    cp "$ARTIFACT_DIR"/*.tar.gz "$ARTIFACT_DIR"/manifest.txt \
       "$ARTIFACT_DIR"/SHA256SUMS "$dest"/
    log "  从 ARTIFACT_DIR 取得产物"
    return
  fi

  command -v gh > /dev/null 2>&1 || die "没装 gh，也没有指定 ARTIFACT_DIR。
   二选一：
     1) 装 gh 并设好 GH_TOKEN，然后重跑
     2) 把 build-artifacts 的产物下载到任意目录，用 ARTIFACT_DIR=... 指定"

  # 下面这两处 die 不是走过场：REPO 为空说明 /opt/cwq 不是 git 仓库且没给
  # REPO，ARTIFACT_REF 为空说明问不出默认分支也没显式给。两种情况都只能靠
  # 猜，而猜错的代价是「装上别的分支的产物且不报错」，所以在这里停。
  [[ -n "$REPO" ]] || die "REPO 为空，gh 不知道该去哪个仓库。
   给 REPO=owner/repo，或改用 ARTIFACT_DIR=... 人工投放产物。"
  [[ -n "$ARTIFACT_REF" ]] || die "ARTIFACT_REF 为空，问不出默认分支。
   显式给 ARTIFACT_REF=<分支名>，或改用 ARTIFACT_DIR=... 人工投放产物。"

  log "  从 GitHub Actions 拉取 ${ARTIFACT_REF} 分支的产物"
  # ``--repo`` 显式给，不依赖当前目录是不是 git 仓库 —— 部署目录可能只是
  # 一个被 rsync 过来的产物，没有 .git，那 gh 会因为认不出仓库而失败。
  #
  # ``--branch`` 必须给：不给就是「默认分支的最近一次运行」，也就是上面
  # 注释里说的「装上别的分支的产物」。这里取「最近一次运行」而不是「最近
  # 一次**成功**」是有意的：若那次 build-artifacts 失败了，取产物就会失败
  # 并停在发布之前；改成挑「最近一次成功」则会在失败时静默装上更旧的版本,
  # 那是更难发现的一种错。
  local head_sha
  head_sha=$(gh run view --repo "$REPO" --branch "$ARTIFACT_REF" \
               --json headSha -q .headSha) \
    || die "在 ${ARTIFACT_REF} 分支上找不到 CI 运行记录。
   先确认这次提交已经推上去、且 Actions 跑过。**没有任何东西被改动。**"
  ( cd "$dest" && gh run download --repo "$REPO" --name "cwq-deploy-${head_sha}" ) \
    || die "取产物失败 —— 这一步取不到就意味着 CI 没全绿（build-artifacts 的 needs
   是 [backend, frontend]）。**没有任何东西被改动，服务仍是上一版。**"
}

verify_artifacts() {
  local dir="$1"
  # sha256 校验：确认拿到的是 CI 出品的那一份，而不是传输损坏或中途被换过。
  ( cd "$dir" && sha256sum --check SHA256SUMS ) \
    || die "产物校验和不匹配 —— 文件在传输中损坏或被替换过。**没有改动任何东西。**"
  log "  产物校验和通过"
  # 清单里的版本要跟 manifest 自洽：文件名带 sha，manifest 也记同一个 sha。
  local sha
  sha=$(sed -nE 's/^sha=//p' "$dir/manifest.txt")
  [[ -n "$sha" ]] || die "manifest.txt 里没有 sha= 那一行，产物不是预期格式。"
  ls "$dir"/*-"${sha}".tar.gz > /dev/null 2>&1 \
    || die "产物文件名里的 sha 与 manifest 不一致（manifest: ${sha}）。**没有改动任何东西。**"
  log "  产物版本 ${sha}（commit $(sed -nE 's/^commit=//p' "$dir/manifest.txt")）"
}

# --------------------------------------------------------------------------
# 发布脚本自检：你现在跑的这一份，和产物里那一份是不是同一个文件
# --------------------------------------------------------------------------
#
# **为什么要有这道闸。** 产物里带着发布脚本（cwq-deploy-<sha>.tar.gz），
# 目的只有一个：让生产机跑的永远是 CI 验过的那一份。
#
# 如果这份脚本是从别处拷来的旧副本，那么「CI 的沙箱演练通过」这句话
# 对这次发布就不成立 —— 脚本少做的事，发布界面照样显示成功。少一条
# logrotate 规则、少停一次重复的备份 timer，都是这一类：**看着做完了，
# 其实没做**。
#
# 判据是**内容**不是路径：同一份脚本放在哪个目录都一样，拷到别处也一样；
# 只有内容变了才算不一致。
verify_release_script() {
  local dir="$1"
  local tarball="$dir/cwq-deploy-${SHA}.tar.gz"

  if [[ ! -f "$tarball" ]]; then
    die "产物里没有 cwq-deploy-${SHA}.tar.gz —— 这不是带发布脚本的那一版产物。
   build-artifacts 从带 deploy/ 的那次起才有它。
   **没有改动任何东西。**（确实要用这套旧产物：ALLOW_DEPLOY_SCRIPT_MISMATCH=1）"
  fi

  local tmp want have
  tmp=$(mktemp -d) || die "建临时目录失败。**没有改动任何东西。**"
  if ! tar --no-same-owner -xzf "$tarball" -C "$tmp" deploy/deploy.sh 2>/dev/null; then
    rm -rf "$tmp"
    die "产物里的发布脚本解不开（cwq-deploy-${SHA}.tar.gz 里没有 deploy/deploy.sh）。
   **没有改动任何东西。**"
  fi
  # 用 SCRIPT_DIR 拼绝对路径，不用 BASH_SOURCE[0] 直接算：脚本在第 488 行
  # ``cd "$APP"`` 过了，相对路径的 BASH_SOURCE 到那时已经指不到文件了
  # （测试里有「相对路径调用的发布」这一条，就是防这个）。
  want=$(sha256sum "$tmp/deploy/deploy.sh" | awk '{print $1}')
  have=$(sha256sum "$SCRIPT_DIR/$(basename "${BASH_SOURCE[0]}")" | awk '{print $1}')
  rm -rf "$tmp"

  if [[ "$want" == "$have" ]]; then
    log "  发布脚本与产物同版（${have:0:12}）"
    return 0
  fi

  if [[ "${ALLOW_DEPLOY_SCRIPT_MISMATCH:-0}" != "1" ]]; then
    die "**你现在跑的这份发布脚本，与产物里那一份不是同一个文件。**
   跑着的：${have:0:12}
   产物里的：${want:0:12}
   用别处拷来的旧脚本发布，等于「CI 验过的行为」这句话对这次发布不成立 ——
   脚本少做的事，发布界面照样显示成功。
   正确做法：把发布脚本从产物里取出来再跑：
     tar -xzf cwq-deploy-${SHA}.tar.gz -C <目录>
     <目录>/deploy/deploy.sh
   **没有改动任何东西。**（确实要放行：ALLOW_DEPLOY_SCRIPT_MISMATCH=1）"
  fi
  log "⚠️  发布脚本与产物不同版，已按 ALLOW_DEPLOY_SCRIPT_MISMATCH=1 放行"
}

# --------------------------------------------------------------------------
# --check-only 必须**真的只检查**（原来就有的语义，不许悄悄改成真发布）
# --------------------------------------------------------------------------
if [[ "${1:-}" == "--check-only" ]]; then
  log "只做检查，不发布"
  log "  当前分支: $(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo 未知)"
  log "  产物来源: ${ARTIFACT_DIR:-（未指定，将从 GitHub Actions 拉取）}"
  log "  后端依赖: $([[ -x "$APP/backend/.venv/bin/python" ]] && echo 已就绪 || echo '缺失 .venv')"
  log "  后端锁文件: $([[ -f "$APP/backend/requirements.lock" ]] && echo requirements.lock || echo '缺失')"
  log "  Node 工具链: $(command -v pnpm >/dev/null && echo '⚠️ 仍装着（发版已不再需要，可以卸）' || echo '未安装（符合预期）')"
  log "  pytest: $(command -v pytest >/dev/null && echo '⚠️ 仍装着（发版已不再需要，可以卸）' || echo '未安装（符合预期）')"
  log "  磁盘可用: $(df -h "$APP" | awk 'NR==2{print $4}')"
  exit 0
fi

cd "$APP"

STAGE="$APP/.artifact.$$"
mkdir -p "$STAGE"

# 每次发布都备份。原来是「目录不存在才备份」，父目录又从没被创建过 ——
# 于是 ``cp -a backend "$APP/.releases/<时间戳>"`` 在首次部署时因父目录
# 缺失而失败（有 set -e，直接中断）；而就算侥幸建成了，也只有第一次
# 发布会备份，之后每次发布都在**没有备份**的情况下覆盖代码。
log "1/7 取 CI 产物（测试闸门：取不到就是 CI 没全绿）"
STAMP=$(date '+%Y%m%d-%H%M%S')
n=1
while [[ -e "$RELEASES/$STAMP" ]]; do
  STAMP="$(date '+%Y%m%d-%H%M%S')-$n"
  n=$((n + 1))
  [[ "$n" -gt 100 ]] && { die "备份目录名反复冲突，中止"; }
done

fetch_artifacts "$STAGE"
verify_artifacts "$STAGE"
SHA=$(sed -nE 's/^sha=//p' "$STAGE/manifest.txt")
log "  取到产物 ${SHA}"
verify_release_script "$STAGE"

# ---------------------------------------------------------------------------
# 「回退库」用的辅助脚本：**提前**装到 $APP/deploy/scripts/
# ---------------------------------------------------------------------------
#
# 为什么必须提前：第 4 步（迁移失败）与 trap 的失败报告里都要**当场**打出
# 一条**能直接抄下来执行**的恢复指令，而那个指令指向
# ``$APP/deploy/scripts/db_schema_reset.py``。
#
# 而 $APP/deploy 是第 5 步的 install_release_tooling 才铺好的 ——
# 迁移在它**之前**。等到那时才装，迁移失败时打出来的指令就是一条
# 「文件不存在」的假出路：那正是这份脚本被打印出来要避免的事。
#
# 装不上只告警：它是**退路**的一部分，不是发布正确性的闸门。
# （退路本来就不该由「正在发布的那一版」来决定能不能用 —— 见第 4 步的说明。）
# ---------------------------------------------------------------------------
install_restore_helper() {
  local src="$SCRIPT_DIR/scripts/db_schema_reset.py"
  local dst="$APP/deploy/scripts/db_schema_reset.py"
  [[ -f "$src" ]] || { log "  ⚠️  产物/脚本目录里没有 scripts/db_schema_reset.py —— 回退指令将不可直接执行"; return 1; }
  mkdir -p "$APP/deploy/scripts" || return 1
  install -m 0755 "$src" "$dst" || return 1
  return 0
}
if install_restore_helper; then
  log "  回退辅助脚本已就位（$APP/deploy/scripts/db_schema_reset.py）"
else
  log "  ⚠️  回退辅助脚本没装上 —— 万一要回退库，第一步得手工准备"
fi

log "2/7 备份当前版本"
# 备份目录在**产物取到之后**才建。建早了的后果很小（多一个空目录），
# 但它意味着「取不到产物」这件事在磁盘上留了痕迹 —— 而取不到产物正是
# 「CI 没全绿」这条闸门触发的场合，那一刻应该**一个字节都没动**。
# 回滚快照目录收成 700：里面躺着全量账务数据（备份的 dump、上一版的源码、
# 产物包）。默认 755 意味着这台机器上任何本地账号都能列目录、读文件 ——
# 而这是台多站点共用的机器，其他站点的账号也在上面。
install -d -m 700 "$RELEASES"
install -d -m 700 "$RELEASES/$STAMP"
for d in backend frontend/dist; do
  if [[ -L "$APP/$d" ]]; then
    # **dist 是软链**（版本化布局，见第 5 步）：备份的必须是它**指向的那份
    # 真实内容**，而不是软链本身。``cp -a`` 会原样复制软链，于是快照里
    # 躺着一个指向 releases/ 的悬空链接 —— 看着像备份了，回滚时才发现
    # 什么都没有。
    real=$(cd "$APP/$d" 2>/dev/null && pwd -P) || real=""
    if [[ -n "$real" && -d "$real" ]]; then
      cp -a "$real" "$RELEASES/$STAMP/$(basename "$d")"
    else
      log "  ⚠️  $APP/$d 是软链但指不到真实目录，跳过备份这一项"
    fi
  elif [[ -e "$APP/$d" ]]; then
    cp -a "$APP/$d" "$RELEASES/$STAMP/$(basename "$d")"
  fi
done
# 产物本身也存一份：回滚时不必重新下载，产物被清理掉也还能退回去
cp -a "$STAGE" "$RELEASES/$STAMP/artifact"
echo "  已备份到 ${RELEASES}/${STAMP}"

# --------------------------------------------------------------------------
# 3/7 解包新代码到暂存目录，并按**这一版**的锁文件装运行时依赖
# --------------------------------------------------------------------------
# **这个暂存目录以前不存在，而它就是 2026-10-18 那次发布失败的根因。**
#
# 原来这里是直接在 ``$APP/backend`` 里 ``pip install -r requirements.lock``，
# 下一步直接在同一个目录里 ``alembic upgrade head``。两者读的都是
# **上一版留在现网的文件**：锁文件是旧的，于是这一版新增的依赖（当时是
# rfc8785）压根没装；迁移链也是旧的，于是 alembic 的 head 停在 0021，
# 而新代码要求 0027。两步都显示成功，切到新代码之后服务才炸：
#
#     ModuleNotFoundError: No module named 'rfc8785'
#     SchemaVersionError: 数据库停在 0021_youyou_chart_of_accounts，
#                         代码要求 0027_plugin_imports（当时的插件导入迁移）
#
# **凡是一次发布同时带来新依赖和新迁移，这个缺陷必然触发**，不是偶发。
#
# 修法不是把这两步整体往后挪一格 —— 往后挪确实能让它们读到新代码，
# 但顺序仍在「切产物」之前，于是迁移一失败就留下「库已迁移、代码没换」
# 这个最糟的状态（正在跑的是旧代码，库已经是新的）。
# 所以这里先把新代码解到暂存目录：**装依赖与迁移都以暂存目录里的新代码
# 为依据，而现网目录在第 5 步之前一个字节都不动。** 失败时留下的仍是
# 「库没动、代码没换、服务没重启」，与本脚本原有的失败语义一致。
log "3/7 解包新代码到暂存目录，并按这一版的锁文件装运行时依赖"
VENV="$APP/backend/.venv"
INCOMING="$APP/.incoming.$$"
# 与 $STAGE 一样带 pid；失败时**不删** —— 出事时要能翻看「新代码到底长什么样」。
# 走完全流程时随 $STAGE 一起清掉。
rm -rf "$INCOMING"
# 权限先收到 700 再往里放东西：紧接着就会给它加一个指向 .env 的软链，
# 而这台机器上还跑着别的站点，不该在任何一个瞬间留一条通往密钥的路径。
mkdir -p "$INCOMING"
chmod 700 "$INCOMING"
# --no-same-owner 与第 5 步同一理由：不让归档里 CI runner 的 uid 落盘。
# 暂存目录是 root 建的临时目录，chown 归位在第 5 步做（产物会再解一次到现网）。
tar --no-same-owner -xzf "$STAGE/cwq-backend-${SHA}.tar.gz" -C "$INCOMING"

# 迁移必须打在**现网那个库**上，而连接串是 pydantic 按 **cwd** 找 .env 的
# （app/core/config.py 的 ``SettingsConfigDict(env_file=".env")``，相对路径）。
# 从暂存目录跑 alembic 时它读不到 ``$APP/backend/.env``，会一路退回源码里
# 写死的默认值 ``localhost:15432/cwq`` —— 那是本脚本最不能犯的错：
# 把迁移打到另一个库上，破坏性变更不可挽回（backend/alembic.ini 开头的注释
# 说的就是这件事）。
#
# 所以这里显式把现网的 .env 链过去：**一份真源**，不复制、不生成、不猜。
if [[ -f "$APP/backend/.env" ]]; then
  # 这一处 ln -sfn 与前端的换软链**不是一回事**：这里链的是暂存目录里
  # 的一次性 .env（给 alembic 读），不是对外服务的路径，没有「链接为空
  # 的窗口」那种风险。前端那次换软链必须原子，见 atomic_symlink_swap。
  ln -sfn "$APP/backend/.env" "$INCOMING/.env"
elif [[ -z "${DATABASE_URL:-}" ]]; then
  die "找不到 ${APP}/backend/.env，环境里也没有 DATABASE_URL。
   **无法确认迁移会打在哪个库上，因此不迁移。**
   现网代码、前端产物与服务均未改动，线上仍是上一版。"
fi

# 装依赖。**关键在这一行指向的是哪份锁文件** —— 「venv 装完了就等于装对了」
# 这个说法不够，锁文件是旧的时装得再成功也是错的（新依赖根本没被要求安装）。
# 解释成「装的是新锁」才是真的，装到哪一版只有锁文件本身能证明。
#
# venv 仍然用现网那个：.venv 不在产物里（build-artifacts 显式 --exclude），
# 也不该在 —— 换掉它等于让「测试时那一版」与「运行时那一版」又对不上。
# **代价是「装依赖」这一步会就地改写现网那个 venv**，所以它必须留下
# 一份能换回来的快照（下面就是）。
if [[ ! -f "$INCOMING/requirements.lock" ]]; then
  die "产物里缺 requirements.lock —— 没有锁文件就无法保证「装出来的就是测试时那一版」。
   **现网代码、前端产物与服务均未改动。**"
fi

# ---------------------------------------------------------------------------
# 依赖回退的准备：**先把现网 venv 存一份**
# ---------------------------------------------------------------------------
#
# **为什么必须存。**
#
# 装依赖改的是**正在跑的那份** venv，而回退清单里原本只有
# app/scripts/migrations/alembic.ini/requirements.lock/pytest.ini ——
# **.venv 不在其中**。于是新版依赖装进现网之后，一旦后面任何一步失败，
#  trap 把**代码**退回去了，**依赖却留在新版** → 现网变成「旧代码 + 新依赖」。
#
# 那个组合的迷惑性在于：进程还在跑内存里的旧代码，**表面完全正常**；
# 但**下一次 systemctl restart** 就是旧代码配新依赖 ——
# 而发布日志里写着「已回退到上一版」。
#
# **为什么用「复制快照」而不是「装进独立 venv 再切换」。**
#
# 独立 venv（装到 $INCOMING/.venv，等新代码就位了再换）听上去更干净，
# 但它有两个硬伤：
#   * 要**从零建一个 venv 并把全部依赖装一遍** —— 这台机只有 1.6 GB 内存、
#     2 核，一次全新安装是分钟级的，而每次发版都付这个代价；
#   * 换 venv 意味着 unit 里的路径要跟着换，或者要把 .venv 目录整个换名 ——
#     而换名那一刻，**正在跑的进程**用的还是老 venv（Linux 上老 inode 还在，
#     进程没事），但任何一次重启都会用到新的那个。这比「就地改写」更容易出事。
#
# 复制快照的代价是磁盘：一个 venv 约几百 MB。本机（1.6 GB 内存 / 49 GB 磁盘）
# 上这个代价要控制住，所以**只在锁文件真的变了的时候才存** ——
# 锁没变 ⇒ 装依赖是幂等的（同样的 == 约束，同样的版本）⇒ venv 没被改写
# ⇒ 没有东西需要换回来。
#
# 快照落在 $RELEASES/$STAMP/venv，跟其它回滚材料放在一起，
# 随 KEEP 份数一起被清掉。
# ---------------------------------------------------------------------------
if [[ ! -d "$VENV" ]]; then
  die "现网 venv 不存在：${VENV} —— 没有它就无法装依赖，也没有东西需要回退。
   首次部署请先按 deploy/tuning.md 建好 venv。
   **现网代码、前端产物与服务均未改动。**"
fi
if cmp -s "$INCOMING/requirements.lock" "$APP/backend/requirements.lock" 2>/dev/null; then
  log "  锁文件与现网一致 —— 依赖不变，venv 不会被改写，不需要依赖快照"
else
  log "  锁文件变了 —— 先把现网 venv 快照一份（回退时换回来）"
  rm -rf "$RELEASES/$STAMP/venv"
  if ! cp -a "$VENV" "$RELEASES/$STAMP/venv"; then
    die "现网 venv 快照失败 —— **无法保证依赖能换回去**，拒绝继续。
   现网代码、前端产物、数据库与服务均未改动。"
  fi
  VENV_SNAPSHOT_DIR="$RELEASES/$STAMP/venv"
fi

# ``--no-cache-dir``（2026-10-24 性能审计补上）：
#
# pip 默认把下载的 wheel 缓存在 ``~/.cache/pip``，**那个目录永不清**。
# 两次发版之间它的体积会一路涨，而它涨的是**磁盘**，不是内存 ——
# 但在小盘上这与日志占盘是同一类问题。
#
# 真正吃内存的是 pip **解析**依赖时的峰值 RSS（200~400 MB 量级），
# 而这台机只有 1.6 GB、还同时跑着现网服务。``--no-cache-dir`` 不影响解析
# 峰值，但它去掉的是「缓存无限涨盘」这一条 —— 那一条是可以零成本去掉的。
if ! "$VENV/bin/pip" install -q --no-cache-dir -r "$INCOMING/requirements.lock"; then
  log "❌ 装运行时依赖失败"
  log "   现网代码、前端产物与数据库**均未改动**，线上仍是上一版在跑"
  if [ -n "${VENV_SNAPSHOT_DIR:-}" ]; then
    log "   依赖会被换回上一版（快照：${VENV_SNAPSHOT_DIR}）—— 由 trap 自动完成"
  else
    log "   ⚠️ 这次没有依赖快照（锁文件与现网一致），venv 可能被装到一半"
    log "      对照 ${APP}/backend/requirements.lock 与 pip list 确认一下"
  fi
  log "   常见原因是锁文件里有这台机器装不上的包；修好后重新发布即可"
  log "   新代码留在 ${INCOMING}，可以先翻看 requirements.lock 与本机环境的差异"
  exit 1
fi
log "  已按产物里的 requirements.lock 装完运行时依赖"

# --------------------------------------------------------------------------
# 4/7 备份数据库并执行迁移（迁移链同样取自暂存目录）
# --------------------------------------------------------------------------
# 表结构变更只由 Alembic 负责（P3-01）。
# 原来这里跑的是「应用启动时 create_all」，而 create_all 只建缺失的表、
# 不改已存在的表 —— 生产上加一列 NOT NULL 会静默不生效，服务照常启动，
# 问题到运行时才炸。现在由 CI 产出的迁移 + 这里的 upgrade head 负责。
#
# **备份仍然用现网的 db_backup.py，不跟发布版本走。** 这份 dump 是迁移的
# 唯一退路，而退路本身不该由「正在发布的那一版」来决定能不能用：产物里那
# 份 db_backup.py 在这台机器上从没跑过，用一份没验证过的脚本去生成唯一的
# 退路，等于把退路的可靠性押在发布版本上。现网这一份是一直在用的那份。
log "4/7 备份数据库并执行迁移"
cd "$APP/backend"
DUMP="$RELEASES/$STAMP/database-before-migration.sql"
# 备份失败**必须中止**（P2-25）。
# 原来这里是「备份失败只喊一句，迁移照跑」。但备份是这个系统唯一的退路 ——
# 凭证号可回收、审计快照不可再生，迁移把表结构改坏之后能救命的只有这份 dump。
# 退路失败还继续往前走，等于「以为有退路」和「没有退路」两种状态跑在同一段
# 代码上，而且分不出来。真要豁免，就把 pg_dump 装不上的时候把备份步骤整个
# 去掉并让发布失败，不要留一个「记得看一眼日志」的分支 —— 没人会看。
# umask 077：dump 是全量账务数据，644 等于把这台机器上所有本地账号
# （包括同机其他站点的）都变成合法读者。用子 shell 圈住，避免把 umask
# 泄漏到后面的解压/切产物上 —— 那边的目录权限由 chown_if_possible 负责。
#
# ---------------------------------------------------------------------------
# **为什么走 db_backup.py --out，而不是 `> "$DUMP"` 一把梭**
# ---------------------------------------------------------------------------
#
# shell 重定向会**先把文件建出来**，pg_dump 随后才跑。pg_dump 失败
# （客户端没装、口令错、磁盘满）或**发布被打断**
# （trap 'exit 143' TERM —— SSH 断连、systemd 超时都走这条路）时，
# 那个文件**已经躺在那里了**：0 字节或半截，而文件名看着完全正常。
#
# db_backup.py 的 dump_to_file 把这三道保护都做了
# （临时 .part 文件 → 非空校验 → 原子改名），注释里写的就是「为什么不能
# `> file` 一把梭」。而**原来这里用的正是它明令禁止的写法** ——
# 三道保护一道都没享受到。
#
# 后果不是「多了一个坏文件」，而是**它会被当成好文件用**：
# assert_restorable 只检查「非空 + 文件头特征行」，而半截 dump 的**头部
# 是完整的** → 校验通过 → psql 以 --single-transaction + ON_ERROR_STOP=1
# 执行它，若截断点正好落在语句边界，**恢复成功退出 0，但库里只有部分数据**，
# 且没有任何行数核对。
#
# 走 --out 之后：目录里出现的要么是上一份完整备份，要么是这一份完整备份，
# **永远不会有半截**。
if ( umask 077; ./.venv/bin/python scripts/db_backup.py --out "$DUMP" --keep 1 2>"$RELEASES/$STAMP/db_backup.err" ); then
  log "  数据库已备份到 ${DUMP}（$(wc -l < "$DUMP") 行）"
else
  log "❌ 数据库备份失败，见 ${RELEASES}/${STAMP}/db_backup.err"
  log "   没有退路就不迁移：生产库的 schema 一个字节都没动，保持现状不变"
  log "   现网代码、前端产物与服务也都没有改动"
  log "   修好备份（装 postgresql-client，或核对 DATABASE_URL）后重新发布"
  log "   新代码留在 ${INCOMING}"
  exit 1
fi
# 恢复流程一并打出来：出事时要靠它，而临场想起来的命令一定是错的。
#
# 打的是**完整的两步**（清空 schema → 灌 dump），不是一行 --restore ——
# 原因见 print_db_restore_procedure 的注释（dump 不带 --clean，
# 往有数据的库里灌会撞 CREATE TABLE already exists，然后整份恢复回滚）。
log "  万一要退（**会丢掉 ${DUMP} 之后的写入**，不可逆）："
print_db_restore_procedure "$DUMP"

# 迁移在**暂存目录**里跑。两条配置各自负责一半，缺一不可：
#   ``script_location = %(here)s/migrations`` 里的 ``%(here)s`` 是
#     alembic.ini 所在目录 —— 迁移链来自这一版；
#   ``prepend_sys_path = .`` 把 ``app`` 包也解析到这一版 ——
#     迁移脚本里 ``from app...`` 拿到的是新代码而不是旧的。
# 于是 head 是「这一版要求的 head」，而不是「上一版知道的最大 head」。
#
# ---------------------------------------------------------------------------
# **为什么迁移仍然排在切产物之前（这是有意的，不是疏忽）**
# ---------------------------------------------------------------------------
# 顺序反过来（先切代码、再迁移）并不会让「库与代码不一致」消失，只会让
# 它换一个形状出现：切完代码但还没迁移时，磁盘上是新代码、库里是旧
# schema，而跑的仍是上一版 —— 那时按新代码的启动闸门去重启会直接被拒
# （schema_version.py 是 fail-closed 的：库比代码旧 → 拒绝启动）。
#
# **真正决定顺序的是启动闸门**：新代码要求库停在 head，新代码启动前
# 数据库必须已经是 head。所以库必须先到位。代价是「库已迁移、代码没换」
# 这个窗口存在 —— 脚本对此的处理不是假装它不存在，而是：
#   1. 失败时**如实说明**当前处在什么状态（见下面的失败分支）；
#   2. 给出两条明确的出路：重新发布（迁移幂等，会接着往下走）
#      或回退库（不可逆、会丢写入，所以只打印命令，不自动做）；
#   3. 之后任何一步失败，trap 把代码与前端产物换回上一版（见文件头
#      「出事时的自动回退」），所以现网不会停在「新旧混在一起」的状态。
#
# 「库已迁移、代码没换」不是本脚本能消灭的状态 —— 消灭它需要停服迁移
# 或多阶段发布，那是另一个量级的改动。这里做的是：**窗口尽量短、
# 状态如实、自动退回到可重发的状态**。
# ---------------------------------------------------------------------------
# 演练（CWQ_DEPLOY_DRILL_PREFLIGHT_FAIL=1）的前置检查
# ---------------------------------------------------------------------------
# 演练把预检打成失败，而预检那道闸在**迁移之后**。若这一版带着新迁移，
# 演练本身就是一次「把生产库升到新 head 然后失败退出」—— 留下
# 「旧代码 + 新 schema」这个最糟的组合（上一版代码拒绝在新 schema 上启动，
# 机器一重启就起不来）。
#
# 所以演练只在**这一版没有新迁移**时允许。判据就用 preflight 自己 ——
# **迁移之前**跑它：退出码 3 就说明「库还没到这一版的 head」，也就是
# 「这一版带着新迁移」；退出码 0 说明库已经在这版的 head，迁移是空操作，
# 这次演练不会动库。
#
# （这里多跑一次 preflight 是有意的：它把「演练会不会动库」这件事从
# 「文档里写着的前提」变成「脚本自己验过的事实」。）
if [[ "${CWQ_DEPLOY_DRILL_PREFLIGHT_FAIL:-0}" == "1" ]]; then
  drill_rc=0
  # 与启动预检闸同一个口径：cwd 用现网后端目录（.env 按 cwd 解析），
  # 脚本用这一版的那份（问的是「这一版的代码认不认现在的库」）。
  ( cd "${APP:?}/backend" && "$VENV/bin/python" "$INCOMING/scripts/preflight.py" ) >/dev/null 2>&1 || drill_rc=$?
  if [[ $drill_rc -ne 0 ]]; then
    # **退出码要分开读**（preflight.py 的约定：3 = schema 对不上，4 = 数据库
    # 连不上，1 = 预检本身坏了）。两种都拒绝演练，但原因完全不同 —— 一律说成
    # 「这一版带着新迁移」会把人引到「先正常发布一版」那条路上，而库根本连不上。
    if [[ $drill_rc -eq 3 ]]; then
      die "演练拒绝执行：库还没到这一版的 head（预检退出码 3）。
   这一版带着新迁移 —— 演练会把生产库升到新 head 然后失败退出，
   留下「旧代码 + 新 schema」（上一版代码拒绝在新 schema 上启动）。
   先把这一版正常发布出去，或者用一份没有新迁移的产物来演练。
   **库一个字节都没动**，现网代码、产物与服务都没改。"
    fi
    die "演练拒绝执行：迁移前的预检没跑通（退出码 ${drill_rc}）。
   这不是「这一版带着新迁移」—— 是「迁移是不是空操作」这件事**没有被证实**
   （4 = 数据库连不上，5 = 缺 avifenc，1 = 预检本身坏了，
   见 backend/scripts/preflight.py）。
   演练要证明的前提既然验不了，就不允许它动库。
   **库一个字节都没动**，现网代码、产物与服务都没改。"
  fi
  log "  演练前置检查：库已经在这版的 head（迁移是空操作，这次演练不会动库）"
fi

# 迁移**之前**库停在哪一版。用来判「这次迁移到底动了库没有」——
# 「库里已经在这版的 head」时 upgrade 是空操作，这时 DB_MIGRATED 必须保持 0：
# 否则失败报告会说「库已经前进、现网跑的是旧代码」，而库一个字节都没动。
# ``|| true`` 不能省：`set -o pipefail` 下 alembic 一失败整条管道就非零，
# 而 `VAR="$(…)"` 是简单命令 —— `set -e` 会**直接静默退出**，一句原因都不打。
# 读不到就当空串，下面的判定已经把它按「可能动了库」处理。
SCHEMA_REV_BEFORE="$( cd "$INCOMING" && "$VENV/bin/alembic" current 2>/dev/null | tail -1 )" || true
if ! ( cd "$INCOMING" && "$VENV/bin/alembic" upgrade head ); then
  log "❌ 数据库迁移失败"
  log "   现网代码、前端产物与服务**都未改动**（线上跑的仍是上一版）"
  if [ -n "${VENV_SNAPSHOT_DIR:-}" ]; then
    log "   依赖会被换回上一版（快照：${VENV_SNAPSHOT_DIR}）—— 由 trap 自动完成"
  fi
  log "   **但库可能已经迁了一半** —— 这是本次发布唯一动过的东西"
  log "     退路在 ${DUMP}，**完整的两步流程**（第 1 步不可逆：会丢掉备份之后的写入）："
  print_db_restore_procedure "$DUMP"
  log "   多数情况下**不需要动库**：迁移是幂等的，修好之后重新发布一次，"
  log "   alembic 会从当前 revision 接着往下走。"
  log "   修好 revision 后重新发布即可；新代码留在 ${INCOMING}"
  exit 1
fi
SCHEMA_REV="$( cd "$INCOMING" && "$VENV/bin/alembic" current 2>/dev/null | tail -1 )" || true
# **只有 revision 真的变了才算「库动了」。** 两个 revision 都读到了、而且相等
# ⇒ upgrade 是空操作 ⇒ 后面所有「库已经前进 / 旧代码在新 schema 上跑」的
# 措辞都不该出现（那会把一次没动库的失败说成最糟的形态，误导处置）。
# 读不到（空串）时无法证明「没动」—— 那种情况按「动了」处理，宁可话多不可漏说。
if [[ -n "$SCHEMA_REV" && "$SCHEMA_REV" == "$SCHEMA_REV_BEFORE" ]]; then
  log "  schema 版本：${SCHEMA_REV}（与迁移前相同 ⇒ 这次迁移是空操作，库没动）"
else
  DB_MIGRATED=1
  log "  schema 版本：${SCHEMA_REV:-<未知>}（迁移前：${SCHEMA_REV_BEFORE:-<未知>}）"
fi

# ---------------------------------------------------------------------------
# 启动预检：**旧进程还在服务的时候**，用这一版的代码先验一遍「能不能起」
# ---------------------------------------------------------------------------
# **它为什么必须排在这里（迁移之后、切现网代码之前）。**
#
# 2026-11-04 那次发布就是这么挂的：preflight 退出码 3（schema 版本对不上）
# 把服务停下之后再也没起来，4 分钟内所有请求都是 502。根因不是 preflight
# 拦错了人，而是**它长在「停服务」之后**：
#
#     systemctl restart cwq-api
#       ├─ 旧进程停了          ← 服务从这一刻起就没了
#       ├─ ExecStartPre=preflight.py 跑一遍 → 退出码 3 → **新进程没起来**
#       └─ 于是服务是「停着」的形态，而不是「没发版」的形态
#
# 那个形态最坏的地方在于**它看起来像发布成功了**：迁移跑了、产物切了、
# 日志里也有「重启服务」，只有服务没起来 —— 而运维的第一反应往往是
# 「再发一次」，于是在坏的那一版上又跑一遍迁移。
#
# 所以这里把同一道闸**挪到旧进程还在服务的时候**：
#   * 预检用的是**这一版的代码**（暂存目录 ${INCOMING}，不是现网那份旧的）、
#     **现网的 venv**、**现网的 .env**（${INCOMING}/.env 是指向它的软链）；
#   * 跑的是**同一个入口** scripts/preflight.py（与 unit 的 ExecStartPre 同源）；
#   * **不通过就中止**：现网代码没切、前端产物没切、服务没停 ——
#     线上仍是上一版在跑，一个字节都没换。
#
# 为什么必须排在迁移之后：这一版的代码要求库停在**这一版**的 head，
# 迁移之前跑它必然报「版本对不上」—— 那不是故障，那是还没到检查的时候。
# 为什么必须排在切产物之前：切了产物再失败，trap 会把代码换回上一版，
# 而库已经是新的 → 上一版代码拒绝在新 schema 上启动（启动闸门 fail-closed），
# 留下的正是「库已迁移、代码没换」这个最糟的组合。
#
# **与 unit 里那道 ExecStartPre 不是重复**（理由见 deploy/systemd/cwq-api.service
# 里的说明）：这一道拦的是「发版前」，那一道拦的是「起进程前」。
# ---------------------------------------------------------------------------
preflight_gate(){
  local rc=0
  # **cwd 用现网的后端目录，脚本用这一版的那份** —— 两边各有理由：
  #
  #   cwd=$APP/backend   .env 是**相对 cwd** 解析的（config.py 的
  #                      ``_env_file_path`` 明说了这一点）。unit 的
  #                      WorkingDirectory 就是 $APP/backend，所以只有用这个
  #                      cwd，预检读到的才是**真启动会读的那个 .env**。
  #                      用 $INCOMING 也行得通，但那只是因为它里面有一根
  #                      指向现网 .env 的软链 —— 靠软链而不是靠同一个 cwd，
  #                      多了一层「软链没建/建错」的失败面。
  #
  #   $INCOMING/scripts/preflight.py
  #                      preflight.py 把 ``Path(__file__).parents[1]`` 插进
  #                      sys.path[0]、schema_version 又从 ``__file__`` 推出
  #                      BACKEND_ROOT —— 所以「跑哪一份代码、查哪条迁移链」
  #                      由**脚本路径**决定，与 cwd 无关。用 $INCOMING 的那份
  #                      = 用**这一版的代码**验（这才是要验的东西）。
  ( cd "${APP:?}/backend" && "$VENV/bin/python" "$INCOMING/scripts/preflight.py" ) || rc=$?

  # 演练开关：让这道闸**真的失败**，用来在生产上证明
  # 「preflight 失败 ⇒ 服务一秒都没停」（2026-11-13 的验收项之一）。
  # 真实预检照常跑（它的输出留在日志里），只是结果被改成失败。
  if [[ "${CWQ_DEPLOY_DRILL_PREFLIGHT_FAIL:-0}" == "1" ]]; then
    log "  ⚠️  演练（CWQ_DEPLOY_DRILL_PREFLIGHT_FAIL=1）：把预检结果打成失败"
    rc=3
  fi

  if [[ $rc -eq 0 ]]; then
    log "  启动预检通过（这一版的代码 + 迁移后的库）"
    return 0
  fi

  log "❌ 启动预检不通过（退出码 ${rc}）"
  log "   **服务一秒都没停过** —— 正在跑的仍是上一版。"
  log "   现网代码、前端产物都还没切，这一版没有上线。"
  log "   预检的退出码是有含义的："
  log "     3 = schema 版本对不上 → 库没到这一版要求的 head（迁移没跑到位/打错了库）"
  log "     4 = 数据库连不上     → 查 postgresql.service / 网络 / 连接串"
  log "     5 = 缺 avifenc       → 先 apt-get install -y libavif-bin 再发布"
  log "     1 = 其它（预检本身坏了，比如 migrations 目录没跟着代码走）"
  # **库已经前进了这件事必须在这里说清楚。** 接口上「发布没上线」是对的，
  # 但库**不是**没动的：这次发布唯一改了就回不去的东西就是它。
  if [[ "${DB_MIGRATED:-0}" == "1" ]]; then
    log "   ⚠️  **库可能已经迁到 ${SCHEMA_REV:-<未知>}**（迁移在预检之前跑过；"
    log "       revision 变了，或两次探测有一次读不到 —— 读不到时不假装「没动」）。"
    log "       现网这份**旧代码正在新 schema 上跑**：读一般没问题，"
    log "       **写可能失败**（新迁移改了列类型/加了非空列/加了唯一约束，"
    log "       旧代码的写入都可能撞上）。"
    log "       别把「服务没停」当成「什么都没变」—— 先看 api.err.log 有没有写失败。"
  fi
  if [[ $rc -eq 3 && "$DB_MIGRATED" == "1" && "${CWQ_DEPLOY_DRILL_PREFLIGHT_FAIL:-0}" != "1" ]]; then
    log "   ⚠️  库已经迁到 ${SCHEMA_REV:-<未知>}，但预检说对不上："
    log "      迁移链与这一版的代码对不上。多数情况**不需要动库**（迁移是幂等的），"
    log "      修好之后重新发布一次即可。"
  fi
  # 「库有没有前进」这件事**必须在这里说**：这一步失败时 trap 走的是
  # 「发布已生效」那条分支（ROLLBACK_SCOPE 仍是 none），那句
  # 「不要直接重启服务」不会打印 —— 见 warn_db_migrated 的注释。
  warn_db_migrated
  return $rc
}

log "  启动预检（用这一版的代码；旧进程仍在服务，预检不过就不切产物、不重启）"
if ! preflight_gate; then
  # trap 会接手：代码没切（CODE_SWITCHED=0）⇒ 依赖回退成旧版，
  # 「代码与依赖必须同版本」这条不变量不能破。库不回退（见 trap 的说明）。
  exit 1
fi

# ---------------------------------------------------------------------------
# 套接字激活检查：这次发版会不会在重启窗口产生 502
# ---------------------------------------------------------------------------
# **这关系到「这次发版会不会 502」，所以它必须在切产物之前问。**
#
# 套接字归 systemd 所有（cwq-api.socket）时，重启服务不会让 :8000 消失：
# 旧进程退出、新进程接过来，中间那几秒里新来的请求**排队等 accept**，
# 对外是「晚几秒应答」而不是「502」。
#
# 套接字归应用自己时（迁移前的老形态），旧进程一退，:8000 上就没人监听，
# nginx 的 connect() 被拒 → **每一个请求都是 502**
# （生产 error_log 里 ``connect() failed`` 历史 153 条，全部落在发版窗口）。
#
# 两件事必须同时成立，缺一件都不能重启：
#   1) 已安装的 cwq-api.service 用 --fd 接套接字（否则它会自己去 bind :8000，
#      与 systemd 持有的监听套接字抢 → EADDRINUSE → 服务起不来）；
#   2) cwq-api.socket 处于 active（否则 Requires 会在启动服务时把它拉起来，
#      而那一刻**旧进程还握着那个监听套接字的 dup** + 套接字单元自己也要 bind
#      → EADDRINUSE → socket 单元起不来 ⇒ 服务跟着起不来）。
#
# 判据要**避开注释**：unit 里到处是注释，正则全文匹配会把「注释里提到
# --fd」当成「服务真的用 socket 激活」。
SOCKET_UNIT="cwq-api.socket"

# 已安装的 cwq-api.service **合并 drop-in 之后**的正文（注释已剥掉）。
#
# drop-in（``cwq-api.service.d/*.conf``）能整段改写 [Service]，包括
# ``ExecStart=`` 赋空清空列表、下一行再重写 —— 只看主文件会把「drop-in 里才有的
# --fd」和「drop-in 里多出来的 --fd 4」一起漏掉。socket 侧的 ListenStream 早就
# 是这么读的，service 侧不能落后。
#
# **已知局限**：合并只看「文本里出现过什么」，不做列表语义。主文件写 --fd 3、
# drop-in 又把它清空改成 --host/--port 这种「改写回老形态」的情况，这里仍会
# 判成 socket 形态 —— 但下一道 ``unit_loaded_uses_fd``（问 systemd 实际在用
# 哪条 ExecStart）会把它拦下来，所以不会放行。
service_unit_code(){
  local unit="$SYSTEMD_UNIT_DIR/cwq-api.service"
  [[ -f "$unit" ]] || return 1
  local code d
  code="$(sed -e 's/[[:space:]]*#.*$//' "$unit")"
  for d in "$unit".d/*.conf; do
    [[ -f "$d" ]] || continue
    code+=$'\n'"$(sed -e 's/[[:space:]]*#.*$//' "$d")"
  done
  printf '%s\n' "$code"
}
unit_uses_socket_fd(){
  local unit="$SYSTEMD_UNIT_DIR/cwq-api.service"
  [[ -f "$unit" ]] || return 1
  # **不用 `sed | grep -q` 的管道**：``grep -q`` 一匹配就退出，上游 sed 收到
  # SIGPIPE → ``set -o pipefail`` 把整条管道判成 141 → 「用了 socket 激活」
  # 会被误判成「没用」。先落成变量再匹配，管道里就没有会早退的读方。
  local code
  code="$(service_unit_code)"
  # `--fd 3` 与 `--fd=3` 两种写法都算数（systemd 的 ExecStart 两种都能用）。
  # **fd 号必须是 3**：systemd 的 LISTEN_FDS 约定里**第一个**套接字固定在 fd 3，
  # 而 start_server.py 把这个号原样交给 uvicorn。写 `--fd 4` 就是去接「第二个」
  # 套接字 —— 那多半是别的单元的 fd，接过来也没有人在上面 listen。
  grep -qE -- '--fd([[:space:]]+|=)3([[:space:]]|$)' <<<"$code"
}
# 已安装的 socket 单元里**恰好一条** ListenStream。
#
# systemd 按**书写顺序**把监听套接字交给服务，第一个固定是 fd 3（LISTEN_FDS
# 约定）。有第二条（或顺序被调换）时，fd 3 可能指向另一个套接字 ⇒ uvicorn
# 接了一个没人 listen 的 fd ⇒ 请求永远等不到应答（504，而且不报错）。
socket_unit_listen_lines(){
  local unit="$SYSTEMD_UNIT_DIR/cwq-api.socket"
  [[ -f "$unit" ]] || return 1
  local d
  # **drop-in 也要算**，而且**要按 systemd 的列表语义合并**：
  #   * 主 unit 在前，``cwq-api.socket.d/*.conf`` 按文件名字典序在后；
  #   * `ListenStream=` **赋空值 = 清空前面的列表**（这是 drop-in 里「换监听地址」
  #     的标准写法：先清空、再写新值）；
  #   * 赋了值的行追加到列表。
  # 只数「非空行」会把「清空 + 新值」数成两条，从而误停一次完全合法的发布 ——
  # 所以这里按顺序合并，不是简单 grep。
  # （管道里没有早退的读方：sed 写完、awk 读完才结束，pipefail 下不会误判。）
  {
    sed -e 's/[[:space:]]*#.*$//' "$unit"
    for d in "$unit".d/*.conf; do
      [[ -f "$d" ]] || continue
      sed -e 's/[[:space:]]*#.*$//' "$d"
    done
  # **等号两边的空白 systemd 一律忽略**（systemd.syntax(7)）：`ListenStream = x`
  # 是合法写法。两条模式都要放宽 `[[:space:]]*=`，否则它会被数成 **0 条** ——
  # 一次完全合法的发布被「不是恰好一条」拦下来。
  } | awk '
    /^[[:space:]]*ListenStream[[:space:]]*=[[:space:]]*$/      { n = 0; next }
    /^[[:space:]]*ListenStream[[:space:]]*=[[:space:]]*[^[:space:]]/ { a[++n] = $0; next }
    END { for (i = 1; i <= n; i++) print a[i] }
  '
}
socket_unit_has_single_listen(){
  local n
  n="$(socket_unit_listen_lines | grep -c . || true)"
  [[ "$n" == "1" ]]
}
# 已安装的 service 里写了哪些 --fd 号（正常只有一个，且必须是 3）。
unit_fd_numbers(){
  local unit="$SYSTEMD_UNIT_DIR/cwq-api.service"
  [[ -f "$unit" ]] || return 1
  local code
  code="$(service_unit_code)"
  grep -oE -- '--fd([[:space:]]+|=)[0-9]+' <<<"$code" | grep -oE '[0-9]+' || true
}
# 现网是不是 socket 激活的形态 —— 决定「服务起不来」时 nginx 看到的是 502 还是 504：
#   socket 形态 ⇒ 套接字还在 listen、没人应答 ⇒ **504**（挂到 proxy_read_timeout）
#   老形态     ⇒ 进程一死端口就没人监听 ⇒ **502**（connect() 被拒）
#
# **是「起不来」，不是「被 stop」**：socket 激活是**按需**的 —— 被 stop 的服务
# 会被下一个入站连接**重新拉起来**（systemd 257 容器实测：停掉 1 秒后又变
# active，端口一直有人监听）⇒ 那种形态下请求是**延迟后的 200**，不是 504。
# 只有「服务起不来」（代码坏了、启动预检失败、依赖装不上）才是没人应答的 504。
socket_form_installed(){
  [[ -f "$SYSTEMD_UNIT_DIR/cwq-api.socket" ]] && unit_uses_socket_fd
}
# [Unit] 里的 Requires=cwq-api.socket 与 After=cwq-api.socket **两条都要有**，
# 但两者的分量**不一样**，别把理由写反：
#
#   * **Requires=** 是真正必需的：启服务时把 socket 单元一起拉起来（没有它、
#     socket 单元又没被 sockets.target 起来时，**根本没有套接字可交** ⇒
#     LISTEN_FDS 为空 ⇒ uvicorn 用 fd 3 直接 EBADF），以及「停 socket 时服务
#     跟着停」。
#   * **After=** **不是** fd 传递的前提：socket 单元对它激活的那个服务有**隐式
#     Before=**（systemd.socket(5) 的 Implicit Dependencies），本模板里还显式写了
#     `Before=cwq-api.service`。所以缺 After= 不会让 fd 传不过去（容器实测：
#     只写 Requires= 也能拿到 LISTEN_FDS=1）。这里仍然要求它，是因为**模板与迁移
#     清单里就是这一对** —— 缺一条说明 unit 被人手改过，先补齐再发版。
unit_has_socket_dependency(){
  local unit="$SYSTEMD_UNIT_DIR/cwq-api.service"
  [[ -f "$unit" ]] || return 1
  local code
  code="$(service_unit_code)"
  # **等号两边的空白 systemd 一律忽略**（systemd.syntax(7)）：`Requires = x`
  # 与 `Requires=x` 是同一句话。正则必须跟着放宽，否则合法的 unit 会被判成
  # 「缺 Requires」而**停掉一次完全合法的发布**。
  grep -qE -- '^[[:space:]]*Requires[[:space:]]*=[[:space:]]*.*cwq-api\.socket' <<<"$code" || return 1
  grep -qE -- '^[[:space:]]*After[[:space:]]*=[[:space:]]*.*cwq-api\.socket' <<<"$code" || return 1
  return 0
}
# service 里**有没有** Require=cwq-api.socket（不含 After= 那一半）。
# 「服务自己 bind :8000」时，只要有这一行，重启服务就会先把 socket 拉起来抢端口。
service_requires_socket(){
  local code
  code="$(service_unit_code)" || return 1
  grep -qE -- '^[[:space:]]*Requires[[:space:]]*=[[:space:]]*.*cwq-api\.socket' <<<"$code"
}
# 套接字单元监听的地址必须**就是 nginx 走的那个地址**。
# 监听别的地址时：服务起来了、端口也「在」，但 nginx 连的 127.0.0.1:8000 上
# 根本没人监听 → connect() 被拒 → **每个请求都是 502**（而且不报错，
# 因为一切看起来都正常）。
socket_listen_is_nginx_target(){
  local listen
  listen="$(systemctl show "$SOCKET_UNIT" -p Listen --value 2>/dev/null || true)"
  # systemd 的 Listen 属性是**逐行**打印的，每行是「<地址> (<类型>)」
  # （生产机实测：``/run/systemd/journal/socket (Datagram)``、
  # ``vsock::22 (Stream)``）—— TCP 的那条就是 ``127.0.0.1:8000 (Stream)``。
  # 这里**按整行**比对地址部分：子串匹配会把 ``127.0.0.1:80001`` 也当成命中。
  grep -qE '^127\.0\.0\.1:8000([[:space:]]*\(.*\))?[[:space:]]*$' <<<"$listen"
}
# 这一份代码认不认 --fd（socket 激活的入口）。
#
# **unit 与代码是一对，改一个必须改另一个。** `--fd` 是
# scripts/start_server.py 这一版才有的参数：用这个 unit 去起一份**不认这个
# 参数**的代码，argparse 直接退出 → **服务起不来**（比 502 窗口更糟）。
#
# 所以迁移的顺序是硬的：**先发一版认 --fd 的代码（unit 还是老形态，服务照常
# 起），再改 unit**。顺序反了就是「用 --fd 去起旧代码」。
code_supports_fd(){
  local f="$1/scripts/start_server.py"
  [[ -f "$f" ]] || return 1
  # 认「真的注册了这个参数」，而不是「文件里出现过 --fd 这个字样」——
  # 注释里写一句「uvicorn --fd 3」不算数（老代码里到处都是这种注释）。
  # 所以先剥掉 `#` 之后的正文再匹配，与上面判 unit 的那几处同一个口径。
  local code
  code="$(sed -e 's/#.*$//' "$f")"
  grep -qE -- "add_argument\(['\"]--fd['\"]" <<<"$code"
}
# systemd **实际在用**的 ExecStart 里有没有 --fd。
#
# **为什么要单独问一次**：systemd 把 unit 文件读进自己的缓存，`daemon-reload`
# 之前它一直用缓存里那一份。改了磁盘上的 cwq-api.service 但忘了 daemon-reload ⇒
# 文件里写着 --fd，systemd 用的却还是 --host/--port ⇒ uvicorn 自己 bind :8000
# → 与 socket 单元抢 → EADDRINUSE → **服务起不来**（比 502 窗口更糟）。
unit_loaded_uses_fd(){
  local exec
  exec="$(systemctl show cwq-api.service -p ExecStart --value 2>/dev/null || true)"
  [[ -n "$exec" ]] || return 1
  grep -qE -- '--fd([[:space:]]+|=)3([[:space:]]|$)' <<<"$exec"
}
# **fd 号必须是 3，而且 unit 里不该有第二个 --fd。**
# 放在 `if unit_uses_socket_fd` **之前**查：两种写法都要抓出来 ——
# 只写 `--fd 4`（前面判 false ⇒ 会落进「老形态」那一支，说法与事实不符），
# 和 `--fd 3 --fd 4`（前面判 true，**但 argparse 后一个覆盖前一个**，
# uvicorn 实际去接 4）。后者放在分支里面就查不到了。
bad_fd="$(unit_fd_numbers | grep -v '^3$' || true)"
if [[ -n "$bad_fd" ]]; then
  warn_db_migrated
  die "已安装的 ${SYSTEMD_UNIT_DIR}/cwq-api.service 里的 --fd 号是 ${bad_fd}，
   但 **fd 号必须是 3**：systemd 的 LISTEN_FDS 约定里**第一个**套接字固定在 fd 3，
   而 start_server.py 把这个号原样交给 uvicorn。--fd 4 接的是「第二个」套接字
   —— 那多半是别的单元的 fd，接过来也没有人在上面 listen。
   **这一版没有上线**：代码没切、产物没切、服务也没重启。
   改成只写一个 --fd 3（改完 systemctl daemon-reload），然后**重跑一次 deploy.sh**。"
fi
if unit_uses_socket_fd; then
  # ---- 半迁移形态：unit 认 --fd，但 [Unit] 里缺 Requires/After ----
  # 三种组合的后果各不相同，所以**逐条查**，不合并成一个「像 socket 激活就算过」：
  #   有 --fd + 有 Requires/After  ⇒ 真的 socket 激活
  #   有 --fd + 缺 Requires=       ⇒ **套接字可能根本没人拉起**（socket 单元没被
  #        sockets.target 起来时）⇒ 服务拿不到 fd 3 ⇒ EBADF ⇒ 单元 failed
  #   有 --fd + 缺 After=          ⇒ **不会坏**（socket 单元自带隐式 Before=），
  #        只是 unit 与模板/迁移清单对不上，说明有人手改过
  if ! unit_has_socket_dependency; then
    warn_db_migrated
    die "已安装的 ${SYSTEMD_UNIT_DIR}/cwq-api.service 里有 --fd，
   但 [Unit] 里**缺 Requires=cwq-api.socket 或 After=cwq-api.socket**。
   这是「迁移做了一半」的形态，**这两行的分量不一样**：
     * **Requires= 缺了**（这一条真会坏）⇒ 启服务时没人保证 socket 单元被拉起
       （它只被 sockets.target 在开机时带起来），那个形态下 LISTEN_FDS 是空的
       ⇒ uvicorn 用 fd 3 直接 EBADF ⇒ 单元 failed；另外停 socket 也不会把服务
       带走，止血时容易漏。
     * **After= 缺了**（这一条不会坏）⇒ socket 单元对它激活的服务有**隐式
       Before=**，fd 该传还是传。要求它是因为模板与迁移清单里就是这一对，
       缺一条说明 unit 被人手改过 —— 先补齐，别留一个没人解释的差异。
   **这一版没有上线**：代码没切、产物没切、服务也没重启。
   补齐这两行（改完**必须 systemctl daemon-reload**）：
     [Unit]
     Requires=cwq-api.socket
     After=cwq-api.socket
   然后**重跑一次 deploy.sh**。"
  fi
  # **文件里写了 --fd ≠ systemd 在用 --fd。** systemd 读的是自己的缓存，
  # 忘了 daemon-reload 时它仍按旧的 ExecStart（--host/--port）起服务：
  # uvicorn 自己 bind :8000 → 与 socket 单元抢 → EADDRINUSE → 服务起不来。
  if ! unit_loaded_uses_fd; then
    warn_db_migrated
    die "磁盘上的 ${SYSTEMD_UNIT_DIR}/cwq-api.service 已经写了 --fd，
   但 **systemd 用的还是缓存里的旧 ExecStart**（没有 systemctl daemon-reload）。
   现在重启会按旧的 --host/--port 起服务 → uvicorn 自己 bind :8000
   → 与 ${SOCKET_UNIT} 抢同一个地址 → EADDRINUSE → **服务起不来**。
   **这一版没有上线**：代码没切、产物没切、服务也没重启。
   systemd 报的 ExecStart 是：
     $(systemctl show cwq-api.service -p ExecStart --value 2>/dev/null || echo '<问不到>')
   **先看有没有 drop-in 把 ExecStart 改回去了**：
     grep -n 'ExecStart' ${SYSTEMD_UNIT_DIR}/cwq-api.service.d/*.conf 2>/dev/null
   drop-in 里再写一次 ``ExecStart=...--host/--port`` 时，主文件里的 --fd 会被
   **整条覆盖** —— 那个形态下 daemon-reload 一百次也还是 --host/--port，
   要改的是 drop-in 本身（改完一样要 daemon-reload）。
   否则先让它读到新配置，再重跑 deploy.sh：
     systemctl daemon-reload
     systemctl show cwq-api.service -p ExecStart --value   # 这里应当能看到 --fd 3"
  fi
  # socket 单元必须**已经装好**，而且**只有一条 ListenStream**：
  #   * 找不到文件 ⇒ Requires= 指向一个不存在的单元 ⇒ 服务起不来；
  #   * 两条 ListenStream ⇒ fd 3 可能指向另一个套接字 ⇒ 请求永远等不到应答。
  if [[ ! -f "$SYSTEMD_UNIT_DIR/cwq-api.socket" ]]; then
    warn_db_migrated
    die "已安装的 cwq-api.service 用 --fd，但**找不到已安装的 ${SOCKET_UNIT}**
   （${SYSTEMD_UNIT_DIR}/${SOCKET_UNIT} 不存在）。
   Requires=${SOCKET_UNIT} 指向一个不存在的单元 ⇒ 服务起不来。
   **这一版没有上线**：代码没切、产物没切、服务也没重启。
   先把它装上（改完必须 systemctl daemon-reload）：
     cp deploy/systemd/cwq-api.socket ${SYSTEMD_UNIT_DIR}/ && systemctl daemon-reload
   然后**重跑一次 deploy.sh**。"
  fi
  if ! socket_unit_has_single_listen; then
    warn_db_migrated
    die "已安装的 ${SYSTEMD_UNIT_DIR}/${SOCKET_UNIT} 里**不是恰好一条 ListenStream**
   （现在有 $(socket_unit_listen_lines | grep -c . || true) 条）：
     $(socket_unit_listen_lines | tr '\n' ' ')
   systemd 按**书写顺序**把监听套接字交给服务，**第一个固定是 fd 3**
   （LISTEN_FDS 约定）—— 多一条或顺序变了，fd 3 就可能指向另一个套接字
   ⇒ uvicorn 接了一个没人 listen 的 fd ⇒ 请求永远等不到应答（504，而且不报错）。
   **这一版没有上线**：代码没切、产物没切、服务也没重启。
   只留一条 ListenStream=127.0.0.1:8000，然后**重跑一次 deploy.sh**。"
  fi
  if ! code_supports_fd "$INCOMING"; then
    warn_db_migrated
    die "已安装的 ${SYSTEMD_UNIT_DIR}/cwq-api.service 用的是 --fd，
   但**这一版的代码不认 --fd**（${INCOMING}/scripts/start_server.py 里没有）。
   用这个 unit 起这一版 → argparse 报错 → **服务起不来**。
   这一版没有上线：代码没切、产物没切、服务也没重启。
   两个出路：
     1) 发一版认 --fd 的代码（这一版就是）—— 推荐
     2) 把已安装的 unit 改回 --host/--port（那就退回「每次发版都有 502 窗口」的老形态）"
  fi
  if ! code_supports_fd "${APP:?}/backend"; then
    log "  ⚠️  现网正在跑的这份代码**不认 --fd**（${APP}/backend/scripts/start_server.py 里没有）"
    log "     ⇒ 万一这次发布失败、trap 把代码回退到它，服务会起不来（unit 仍用 --fd）。"
    log "     正确的迁移顺序是**先发一版认 --fd 的代码，再改 unit**；现在就改 unit 属于顺序反了。"
  fi
  if ! systemctl is-active --quiet "$SOCKET_UNIT"; then
    # 中止而不是「照样发」：这个状态下重启的结果不是「有 502 窗口」，
    # 而是**服务根本起不来**（socket 单元 bind 失败）。
    warn_db_migrated
    die "服务已经是 socket 激活的，但 ${SOCKET_UNIT} **没有在跑**。
   现在重启会出事：Requires=cwq-api.socket 会在启动服务时把 socket 单元拉起来，
   而那一刻 :8000 可能还被旧进程占着 → socket 单元 bind 失败 → **服务起不来**。
   **这一版没有上线**：代码没切、产物没切、服务也没重启。
   先让监听套接字有人持有，再发版：
     systemctl start ${SOCKET_UNIT} && systemctl is-active ${SOCKET_UNIT}
   若这一步报 Address already in use，说明旧进程还占着 :8000 ——
   那是「socket 迁移还没做完」的形态，按一次性迁移的顺序来
   （见 deploy/systemd/cwq-api.socket 的说明；中间 :8000 会短暂没人监听，
   安排在低峰窗口）：
     systemctl stop cwq-api && systemctl start ${SOCKET_UNIT}
   然后**重跑一次 deploy.sh**（新代码切上去之后，服务才会用 --fd 起来）。
   别直接把 :8000 交还给进程（systemctl start cwq-api 会自己去 bind，
   而 socket 单元已经占着它 → EADDRINUSE）。"
  fi
  # 不是致命闸：现在能跑，机器重启之后才会出事 —— 丢的是「开机后 :8000 上
  # 有人在监听」这件事本身，**不是「服务拿不到 fd」**：服务开机自启时会经
  # Requires= 把 socket 单元一起拉起来，After= 保证它先 listen 再 exec。
  # 真正的风险是**两个单元都没 enable**：开机后没人 listen、也没人按需拉起
  # ⇒ 直到有人手工 start 之前，每个请求都是 connect() 被拒 ⇒ 502。
  if ! systemctl is-enabled --quiet "$SOCKET_UNIT" 2>/dev/null; then
    log "  ⚠️  ${SOCKET_UNIT} 现在在跑，但**没有 enable** ⇒ 机器重启后它不会自己起来"
    log "     （开机自启的服务会经 Requires= 把它拉起来；两个单元都没 enable 时，"
    log "      开机后 :8000 上没人监听、也没有谁按需拉起 ⇒ 手工 start 之前全是 502）。"
    log "     建议：systemctl enable ${SOCKET_UNIT}"
  fi
  if ! socket_listen_is_nginx_target; then
    # 监听的不是 nginx 连的那个地址 ⇒ 端口「在」，但没人**在那个地址上**应答。
    # 现象是 connect() 被拒 ⇒ 每个请求 502，而所有日志都看起来正常。
    warn_db_migrated
    die "${SOCKET_UNIT} 监听的地址不是 nginx 连的那个地址。
   nginx 的 upstream 是 127.0.0.1:8000（deploy/nginx/*.conf），
   而 systemd 报的 Listen 是：
     $(systemctl show ${SOCKET_UNIT} -p Listen --value 2>/dev/null || echo '<问不到>')
   监听别的地址时：服务起来了、端口也「在」，但 nginx 连的 127.0.0.1:8000 上
   **根本没人监听** → connect() 被拒 → **每个请求都是 502**。
   **这一版没有上线**：代码没切、产物没切、服务也没重启。
   改 ListenStream=127.0.0.1:8000（改完 systemctl daemon-reload），
   或改 nginx 的 upstream 指向它实际监听的地址 —— 两边必须一致。"
  fi
  log "  socket 判定：--fd ✔ / Requires+After ✔ / ${SOCKET_UNIT} active ✔ / Listen=127.0.0.1:8000 ✔"
  log "  监听套接字由 ${SOCKET_UNIT} 持有 —— 重启期间 :8000 不会没人监听（不会有 connect() failed）"
else
  # **已安装的 unit 还在自己 bind，但 socket 单元已经在跑** —— 这是「迁移做了一半」
  # 的形态，比「没迁移」危险得多：Requires=cwq-api.socket 会让 restart **先把
  # socket 单元拉起来占住 127.0.0.1:8000**，然后老形态的 ExecStart 再去 bind
  # 同一个地址 → EADDRINUSE → **服务根本起不来**（比「有 502 窗口」糟得多）。
  # 所以这一支也要先问 socket 单元的状态，不能只看 unit 里有没有 --fd。
  # 「服务自己 bind」时，只要 socket 单元会在**重启服务的那一刻**占住 :8000，
  # 后果就是 EADDRINUSE、服务起不来。两条触发路径，**都要拦**：
  #   a) 它现在就在跑 ⇒ :8000 已经归 systemd 持有；
  #   b) service 里写了 Requires=cwq-api.socket ⇒ 重启服务时 systemd 先把它
  #      拉起来 bind :8000。**这条 `systemctl disable` 挡不住**（disable 只影响
  #      开机，Requires 是按需拉起的）—— 所以这里不能只警告"下次开机会出事"。
  requires_socket=0
  service_requires_socket && requires_socket=1
  socket_active=0
  systemctl is-active --quiet "$SOCKET_UNIT" && socket_active=1
  if [[ "$socket_active" == "1" || "$requires_socket" == "1" ]]; then
    warn_db_migrated
    if [[ "$requires_socket" == "1" && "$socket_active" == "0" \
          && ! -f "$SYSTEMD_UNIT_DIR/${SOCKET_UNIT}" ]]; then
      # **机理不同，别一律说 EADDRINUSE**：依赖单元**不存在**时 systemd 直接
      # 拒绝启动服务（systemd.unit(5)），端口冲突根本没有发生。
      die "已安装的 ${SYSTEMD_UNIT_DIR}/cwq-api.service 还是**自己 bind** 的形态（没有 --fd），
   但它写了 Requires=${SOCKET_UNIT}，而那个单元**文件根本不存在**
   （${SYSTEMD_UNIT_DIR}/${SOCKET_UNIT} 不在）。
   结果是**服务起不来**：systemd 的依赖单元不存在 ⇒ 直接拒绝启动服务
   （systemd.unit(5)），而不是「抢 :8000 的 EADDRINUSE」—— 现象一样难看，
   但排查方向完全不同，别去查端口。
   这一版没有上线：代码没切、产物没切、服务也没重启。
   两个出路：
     1) 把 ${SOCKET_UNIT} 装上、迁移做到位（推荐，见 deploy/systemd/cwq-api.socket）
     2) 把 service 里的 Requires=cwq-api.socket 去掉（连同 After=），
        **改完 systemctl daemon-reload** —— 退回老形态"
    fi
    die "已安装的 ${SYSTEMD_UNIT_DIR}/cwq-api.service 还是**自己 bind** 的形态（没有 --fd），
   而 ${SOCKET_UNIT} 会在重启服务时占住 127.0.0.1:8000：
     * 它现在就在跑（:8000 已经归 systemd 持有）；或
     * service 里写了 Requires=cwq-api.socket ⇒ 重启服务时 systemd 会先把它拉起来
       （**systemctl disable 挡不住这条** —— disable 只管开机，Requires 是按需拉起）。
   服务再自己去 bind 同一个地址 → EADDRINUSE → **服务起不来**。
   这一版没有上线：代码没切、产物没切、服务也没重启。
   两个出路（都只差一步）：
     1) 把已安装的 service 改成 socket 形态（Requires/After=cwq-api.socket +
        ExecStart 换成 --fd 3），**改完 systemctl daemon-reload** —— 推荐
     2) 把 socket 单元**彻底移出**这条路：systemctl stop cwq-api.socket，并且
        把 service 里的 Requires=cwq-api.socket 去掉（连同 After=），
        **改完 systemctl daemon-reload** —— 退回「每次发版都有 502 窗口」的
        老形态，但服务能起来"
  elif systemctl is-enabled --quiet "$SOCKET_UNIT" 2>/dev/null; then
    # 这里**不 die**：这次发版确实能跑（现在没人抢 :8000，service 也没有
    # Requires= 把它拉起来）。但**下次开机** sockets.target 会先占住 :8000，
    # 老形态的 ExecStart 再去 bind 同一个地址 → EADDRINUSE → 服务反复起不来。
    # 运维照上面 die 的「出路 2」停了 socket、去了 Requires，却**忘了 disable**，
    # 就会落在这个形态 —— 所以要警告，且**不能**说「这次发版没事」那种话。
    log "  ⚠️  ${SOCKET_UNIT} **已 enable 但没在跑**，service 里也没有 Requires= 指向它"
    log "     ⇒ 这次发版能跑，**但下次开机** sockets.target 会先占住 :8000，"
    log "       而老形态的 ExecStart 会去 bind 同一个地址 → EADDRINUSE → 服务反复起不来。"
    log "     二选一："
    log "       systemctl disable ${SOCKET_UNIT}   # 这次还用不上它，先把开机自启关掉"
    log "       或者把迁移做完（第 2、3 步同一批做，见下面的 0)~3)）"
  fi
  log "  ⚠️  服务**不是** socket 激活的（已安装的 ${SYSTEMD_UNIT_DIR}/cwq-api.service 里没有 --fd）"
  log "     ⇒ 这次发版**仍有 502 窗口**：旧进程一停，:8000 上没人监听，"
  log "        nginx 的 connect() 会被拒，直到新进程 bind 上去。"
  # 「这一版的代码认不认 --fd」与「现网这份代码认不认 --fd」是两件事：
  # 前者决定迁移能不能在这一版之后做，后者决定迁移能不能在这一版之前做。
  incoming_has_fd=0
  current_has_fd=0
  code_supports_fd "$INCOMING" && incoming_has_fd=1
  code_supports_fd "${APP:?}/backend" && current_has_fd=1
  if [[ "$incoming_has_fd" == "1" ]]; then
    log "     这一版的代码**认 --fd**（${INCOMING}/scripts/start_server.py）⇒ 发完就能改 unit。"
  else
    log "     这一版的代码**还不认 --fd** ⇒ 迁移要等下一版（先发一版认 --fd 的代码）。"
  fi
  log "     一次性迁移见 deploy/systemd/cwq-api.socket 的说明："
  log "       0) **顺序是硬的：先代码、后 unit** ——"
  if [[ "$incoming_has_fd" != "1" ]]; then
    log "          这一版的代码**还不认 --fd** ⇒ 要等**下一版**（认 --fd 的那一版）"
    log "          发完再改 unit；"
  elif [[ "$current_has_fd" == "1" ]]; then
    log "          现网这份代码**已经认 --fd** ⇒ 现在改 unit 就能起；"
  else
    log "          **等这一版发完**（这一版的代码认 --fd 了）再改 unit ——"
    log "          现在改就是「用 --fd 去起不认 --fd 的旧代码」→ argparse 拒绝 → 服务起不来；"
  fi
  log "       1) cp deploy/systemd/cwq-api.socket ${SYSTEMD_UNIT_DIR}/ && systemctl daemon-reload"
  log "       2) 改已安装的 cwq-api.service：加 Requires/After=cwq-api.socket、"
  log "          ExecStart 换成 --fd 3（删掉 --host/--port）；"
  log "          ExecStartPre=preflight.py **保留**（它是「起进程前」的最后一道防线）；"
  log "          **改完必须 systemctl daemon-reload** —— 否则 systemd 用的是缓存里的旧"
  log "          ExecStart（--host/--port）→ uvicorn 自己 bind :8000 → 与 socket 单元抢 →"
  log "          EADDRINUSE → **服务起不来**（比 502 窗口更糟）"
  log "       3) systemctl stop cwq-api && systemctl start ${SOCKET_UNIT} && systemctl start cwq-api"
  log "          && systemctl enable ${SOCKET_UNIT}"
  log "          （第 3 步中间 :8000 会短暂没人监听 —— 一次性迁移的窗口，放在低峰做）"
  log "       **第 3 步的 enable 与第 2 步的改 unit 必须同一批做完**："
  log "          只 enable 不改 unit ⇒ 下次开机 sockets.target 先占住 :8000，"
  log "          老 ExecStart 再去 bind → EADDRINUSE → 服务反复起不来。前 ~50 秒"
  log "          端口还在监听（现象是挂到 504），之后**服务的启动限额**被撞满"
  log "          （StartLimitBurst=5 / 300 秒，RestartSec=10）⇒ systemd 把这个"
  log "          socket 单元一并判 failed（Result=service-start-limit-hit）、"
  log "          **监听套接字被关掉** ⇒ 现象变成「**立刻 502**」而且**不自愈**。"
  log "          救法（**只 restart socket 不够** —— service 的 failed 状态还在、"
  log "          限额没清，端口回来了服务仍起不来）："
  log "            systemctl reset-failed cwq-api ${SOCKET_UNIT}"
  log "            systemctl restart ${SOCKET_UNIT}   # 必要时再 restart cwq-api"
  # **默认中止**：让「知道会有 502」的人显式承认，而不是让它悄悄发生。
  # 发布脚本自己在制造它要消灭的那个 502 —— 这件事不该是默认行为。
  if [[ "${CWQ_DEPLOY_ALLOW_502_WINDOW:-0}" != "1" ]]; then
    warn_db_migrated
    if [[ "$current_has_fd" == "1" ]]; then
      # 现网代码已经认 --fd ⇒ 「先迁移再发版」合法，而且只付一次窗口。
      die "这次发版会落在「套接字归应用自己 bind」的老形态上 ⇒ **发布窗口会有 502**。
   这一版的整个目的就是消掉那个 502，发布脚本不该悄悄制造它。
   **这一版没有上线**：代码没切、产物没切、服务也没重启。
   两个出路：
     1) 先把 socket 迁移做完（上面的 0)~3)），再发这一版 —— 推荐
        （现网这份代码已经认 --fd，改完 unit 直接就能起；迁移窗口付一次，
          这之后就再没有 502 窗口了）
     2) 显式承认这一次：CWQ_DEPLOY_ALLOW_502_WINDOW=1
        （**这一次带 502 窗口发出去，发成功之后再做 socket 迁移**；
          迁移窗口与发布窗口分开算 ⇒ 迁移之后每一次发版都不再有窗口）"
    else
      # 现网代码**不认 --fd** ⇒ 「先迁移再发版」根本不成立：改完 unit
      # 就是用 --fd 去起旧代码 → argparse 拒绝 → 服务起不来。
      die "这次发版会落在「套接字归应用自己 bind」的老形态上 ⇒ **发布窗口会有 502**。
   这一版的整个目的就是消掉那个 502，发布脚本不该悄悄制造它。
   **这一版没有上线**：代码没切、产物没切、服务也没重启。
   **现在只有一条路：显式承认这一次** ——
     CWQ_DEPLOY_ALLOW_502_WINDOW=1
   为什么不能「先迁移再发版」：现网这份代码**还不认 --fd**
   （${APP}/backend/scripts/start_server.py 里没有），现在改 unit 就是用
   --fd 去起旧代码 → argparse 拒绝 → **服务起不来**。迁移必须排在这一版之后。
   **这一次带 502 窗口发出去，发成功之后再做 socket 迁移**（0)~3)）：
   这一版让代码认了 --fd，迁移之后每一次发版都不再有窗口。"
    fi
  fi
  log "  ⚠️  已显式承认这一次（CWQ_DEPLOY_ALLOW_502_WINDOW=1）：这次发版**会有 502 窗口**。"
  log "     **这一次带 502 窗口发出去，发成功之后再做 socket 迁移**（清单在上面 0)~3)）——"
  log "     迁移窗口与发布窗口分开算：迁移之后，每一次发版都不再有窗口。"
fi

chown_if_possible() {
  # 非致命：属主是卫生问题，不是正确性闸门。
  #
  # 它**必须**非致命，原因有二。其一，CI 的沙箱演练是以非 root 的 runner 身份
  # 跑的，那里 chown 本来就会失败；让它致命，等于把「只有 root 才能做的事」
  # 变成「整条发布脚本在 CI 上必红」。其二，这一步排在迁移**之后**，而
  # deploy.sh 自己的原则是「迁移后任何一步失败都不切产物」—— 属主不对就中止，
  # 留下的正是「库已迁移、代码没换」这个最糟的状态。代码 755 可读，服务照常跑，
  # 所以正确做法是把话说清楚，而不是在这里把发布掐死。
  if chown -R "$SERVICE_USER:$SERVICE_USER" "$1" 2>/dev/null; then
    log "  属主已归位到 ${SERVICE_USER}"
  else
    log "⚠️  属主未归位到 ${SERVICE_USER}（当前身份无权 chown）"
    log "   服务不受影响（代码 755 可读），但这不是正确的终态。补一句即可："
    log "     chown -R ${SERVICE_USER}:${SERVICE_USER} $1"
  fi
}

# --------------------------------------------------------------------------
# 把产物里的 deploy/ 铺到 $APP/deploy
# --------------------------------------------------------------------------
# 做法不是「换目录」而是「覆盖式铺开」：
#   1) 先删掉旧目录里**新版没有**的文件 —— 不删的话，上一版有、这一版
#      删掉的规则会留在 $APP/deploy 里，继续被装到 /etc/logrotate.d/，
#      变成「在转一个已经不需要的日志」。
#   2) 再逐个文件铺新版：**先 rm 再 cp**，不是原地覆盖。发布脚本有可能
#      正跑在 $APP/deploy/deploy.sh 里 —— 原地截断会让 bash 读到一半的
#      脚本，行为变得不确定（unlink 之后老 inode 还在，bash 照常读完）。
install_release_tooling() {
  local tarball="$STAGE/cwq-deploy-${SHA}.tar.gz"
  local stage="$APP/.deploy.incoming.$$"

  [[ -f "$tarball" ]] || return 1
  rm -rf "$stage"; mkdir -p "$stage" || return 1
  tar --no-same-owner -xzf "$tarball" -C "$stage" || { rm -rf "$stage"; return 1; }
  [[ -d "$stage/deploy" ]] || { rm -rf "$stage"; return 1; }
  mkdir -p "$APP/deploy" || { rm -rf "$stage"; return 1; }

  local rel
  while IFS= read -r rel; do
    [[ -n "$rel" ]] || continue
    [[ -e "$stage/deploy/$rel" ]] || rm -f "$APP/deploy/$rel"
  done < <(cd "$APP/deploy" && find . -type f 2>/dev/null | sed 's|^\./||')

  while IFS= read -r rel; do
    [[ -n "$rel" ]] || continue
    mkdir -p "$APP/deploy/$(dirname "$rel")"
    rm -f "$APP/deploy/$rel"
    cp -p "$stage/deploy/$rel" "$APP/deploy/$rel" || { rm -rf "$stage"; return 1; }
  done < <(cd "$stage/deploy" && find . -type f 2>/dev/null | sed 's|^\./||')

  chmod 755 "$APP/deploy"/*.sh 2>/dev/null || true
  rm -rf "$stage"
  return 0
}

log "5/7 切换代码与前端产物"
# 走到这一步，说明依赖已按新锁装好、schema 已按新迁移链升到位。
# **这两件事的依据都在暂存目录里，不在现网** —— 所以现在才是第一次
# 动现网代码的时刻，前面任何一步失败都不会走到这里。
#
# 这里仍然把后端 tar 直接解到目标目录，而不是拿暂存目录换名顶上：
# 产物里只有 app/scripts/migrations/alembic.ini/requirements.lock/pytest.ini，
# **不含** .env、.venv、logs/ 和 data/（build-artifacts 显式 --exclude，
# .env 与 .venv 本来就不在仓库里）。整目录换名会把这些运行时状态一起换掉 ——
# 密钥、虚拟环境、备份工作区与发票原件，正是最不该被一次发布顺手抹掉的东西。
# 解包覆盖则天然只写产物里有的那几个路径。

# ---------------------------------------------------------------------------
# 先把**发布工具本身**也同步到应用根下（$APP/deploy）
# ---------------------------------------------------------------------------
# $APP/deploy 不是装饰：脚本查找 logrotate / systemd 规则时看的就是它。
#
# 生产机上那份是 2026-10-24 的旧副本：它的 logrotate/ 里只有 cwq-api，
# **没有 cwq-backup**。而查找逻辑原先是「先 $APP/deploy、没有才看脚本自己
# 旁边那份」—— 于是新加的备份日志轮转规则会被旧目录**遮蔽**，发布照样打印
# 「日志轮转规则已装」，其实只装了旧的那一份。这不是假设，是这台机器上
# 真实存在的状态。
#
# 每次发布都把产物里的 deploy/ 铺过去，$APP/deploy 就永远是当前这一版。
# 查找顺序也已改成「先看脚本自己旁边那份」（那才是本次发布真正在跑的
# 那一版），所以**正确性不依赖这一步** —— 它失败也不影响发布行为。
#
# **失败只告警不中止**：迁移在第 4 步就跑过了，此时中止留下的正是
# 「库已迁移、代码没换」这个最糟的状态。脚本自己的原则是这种情况只告警。
tooling_rc=0
install_release_tooling || tooling_rc=$?
if [[ "$tooling_rc" -eq 0 ]]; then
  log "  发布工具已同步到 ${APP}/deploy（与产物同版）"
else
  log "⚠️  发布工具没能同步到 ${APP}/deploy —— 那份可能还是旧的"
  log "     不影响这次发布（规则取的是脚本自己旁边那份），但下次手工跑"
  log "     ${APP}/deploy/deploy.sh 就会是旧行为。手动补一次："
  log "       tar -xzf cwq-deploy-${SHA}.tar.gz -C <目录> && cp -a <目录>/deploy/. ${APP}/deploy/"
fi

# ---------------------------------------------------------------------------
# 切换后端代码：**先解到暂存目录，再覆盖到现网**
# ---------------------------------------------------------------------------
#
# **原来这里是就地覆盖。**
#
#     tar --no-same-owner -xzf "$STAGE/cwq-backend-${SHA}.tar.gz" -C "$APP/backend"
#
# 那是一次**就地覆盖**：tar 逐条写进现网目录，中途失败（磁盘满 /
# 归档成员与现网同名文件类型冲突 / 权限异常）就停在半路 ——
# 现网目录变成「新旧混合、部分文件被截断」。
#
# 更要命的是**回退闸开得太晚**：ROLLBACK_SCOPE=code 原来在 tar **之后**才置位，
# 于是 tar 一失败，on_exit 看到的是 ROLLBACK_SCOPE=none → **一行回退都不做**。
#
# 那个「半新半旧」的目录有两个后果：
#   * 进程还在跑内存里的旧代码（**不致命**）；
#   * 但**下一次 systemctl restart**（或机器重启）加载的就是这份混合代码；
#   * 更糟的是**下一次发布**的第 2 步 `cp -a "$APP/backend" "$RELEASES/$STAMP/backend"`
#     会把这份**混合状态**当成「上一版」存进快照 —— 之后任何回退都恢复成它。
#
# **现在改成两步**：
#   1. 先把归档解到**暂存目录** ${CODE_STAGE}。tar 在这里失败 ⇒
#      **现网一个字节都没动**（这是最要紧的：不会留下混合目录）；
#   2. **回退闸先打开**，再把暂存目录里的内容覆盖到现网。
#      这一步失败 ⇒ trap 拿快照把代码换回上一版（rollback_code 是幂等的）。
#
# 为什么第 2 步要「覆盖铺开」而不是「整个目录换名」：
# 产物里只有 app/scripts/migrations/alembic.ini/requirements.lock/pytest.ini，
# **不含** .env、.venv、logs/ 和 data/（build-artifacts 显式 --exclude，
# .env 与 .venv 本来就不在仓库里）。整目录换名会把这些运行时状态一起换掉 ——
# 密钥、虚拟环境、备份工作区与发票原件，正是最不该被一次发布顺手抹掉的东西。
#
# 为什么这里要**再解一次包**（第 3 步已经解到 $INCOMING 了）：
#   * $INCOMING 里有一根指向现网 .env 的软链（给 alembic 读），不能直接铺过去；
#   * $INCOMING 已经被 alembic 跑过（会留下 __pycache__）；
#   * **最要紧的是故障注入点**：tar 只在暂存目录里解，才谈得上
#     「解包失败时现网毫发无损」。这个性质是本条修复的核心。
# 多解一次的成本是几 MB 的归档 —— 换来的是「切换点自带一次校验」。
CODE_STAGE="$APP/.backend.incoming.$$"
rm -rf "$CODE_STAGE"
mkdir -p "$CODE_STAGE"
chmod 700 "$CODE_STAGE"
log "  新代码解到暂存目录 ${CODE_STAGE}"
if ! tar --no-same-owner -xzf "$STAGE/cwq-backend-${SHA}.tar.gz" -C "$CODE_STAGE"; then
  rm -rf "$CODE_STAGE"
  die "后端产物解包失败（磁盘满 / 归档成员与现网同名文件类型冲突 / 权限异常）。
   **现网代码一个字节都没动** —— 解包是在暂存目录里做的，不是就地覆盖。
   现网跑的还是上一版；修好后重新发布即可。"
fi

# **回退闸在这里打开，而且必须在这里打开。**
#
# 从这一行起，任何一步失败都要能把代码换回上一版 —— 而「换回」这件事
# 只有闸门开着才会发生。放在 tar 之后（原来的位置）就是「tar 失败 ⇒
# 一行回退都不做」，那正是这条缺陷本身。
ROLLBACK_SCOPE=code

log "  覆盖到现网代码目录（$APP/backend）"
overlay_backend_code() {
  local stage="$1" dst="$2" item base target
  # 产物里的 .env：不存在，但万一有也不能覆盖现网的密钥。
  for item in "$stage"/* "$stage"/.[!.]*; do
    [ -e "$item" ] || continue
    base="$(basename "$item")"
    [ "$base" = ".env" ] && continue
    target="$dst/$base"
    if [ -e "$target" ] && [ ! -d "$target" ]; then
      # 同名但类型不同（文件 vs 目录）：先让位，否则 cp 报「不能覆盖非目录」。
      rm -f "$target"
    fi
    if [ -d "$item" ]; then
      # 目录：铺开（合并），不删现网目录里这一版没有的子项 ——
      # 与 tar 就地解包的行为一致，且没有「目录整个不存在」的窗口。
      mkdir -p "$target"
      cp -a "$item/." "$target/" || return 1
    else
      cp -a "$item" "$target" || return 1
    fi
  done
  return 0
}
if ! overlay_backend_code "$CODE_STAGE" "$APP/backend"; then
  die "把新代码覆盖到现网目录失败 —— **trap 会把代码换回上一版**（快照：${RELEASES}/${STAMP}/backend）。
   库若已迁移则**不回退**（见 trap 的说明）。"
fi
# **现网代码已经是新版了。**
# 依赖回退的判据靠它（见 code_is_old_version）：从这一刻起，
# 「代码是旧版」只可能来自「这一阶段会把代码回退」——
# 否则就是发布已生效、代码保持新版，依赖也必须保持新版。
CODE_SWITCHED=1
# **归档里记的是 CI 的构建身份，不是部署机的服务账号。** build-artifacts 在
# GitHub Actions 里打包，tar 逐条记下当时的 ``runner/runner``；而这一步是以
# root 跑的，GNU tar 默认**还原归档里的数字 uid/gid**。那个号落到部署机上
# 未必对应服务账号 —— 110.42.44.53 上 uid 1001 恰好是 ``mysql``，于是
# /opt/cwq/backend/app 一夜之间变成 mysql:mysql。
#
# 后果不是服务起不来：755 之下服务照样读得到、跑得起来、/api/health 也过。
# 是**代码不再属于服务账号** —— Python 写不了 __pycache__，日后任何收紧权限
# 的动作都会在最不该炸的时候炸。与 unit 里的 %F、LimitNOFILESoft 同一类：
# 看着成功，实则不对。所以这里 --no-same-owner 解压（不让归档改属主），
# 再显式 chown 给 SERVICE_USER。
chown_if_possible "$APP/backend"
log "  代码已切到 ${SHA}"

# ---------------------------------------------------------------------------
# 前端产物：**版本化目录 + 一次 rename 换软链**
# ---------------------------------------------------------------------------
# **原来这里是两次 mv，中间 dist 整个不存在。**
#
#     mv "$APP/frontend/dist" "$FRONT_OLD"     # 旧的让开
#     mv "$FRONT_IN/dist" "$APP/frontend/dist" # 新的顶上
#
# 两次 rename(2) 之间，``$APP/frontend/dist`` **不存在**（新的还在暂存目录，
# 旧的已改名）。nginx 的 ``root /opt/cwq/frontend/dist;``（cwq.conf:295、
# acct.xins.live.conf:272）在这段时间里对**所有静态资源**返回 404 ——
# 不是「旧版」，是「没有」。脚本被 SIGINT/SIGTERM 打断（SSH 断连、
# systemd TimeoutStartSec）恰好落在两行之间就是整站白屏，而且**没有任何
# 自动恢复路径**：旧的那份躺在 $FRONT_OLD 里没人管，脚本也不会把它移回去。
#
# **现在改成一次 rename。** 布局：
#
#     $APP/frontend/releases/dist-<sha>-<时间戳>/   真正的前端内容（一份一版）
#     $APP/frontend/dist -> releases/dist-<sha>-<时间戳>   nginx 的 root 指这里
#
# 切换 = 把 ``dist`` 这个软链指向新的 release 目录，**一次 rename(2)**：
# rename 原子替换软链本身（不跟随软链、不把它当目录），中间没有
# 「目标不存在」的窗口。nginx 的 root 路径**不变**，所以这次改造
# **不需要 reload nginx**，也不需要运维改任何配置。
#
# 顺带解决两件事：
#   * 回滚变成一次 rename（指回上一版 release），而不是「把删掉的东西
#     捡回来」；
#   * 上一版的静态资源**还在盘上**（旧 release 目录保留到清理为止），
#     所以回退后旧前端引用的 /assets/* 仍然打得开 —— 旧布局下那些文件
#     在切换那一刻就没了，回滚回去也是一堆 404。
FRONT_ROOT="$APP/frontend"
FRONT_RELEASES="$FRONT_ROOT/releases"
FRONT_DIST="$FRONT_ROOT/dist"
FRONT_IN="$FRONT_ROOT/.dist.incoming"

rm -rf "$FRONT_IN"
mkdir -p "$FRONT_IN" "$FRONT_RELEASES"
tar --no-same-owner -xzf "$STAGE/cwq-frontend-${SHA}.tar.gz" -C "$FRONT_IN"
if [[ ! -d "$FRONT_IN/dist" ]]; then
  die "前端产物里没有 dist/ —— 解压出来的东西不对。**前端产物没切、代码没重启。**"
fi
# ---------------------------------------------------------------------------
# 装配运行时配置（动静分离）
# ---------------------------------------------------------------------------
# 这一步把「API 在哪」「静态资源在哪」写进 dist/runtime-config.js，并把
# dist/index.html 里的资源地址改成静态基址。
#
# **为什么放在这里（切产物之前）**：改写的是即将上线的那份产物，改坏了要能
# 一眼看出来 —— 切上去之后再发现 index.html 指向了错的域名，回退要走一遍
# trap，而那时库已经迁过了。
#
# **为什么用暂存目录里的脚本**（$INCOMING/scripts/…）而不是现网那份：
# 发布脚本的铁律之一是「依据必须是**这一版**的代码」。用现网那份意味着
# 「这一版换了装配逻辑，但装上去的还是老逻辑」，而且现象极难解释。
#
# 脚本不存在 = 产物不对（这一版没有这个脚本）→ 直接停。
EMIT_SCRIPT="$INCOMING/scripts/emit_frontend_runtime.py"
if [[ ! -f "$EMIT_SCRIPT" ]]; then
  die "产物里缺 scripts/emit_frontend_runtime.py —— 这一版没有运行时配置装配脚本。
   **前端产物没切、代码没重启**（trap 会把已换的代码退回去）。"
fi
EMIT_ARGS=(--dist "$FRONT_IN/dist" --api-base "$CWQ_API_BASE"
           --asset-base "$CWQ_ASSET_BASE" --version "$SHA")
if [[ -n "$CWQ_ORIGIN" ]]; then
  EMIT_ARGS+=(--origin "$CWQ_ORIGIN")
fi
log "  装配运行时配置（API 基址=${CWQ_API_BASE} 静态基址=${CWQ_ASSET_BASE}）"
if ! "$VENV/bin/python" "$EMIT_SCRIPT" "${EMIT_ARGS[@]}"; then
  die "运行时配置装配失败（上面是具体原因）。
   **前端产物没切** —— 现网仍在跑上一版的前端。
   若已切了后端代码，trap 会把它退回去；库若已迁移则**不回退**（见 trap 的说明）。"
fi
# ---------------------------------------------------------------------------
# 静态资源上传到 OSS（可选，默认不做）
# ---------------------------------------------------------------------------
# **默认不做**：多数形态用「CDN 回源」就行 —— 源站每个文件每个 CDN 节点
# 只回源一次，带宽已经省下来了。开这个开关意味着「源站一个静态字节都不出」，
# 代价是静态资源从此由 OSS 托管，发布必须同时传 OSS（否则 CDN 回源取到的是
# 上一版资源 —— 表现为「界面看着没变」，因为 HTML 指向的旧哈希文件还在）。
if [[ "$CWQ_CDN_UPLOAD" == "1" ]]; then
  # **跑现网那份脚本**（$APP/backend/scripts/），不是产物里那份 ——
  # 脚本要 import app.*（读库里的 OSS 配置、走 oss_client 的 https 收口），
  # 只有放在 backend 目录下、且 cwd 在 backend 根（.env 是相对 cwd 读的）
  # 才跑得起来。
  UPLOAD_SCRIPT="$APP/backend/scripts/publish_assets.py"
  if [[ ! -f "$UPLOAD_SCRIPT" ]]; then
    die "CWQ_CDN_UPLOAD=1 但 $UPLOAD_SCRIPT 不存在。
   **前端产物没切、代码没重启**。"
  fi
  log "  上传静态资源到 OSS（CDN 源站）"
  if ! ( cd "$APP/backend" && "$VENV/bin/python" "$UPLOAD_SCRIPT" --dist "$FRONT_IN/dist" ); then
    die "静态资源上传到 OSS 失败。
   **前端产物没切** —— 现网仍在跑上一版的前端，CDN 里的资源也还是上一版。
   修好后重新发布即可（上传是幂等的：文件名带哈希，重传同一个文件覆盖即可）。"
  fi

  # -----------------------------------------------------------------------
  # 边缘缓存校正：带 Origin 把每个资源在边缘上重填一遍
  # -----------------------------------------------------------------------
  # **为什么必须做这一步**：OSS 的 CORS 只在请求带 Origin 时才回 ACAO，而
  # 边缘的缓存**只按 URL 分键** —— 谁先填的那份就长期是那份（按年算的
  # max-age）。不带 Origin 的抓取（监控、爬虫、我们自己拿 curl 核对缓存
  # 状态）会把一份「没有 ACAO」的响应填进边缘缓存，之后浏览器带 Origin
  # 来取，命中它，跨源的 ES module 直接被 CORS 拒掉 —— **白屏**。
  # 2026-11-22 就因此坏过两次（见 docs/release-log.md）。
  #
  # 只在「静态基址是绝对地址」时做（= 静态真的在 CDN 上）。同源部署不需要。
  # 缺脚本就跳过并提醒 —— 别为了这一步把发布卡死。
  if [[ "$CWQ_ASSET_BASE" == http://* || "$CWQ_ASSET_BASE" == https://* ]]; then
    PREWARM_SCRIPT="$SCRIPT_DIR/scripts/cdn_prewarm.sh"
    if [[ -f "$PREWARM_SCRIPT" ]]; then
      log "  校正边缘缓存（带 Origin 重填一遍）"
      if ! bash "$PREWARM_SCRIPT" "$CWQ_ASSET_BASE" "$FRONT_IN/dist" "${CWQ_ORIGIN:-}"; then
        die "边缘校正没过（有 **.js** 资源缺 ACAO、取不到，或内容类型不对）。
   这批资源上线后浏览器会拒绝执行（白屏）—— **前端产物没切**，现网仍在跑上一版。
   查法（按这个顺序）：
     1. ESA 上给 /assets/* 的那条「无条件加 ACAO」响应头规则**还在不在**、
        **路径条件对不对**（2026-11-23 已配；规则被删或条件写错的话，
        不带 Origin 的请求就拿不到 ACAO）；
     2. 这批资源**是不是根本没上传**（看边缘回的是不是 404/403）；
     3. 边缘上这份**是不是 JS**（回的是 text/html 的话，是镜像回源把 SPA 的
        index.html 写进了桶，把那个键从桶里删掉重传）。
   修好再重新发布。"
      fi
    else
      log "  ⚠ 找不到 $PREWARM_SCRIPT —— 跳过边缘缓存校正"
      log "     （边缘里若缓存了不带 ACAO 的响应，上线后会白屏；请手动带 Origin 刷一遍）"
    fi
  fi
fi
# 理由同后端那一步：--no-same-owner 挡住 CI runner 的 uid，chown 把属主
# 显式交给服务账号。nginx 以 root 读它，两种属主都读得到，但只有后者是对的。
chown_if_possible "$FRONT_IN/dist"
# **目录名带 sha 也带时间戳**，不是只有 sha。
#
# 理由：同一份产物可能被**再发一次**（上次发布失败了，运维重跑）。
# 如果目录名只有 sha，第二次发布开头的 `rm -rf` 会把**当前正在服务的那份**
# 删掉 —— 而那时切换还没发生，dist 软链就指着一个不存在的目录 →
# 整站 404，而且这次发布要是又失败在前半段，站点就一直白着。
# 带时间戳之后，每次发布都落到一个**新目录**，旧的那份永远不动。
NEW_RELEASE="$FRONT_RELEASES/dist-${SHA}-${STAMP}"
rm -rf "$NEW_RELEASE"
# 同分区内改名：先让新内容在 releases/ 下**完整就位**，最后一步才换软链。
# 这一步是 rename(2)，不是复制 —— 所以不存在「拷到一半被切上去」的状态。
mv "$FRONT_IN/dist" "$NEW_RELEASE"

# 记下切换前的指向（回退要用）
if [[ -L "$FRONT_DIST" ]]; then
  FRONT_PREV_LINK="$(readlink "$FRONT_DIST")"
elif [[ -d "$FRONT_DIST" ]]; then
  # **旧布局首次转换**：dist 是真实目录。目录没法被软链原地替换
  # （rename 覆盖一个目录会失败），所以这里必须「旧的让开、新的顶上」——
  # 全流程里**唯一**还存在窗口的地方，只有两次 rename 之间那一下，
  # 而且由 trap 兜底：被打断就把旧目录搬回原位。
  LEGACY_RELEASE="$FRONT_RELEASES/dist-legacy-${STAMP}"
  mv "$FRONT_DIST" "$LEGACY_RELEASE"
  FRONT_PREV_DIR="$LEGACY_RELEASE"
  FRONT_PREV_LINK="releases/$(basename "$LEGACY_RELEASE")"
  log "  旧布局已转换为版本化目录（dist -> ${FRONT_PREV_LINK}）"
fi

# **原子换软链**：一次 rename，中间没有「目标不存在」的窗口。
atomic_symlink_swap "releases/$(basename "$NEW_RELEASE")" "$FRONT_DIST"
rm -rf "$FRONT_IN"
log "  前端产物已切到 ${SHA}（dist -> releases/$(basename "$NEW_RELEASE")）"

log "6/7 重启服务"
# 从这里开始服务就「被碰过」了：万一重启失败或之后出事，报告要按
# 「服务是停的形态」说（现网是 504，不是「一直在跑、什么都没变」）。
SERVICE_TOUCHED=1
# **先清掉上一轮的 failed 状态**：服务的启动限额是 5 次 / 300 秒
# （StartLimitBurst=5 / StartLimitIntervalSec=300）。上一轮发布如果崩了 5 次，
# 五分钟内的**每一次** `systemctl restart` 都会被直接拒绝
# （"start request repeated too quickly"）—— 于是「修好之后重发一次」这个最
# 常见的处置动作，会在**切完产物之后**卡死在重启这一步。清 failed 不会掩盖
# 崩溃：新版本要是还崩，会再撞一次限额。socket 单元在老形态的机器上不存在，
# 所以掉错误信息、不判失败。
systemctl reset-failed cwq-api cwq-api.socket 2>/dev/null || true
systemctl restart cwq-api

# 探活**轮询**而不是「睡 3 秒打一发」。
# 原来这里是 ``sleep 3`` + 单次 ``curl -fsS``，失败就非零退出。问题是走到这
# 一行时「该发生的都已经发生了」：迁移已执行、产物已切换、服务已重启。
# 运维看到「发布失败」，而新版本其实已经在跑 —— 于是这个失败信号指向了一个
# 回滚不回去的状态。按失败处理（回滚）等于把正在服务的版本撤掉，不处理又
# 会以为线上还是旧版。所以这里轮询，把「是不是真失败」和「只是没起来」分开。
#
# **轮询按「截止时间」而不是「固定次数」。**
# socket 激活下有个新形态：连接**建得起来**（套接字在 listen），但还没有
# 人 accept —— curl 会挂在「等应答」上直到自己超时，而不是像以前那样
# connect 立刻被拒。于是固定 60 次 × (2 秒超时 + 0.5 秒间隔) 最坏要 150 秒，
# 与日志里写的「最多 30 秒」对不上。按截止时间算，墙钟时间就是承诺的那个数。
log "  等待 /api/health 应答（最多 60 秒）"
health_ok=0
health_substate_failed=0
health_deadline=$(( $(date +%s) + 60 ))
while :; do
  if curl -fsS -m 5 -o /dev/null http://127.0.0.1:8000/api/health 2>/dev/null; then
    health_ok=1
    break
  fi
  # **单元已经 failed 就不用再等了**：那是 systemd 放弃了（Restart=on-failure
  # 重试到 StartLimit），再等到截止时间只是把同一个结论拖晚 60 秒 ——
  # 而这段时间里线上一直是「端口在、没人应答」的形态。
  if [ "$(systemctl show cwq-api -p SubState --value 2>/dev/null)" = "failed" ]; then
    health_substate_failed=1
    break
  fi
  if [ "$(date +%s)" -ge "$health_deadline" ]; then
    break
  fi
  sleep 0.5
done

if [ "$health_ok" -ne 1 ]; then
  # **这一步不回退。** 新版本已经起来了（迁移已执行、产物已切换、服务已
  # 重启），把它撤掉不是「回滚」，是「把正在跑的版本换掉」—— 而新版本
  # 可能只是慢、可能只是探活口径不对。所以明确关掉自动回退，让 trap
  # 不动现网，改为把现场与处置方式说清楚。
  ROLLBACK_SCOPE=none
  if [ "$health_substate_failed" -eq 1 ]; then
    log "❌ /api/health 没有给出 2xx/3xx，**而服务单元已经 failed**（systemd 放弃重启了）"
    log "   ⇒ 这不是「慢」或「探活口径不对」，是**新版本根本没起来**。"
  else
    log "❌ 发布后 60 秒内 /api/health 没有给出 2xx/3xx"
  fi
  log "   ⚠️  此时**新版本已经上线**：迁移已执行、产物已切换、服务已重启。"
  log "      这次发布不是「没发生」，不要直接当作「什么都没上线」。"
  log "   先分清是「新版本起不来」还是「探活口径不对」："
  log "     systemctl status cwq-api --no-pager | head -20"
  log "     journalctl -u cwq-api -n 200 --no-pager"
  log "     tail -50 /opt/cwq/backend/logs/api.err.log"
  if socket_form_installed; then
    log "   **socket 激活下 nginx 那边看到的不是「立刻 502」**，按服务坏成什么样分："
    log "     * **进程在跑但不应答**（挂死）⇒ 请求挂到 proxy_read_timeout（180 秒）"
    log "       才回 **504**；"
    log "     * **进程起不来**（崩、依赖装不上、预检失败）⇒ 前 ~50 秒「连得上、"
    log "       没应答」，之后**服务的启动限额**被撞满（StartLimitBurst=5 / 300 秒，"
    log "       RestartSec=10）⇒ systemd 把这个 socket 单元一并判 failed"
    log "       （Result=service-start-limit-hit）、**监听套接字被关掉** ⇒ 变成"
    log "       **立刻 502** 而且**不自愈**。救法（**只 restart socket 不够**）："
    log "         systemctl reset-failed cwq-api cwq-api.socket"
    log "         systemctl restart cwq-api.socket   # 必要时再 restart cwq-api"
    log "   **要立刻让 :8000 停下来**（止血）："
    log "     systemctl stop cwq-api.socket"
    log "     ← 停 **service** 不会释放端口：Requires 只从 socket 传播到 service，"
    log "       反过来不成立；而且 socket 激活是按需启动的，下一个入站连接会由"
    log "       systemd 把服务重新拉起来。socket 还在 listen 而没人应答时，请求会"
    log "       一直挂到 proxy_read_timeout 才回 504。停掉 socket 才会连着停掉服务。"
  else
    log "   **老形态（套接字归应用自己 bind）下这个形态在 nginx 那边是 502**："
    log "     进程没起来 ⇒ :8000 上没人监听 ⇒ connect() 被拒。"
    log "     确认一下：ss -lntp | grep ':8000'   # 应当没有任何输出"
    log "     要止血只需保证它别半启动：systemctl stop cwq-api"
  fi
  log "   需要回滚时（人工确认后再做）：备份在 ${RELEASES}/${STAMP}"
  log "     产物也在 ${RELEASES}/${STAMP}/artifact（回滚不必重新下载）"
  exit 1
fi

log "  /api/health 应答"

# 到这里新版本已经确认可用：**自动回退就此关闭**。此后脚本里的任何失败
# 都不该把已经在跑的版本换掉 —— 那是「发布后体检」那一段的语义。
ROLLBACK_SCOPE=none

# ---------------------------------------------------------------------------
# 前端可达性：**刚发出去的前端必须真的在对外服务**
# ---------------------------------------------------------------------------
#
# **为什么这道闸不能省。**
#
# 后端体检打的是 ``/api/health`` —— 而 nginx 读的是**磁盘上的 dist**，
# **不经过后端进程**。于是「后端健康」与「前端在不在服务」是两件
# 互不相干的事，而后者的失败**一声不吭**。
#
# 最典型的翻车形态：APP_DIR 换了根目录 → systemd unit 与
# $APP/frontend/dist 都切到新目录，而 **nginx 的 root 还写死在
# /opt/cwq/frontend/dist**（deploy/nginx/acct.xins.live.conf:272、
# deploy/nginx/cwq.conf:295）—— 线上跑的是**上一版前端**
# （表现是「界面看着没变」），若 /opt/cwq 已经不在了则整站静态资源 404。
# 而发布**照样打印「✅ 发布完成」**。
#
# **判据不是「首页能打开」** —— 旧前端的首页**也**能打开，而且一模一样。
# 判据是「**刚发出去的那一版**在服务」：runtime-config.js 里写着这一版的
# version（由 emit_frontend_runtime.py 用 --version 写进去），
# 拿它当判据，**旧版本立刻现形**。
#
# **为什么用 --resolve 而不是直接 curl 127.0.0.1。**
# 源站的 80 端口是 301 跳 HTTPS、443 才带 server_name ——
# 直接 curl 127.0.0.1 会落到 nginx 的**默认站点**（这台机上还有 11 个别的
# 子域），拿到的是别的页面。--resolve 让 curl 连本机、但 Host/SNI 仍是
# 这个站点的域名，于是 nginx 走对的 server 块。
#
# **为什么失败不回退**：新版本已经上线、库已经迁过。nginx 的 root 写错
# 这件事，**回退代码解决不了**（上一版的代码同样不会被那个 root 服务）——
# 所以这里只报清楚，不动现网。
# ---------------------------------------------------------------------------
: "${CWQ_FRONTEND_HEALTH_HOST:=acct.xins.live}"
: "${CWQ_FRONTEND_HEALTH_SCHEME:=https}"
: "${CWQ_FRONTEND_HEALTH_PORT:=443}"
: "${CWQ_DEPLOY_SKIP_FRONTEND_CHECK:=0}"

frontend_health_check() {
  local host="$1" scheme="$2" port="$3"
  local base="${scheme}://${host}"
  local idx="" cfg=""
  local resolve_arg=()
  # 走回环 + Host/SNI 仍指向本机（--resolve 只影响连去哪里，不影响身份）。
  resolve_arg=(--resolve "${host}:${port}:127.0.0.1")

  if ! idx="$(curl -fsS -m 5 "${resolve_arg[@]}" "${base}/" 2>/dev/null)"; then
    log "❌ 前端首页取不到：${base}/"
    log "   nginx 没有在这个地址上提供服务（或者连不上）。"
    log "   **刚发出去的前端没有在对外服务** —— 这一版不能算发布成功。"
    return 1
  fi
  # **用 bash 的模式匹配而不是 `printf | grep -q`** ——
  # grep -q 一匹配就退出 → 上游吃 SIGPIPE → pipefail 下整条管道非零 →
  # 「匹配到了」被判成「没匹配」。这个坑这份脚本里已经踩过
  # （测试文件第 19 组就是在钉它）。
  if [[ "$idx" != *runtime-config* ]]; then
    log "❌ ${base}/ 取到的不是前端首页（没有 runtime-config 引用）"
    log "   这个地址上响应的不是本站的前端 —— 判据不成立，不能算通过。"
    return 1
  fi
  # 版本对账：runtime-config.js 里的 version 是这一版的 sha。
  if ! cfg="$(curl -fsS -m 5 "${resolve_arg[@]}" "${base}/runtime-config.js" 2>/dev/null)"; then
    log "❌ ${base}/runtime-config.js 取不到 —— 无法确认线上跑的是哪一版前端"
    return 1
  fi
  if [[ "$cfg" != *"$SHA"* ]]; then
    log "❌ 线上跑的**不是刚发出去的这一版**前端：${base}/runtime-config.js 里没有 ${SHA}"
    log "   最常见的原因：nginx 的 root 还指向别处（模板里写死的是 /opt/cwq/frontend/dist），"
    log "   于是它服务的仍是上一版 —— 表现就是「界面看着没变」。"
    log "   本次发布已经生效（迁移与产物切换都完成了），但**线上前端不是这一版**。"
    return 1
  fi
  return 0
}

if [[ "$CWQ_DEPLOY_SKIP_FRONTEND_CHECK" == "1" ]]; then
  log "  ⚠️  CWQ_DEPLOY_SKIP_FRONTEND_CHECK=1 —— 跳过前端可达性检查（风险自负）"
  log "     这意味着「线上跑的是不是刚发出去的这一版前端」**没人验**。"
else
  if frontend_health_check "$CWQ_FRONTEND_HEALTH_HOST" "$CWQ_FRONTEND_HEALTH_SCHEME" "$CWQ_FRONTEND_HEALTH_PORT"; then
    log "  前端在服务，且线上跑的就是这一版（${SHA}）"
  else
    log "   本次发布**已经生效**（迁移与产物切换都完成了），失败的是「前端在不在服务」这一项。"
    log "   人工确认后可以这样处理："
    log "     1) 修好 nginx 的 root（让它指向 ${APP}/frontend/dist）后 nginx -t && nginx -s reload"
    log "     2) 用别的地址验：CWQ_FRONTEND_HEALTH_HOST=<域名> CWQ_FRONTEND_HEALTH_SCHEME=https deploy.sh"
    log "     3) 确实不需要这道检查：CWQ_DEPLOY_SKIP_FRONTEND_CHECK=1"
    exit 1
  fi
fi

# ---------------------------------------------------------------------------
# 7/7 发布后体检。三项都只提醒、不阻断 ——
# 它们各自都有**故意不硬失败**的理由，硬失败会把「发布失败」指向一个
# 其实不需要回滚的状态（与上面探活那段同一个顾虑）。
# ---------------------------------------------------------------------------
log "7/7 发布后体检"

# (1) 启用定时备份。
#
# 原来的备份只在发布流程里跑（上面第 4/7 步），也就是说
# **一个月不发布，那一个月就没有任何新备份** —— 而发布恰恰不是备份的理由。
# 迁移是最需要退路的时候，可退路的存在与否却取决于「最近有没有人发版」。
# 这里把启用动作放进发布脚本，是刻意的：**发布是运维唯一会来看日志的时刻**，
# 借它把定时器点上，比写一份没人执行的文档有用。
#
# 产物是 CI 打的 tar，deploy/systemd/ 不在其中，所以先看这台机器上有没有：
# 没有就把两条命令原样打出来（不猜路径、不静默跳过）。
#
# ---------------------------------------------------------------------------
# unit 按本机布局渲染（2026-10-19）
#
# **以前这里是原样 `cp`，而模板里的路径是写死的 /opt/cwq。** 这不是洁癖问题，
# 它是一个每次发版都会重演的生产故障：`APP_DIR` / `BACKUP_DIR` 从来就是可配的
# （见文件头部），但原样拷贝会把 /opt/cwq 一起灌到这台机器上，于是
# **任何一次手工修对的路径，都会在下一次发版被打回模板里的旧值**。
# 2026-10-19 在生产上就是这个形态：手工修好的 cwq-backup.* 被 00:05 那次发布
# 原样覆盖回 /opt/cwq，timer 随后每天报
# ``Failed to load environment files: No such file or directory``。
#
# 替换只有两个前缀，且**必须先长后短**（/opt/cwq/backups 在 /opt/cwq 之前）——
# 反过来的话第一步就把更长的那个吃掉了，备份目录会被替换成
# `$APP/backups` 而不是运维给定的 `$BACKUP_DIR`。这正是这两条路径要分开配的原因。
#
# 替换值来自环境变量，而路径里可能有 `&` `|` `\`（sed 的特殊字符），所以先转义。
# 未定义的变量在 ``set -u`` 下会直接让发布失败 —— 那正是它该有的形态：
# 渲染不出正确路径时宁可不装，也不要装一个指向不存在目录的 unit。
# ---------------------------------------------------------------------------
sed_repl_escape(){ printf '%s' "$1" | sed -e 's/[&|\\]/\\&/g'; }

render_unit(){
  local src="$1" dst="$2"
  sed -e "s|/opt/cwq/backups|$(sed_repl_escape "$BACKUP_DIR")|g" \
      -e "s|/opt/cwq|$(sed_repl_escape "$APP")|g" \
      "$src" > "$dst"
}

enable_backup_timer() {
  # 关停标记（2026-10-17 起）。存在即跳过，且**连 unit 都不复制**。
  #
  # 为什么不直接 systemctl stop 就完事：这一步在**每次发布**末尾都会跑
  # ``enable --now``，也就是说任何一次发版都会把 timer 重新拉起来；只 stop
  # 的话它会在下一次发布后自己复活，而且日志上显示「定时备份已启用」——
  # 正是那种「关不掉还以为关掉了」的状态。所以关停必须是**发布脚本认得的
  # 一个显式状态**，而不是一次性的动作。
  #
  # 为什么不复制 unit：只 stop 不 disable 的话服务器重启后 timer 照样起来。
  # 跳过复制 + 已 disable 才是完整的关停。
  if [ -f "$BACKUP_TIMER_OFF_MARKER" ]; then
    return 2
  fi

  local src=""
  for d in "$SCRIPT_DIR/systemd" "$APP/deploy/systemd"; do
    if [ -f "$d/cwq-backup.timer" ]; then src="$d"; break; fi
  done

  if [ -n "$src" ]; then
    mkdir -p "$BACKUP_DIR"
    # 渲染而不是 cp —— 理由见 render_unit 上面的注释。
    # daemon-reload 必须排在 enable 之前，否则 systemd 认的还是旧缓存 ——
    # 首次安装时 unit 名不存在，enable 会报「unit not found」。
    local u
    for u in cwq-backup.service cwq-backup.timer; do
      render_unit "$src/$u" "$SYSTEMD_UNIT_DIR/$u" || return 1
    done
    systemctl daemon-reload || return 1
  fi

  systemctl enable --now cwq-backup.timer
}

# ---------------------------------------------------------------------------
# 离站备份（阿里云 OSS）的定时器
# ---------------------------------------------------------------------------
# **这个 timer 以前从来没人装。** deploy/systemd/cwq-oss-backup.{service,timer}
# 在 3ae13c1（账套数据分级压缩备份到 OSS）就进了仓库，但 enable_backup_timer
# 只渲染并启用 cwq-backup.{service,timer} —— 离站备份那套单元从来没有被复制到
# /etc/systemd/system。后果是**生产上离站备份从来没排过程**：只有发版时和
# 手工触发才会备份到 OSS。
#
# 后果比「少一个 timer」严重。本机 dump（cwq-backup.timer）把库写成同一台机器
# 磁盘上的一个 .sql —— 机器整盘故障时，它和账套数据一起没了。离站备份是唯一
# 能跨机器故障活下来的那个副本，而它没跑。于是「我们有备份」这句话一直只
# 在同一块盘上成立。
#
# 应用调度器有没有在做离站备份。**问应用自己**（scripts/scheduler_state.py），
# 不在这里另写一套判定 —— 另写一套就意味着两处会各说各话。
scheduler_owns_oss_backup() {
  [ -x "$VENV/bin/python" ] || return 1
  [ -f "$APP/backend/scripts/scheduler_state.py" ] || return 1
  ( cd "$APP/backend" && "$VENV/bin/python" scripts/scheduler_state.py >/dev/null 2>&1 )
}

# 什么时候不装：OSS 参数没配全时不装（每天跑一次、每天失败、没人看 journal
# —— 那比没有定时备份更危险，因为它看起来是有的）。此时给运维留一条能直接
# 抄的命令。
enable_oss_backup_timer() {
  # 关停标记：与本机 dump 同一套语义 —— 一个标记关掉**所有**定时备份。
  # 理由同 enable_backup_timer：只 stop 不 disable 的话，下次发版它自己复活。
  if [ -f "$BACKUP_TIMER_OFF_MARKER" ]; then
    return 2
  fi

  local src=""
  for d in "$SCRIPT_DIR/systemd" "$APP/deploy/systemd"; do
    if [ -f "$d/cwq-oss-backup.timer" ]; then src="$d"; break; fi
  done
  # 产物里没有这两个单元：不算失败（返回码 3），但也没装上。
  [ -n "$src" ] || return 3

  mkdir -p "$BACKUP_DIR"
  local u
  for u in cwq-oss-backup.service cwq-oss-backup.timer; do
    render_unit "$src/$u" "$SYSTEMD_UNIT_DIR/$u" || return 1
  done
  systemctl daemon-reload || return 1

  # -------------------------------------------------------------------------
  # 应用调度器已经在做离站备份 ⇒ **停掉这条旧路径**（返回码 6）。
  # -------------------------------------------------------------------------
  #
  # 两条路径干的是**同一件事**。同时启用就是每天备份两次：OSS 上同一份数据
  # 传两遍、``sys_backup_run`` 每天多出 10 行记录（每轮 5 个目标）、备份时间
  # 多占一倍，而页面上看着「备份成功」—— 没人看得出多跑了一轮。
  # ARCHITECTURE §11.13 写着它们不能同时启用。
  #
  # **判据是「最近有没有真的成功跑过」，不是「触发密钥配了没有」。**
  # 密钥配了只说明运维打算用应用调度器，不说明外部调度服务真的在调 tick ——
  # 那种情况下停掉旧 timer 就等于**离站备份彻底没了**（备份是出事后的退路，
  # 这条路不能因为一次发布就断掉）。
  #
  # 判错的方向是**安全的**：判错了最多多备一次（多传一份、多几行记录），
  # 而不会漏备。
  if scheduler_owns_oss_backup; then
    systemctl disable --now cwq-oss-backup.timer
    return 6
  fi

  # OSS 参数配全了吗？**用应用自己的入口问，不另写一套判定。**
  # backup_to_oss.py --dry-run 会先 require_ready()：缺项就退出码 2，
  # 且一个字节都不传上去。这条命令在沙箱里是桩（退出 0），在真机上是真的。
  local state="INCOMPLETE"
  if state=$( cd "$APP/backend" && "$VENV/bin/python" scripts/backup_to_oss.py --dry-run >/dev/null 2>&1 ); then
    state="OK"
  fi
  if [ "$state" != "OK" ]; then
    return 5
  fi

  systemctl enable --now cwq-oss-backup.timer
}

# 调度看门狗的关停标记。存在即跳过（与定时备份同一个道理：只 stop 的话
# 下一次发版会把它自己拉回来）。
#
# **用 `: "${VAR:=默认}"` 而不是 `VAR=默认`**：后者会覆盖运维从环境里传进来的
# 值，而前者是"没传才用默认"。另外 `VAR:=默认` 这种写法在 bash 里**不是
# 赋值语句**（`:=` 只在 `${...}` 展开里才有意义），会被当成命令去执行，
# 报一句莫名其妙的 "No such file or directory"。
: "${WATCHDOG_TIMER_OFF_MARKER:=$APP/.watchdog-timer-off}"

enable_watchdog_timer() {
  # 关停标记：存在即跳过，且**连 unit 都不复制**。理由同 enable_backup_timer。
  if [ -f "$WATCHDOG_TIMER_OFF_MARKER" ]; then
    return 2
  fi

  local src=""
  for d in "$SCRIPT_DIR/systemd" "$APP/deploy/systemd"; do
    if [ -f "$d/cwq-scheduler-watchdog.timer" ]; then src="$d"; break; fi
  done

  if [ -n "$src" ]; then
    local u
    for u in cwq-scheduler-watchdog.service cwq-scheduler-watchdog.timer; do
      render_unit "$src/$u" "$SYSTEMD_UNIT_DIR/$u" || return 1
    done
    systemctl daemon-reload || return 1
  fi

  systemctl enable --now cwq-scheduler-watchdog.timer
}

backup_timer_rc=0
enable_backup_timer >/dev/null 2>&1 || backup_timer_rc=$?

if [[ "$backup_timer_rc" -eq 2 ]]; then
  # 退出码 2 = 按要求保持关闭，不是失败。必须和下面的失败分支分开说，
  # 否则运维看到 ⚠️ 会去「修」一个根本没坏的东西。
  log "  定时备份按要求保持关闭（标记文件：${BACKUP_TIMER_OFF_MARKER}）"
  log "     发版时的库备份（第 4 步）不受影响，仍在执行 —— 那是迁移前的退路"
  log "     要恢复：systemctl enable --now cwq-backup.timer && 删掉那个标记文件"
elif [[ "$backup_timer_rc" -eq 0 ]]; then
  next_run=$(systemctl show cwq-backup.timer -p NextElapseUSecRealtime --value 2>/dev/null || echo "")
  log "  定时备份已启用${next_run:+（下次：${next_run}）}，备份目录 ${BACKUP_DIR}"
else
  log "  ⚠️  定时备份启用失败 —— 当前备份仍然只发生在发版时"
  log "     手动补一次。**不要直接 cp 模板**（会带着 /opt/cwq 回到这台机器），"
  log "     按本机布局渲染后装过去："
  log "       mkdir -p ${BACKUP_DIR}"
  log "       for u in cwq-backup.service cwq-backup.timer; do \\"
  log "         sed -e \"s|/opt/cwq/backups|${BACKUP_DIR}|g\" -e \"s|/opt/cwq|${APP}|g\" \\"
  log "           deploy/systemd/\$u > ${SYSTEMD_UNIT_DIR}/\$u; done"
  log "       systemctl daemon-reload && systemctl enable --now cwq-backup.timer"
  log "     然后验证真的产出文件：systemctl start cwq-backup.service && ls -l ${BACKUP_DIR}/"
fi

# (1.1) 最近一次备份产物：**必须真的存在且非空**
#
# **为什么 timer「enabled」不够。**
#
# 上面那段只验了 timer **开没开**。而「开着的 timer」与「真的产出了备份」
# 是两件事 —— 中间隔着的东西今天就坏着：
#   * cwq-backup.service 原来**没有 TimeoutStartSec**，于是适用 systemd 的
#     DefaultTimeoutStartSec（默认 **90 秒**）。而 `Type=oneshot` 的服务
#     **整个执行时长**都算在 TimeoutStartSec 里 —— 库长到 pg_dump 要跑超过
#     90 秒（1.6 GB / 2 核的机器上很常见）就被 SIGTERM 掐断，
#     db_backup.py 的 dump_to_file 走异常路径把临时文件 unlink 掉 →
#     **目录里一个备份都没有**，unit 状态 failed；
#   * 那个 unit 自己的注释写着「比没有定时备份更危险，因为它看起来是有的」。
#
# 所以这里验的是**产物**，不是 timer 的状态。
#
# **两档处置**：
#   * 产物**在，但是空的** → **阻断**。那是「备份被掐断了」的现场，
#     留着它只会让人以为有退路。
#   * 产物**一个都没有** → 告警。分不清是「刚装上、timer 还没跑过」
#     还是「天天跑、天天失败」—— 而这两种情况的正确处置完全不同。
#     确实要把它升级成阻断：CWQ_DEPLOY_REQUIRE_BACKUP_ARTIFACT=1。
#
# **不回退**：到这一步新版本已经上线、库已经迁过。备份坏了要修的是备份，
# 把代码退回去解决不了任何问题。
: "${CWQ_DEPLOY_REQUIRE_BACKUP_ARTIFACT:=0}"
check_backup_artifact() {
  local dir="$1" newest="" f size=0
  [ -d "$dir" ] || { log "  ⚠️  备份目录 ${dir} 还不存在 —— 定时备份还没产出过文件（首次安装属正常）"; return 0; }
  # 取 mtime 最新的那一份。用 shell 的 -nt 而不是 `ls -t | head` ——
  # 后者在 pipefail 下会因为上游吃 SIGPIPE 而不稳定（这个坑这份脚本里
  # 已经踩过一次，见测试文件第 19 组的说明）。
  for f in "$dir"/*.sql; do
    [ -f "$f" ] || continue
    if [ -z "$newest" ] || [ "$f" -nt "$newest" ]; then newest="$f"; fi
  done
  if [ -z "$newest" ]; then
    if [ "$CWQ_DEPLOY_REQUIRE_BACKUP_ARTIFACT" = "1" ]; then
      die "备份目录 ${dir} 里**一个备份产物都没有** —— 定时备份从未成功跑过。
     这是「比没有定时备份更危险」的那种状态：timer 显示 enabled、每天都跑、每天都失败。
     先手工跑一次确认：systemctl start cwq-backup.service && ls -l ${dir}/
     确认它能产出文件后重跑发布。**新版本已经上线（迁移与产物切换都完成了）。**"
    fi
    log "  ⚠️  备份目录 ${dir} 里**一个备份产物都没有** —— 定时备份可能从未成功跑过"
    log "     timer 显示 enabled ≠ 备份真的产出了文件。手工验一次："
    log "       systemctl start cwq-backup.service && ls -l ${dir}/"
    log "     要把这一档也升级成阻断：CWQ_DEPLOY_REQUIRE_BACKUP_ARTIFACT=1"
    return 0
  fi
  size=$(wc -c < "$newest" 2>/dev/null || echo 0)
  if [ "${size:-0}" -eq 0 ]; then
    die "最近一次备份产物是**空的**：${newest}（0 字节）
   那不是一份备份 —— 是被掐断（或失败）之后留下的空壳。
   手工跑一次并看日志：systemctl start cwq-backup.service && journalctl -u cwq-backup.service -n 50 --no-pager
   **新版本已经上线（迁移与产物切换都完成了）。**"
  fi
  log "  最近一次备份产物：${newest}（${size} 字节，非空 ✅）"
  return 0
}
check_backup_artifact "$BACKUP_DIR"

# (1.2) 离站备份定时器
#
# 与上面的本机 dump **分开说**：两者是不同的退路。本机 dump 写在同一块盘上，
# 机器坏了它跟着坏；离站备份在阿里云 OSS，是唯一能跨机器故障活下来的副本。
# 只有一个 timer 开着，等于只有一条退路 —— 而出事的时候才会发现是哪一条。
oss_timer_rc=0
enable_oss_backup_timer >/dev/null 2>&1 || oss_timer_rc=$?

if [[ "$oss_timer_rc" -eq 2 ]]; then
  # 与本机 dump 共用同一个关停标记：一个标记关掉所有定时备份。
  log "  离站备份按要求保持关闭（标记文件：${BACKUP_TIMER_OFF_MARKER}）"
  log "     要恢复：systemctl enable --now cwq-oss-backup.timer && 删掉那个标记文件"
elif [[ "$oss_timer_rc" -eq 0 ]]; then
  next_run=$(systemctl show cwq-oss-backup.timer -p NextElapseUSecRealtime --value 2>/dev/null || echo "")
  log "  离站备份（阿里云 OSS）已启用${next_run:+（下次：${next_run}）}"
  log "     它与本机 dump 错开半小时，两条退路都在"
elif [[ "$oss_timer_rc" -eq 6 ]]; then
  # **应用调度器接管了离站备份，旧 timer 已停用。**
  #
  # 两条路径干的是同一件事，同时启用就是每天备份两次（OSS 上同一份数据传两遍、
  # 备份记录每天多 10 行、备份时间多占一倍）。ARCHITECTURE §11.13 的硬约束。
  #
  # 判据是「最近有没有真的成功跑过」，所以停用的是**确凿的重复**，不是猜测。
  log "  离站备份由应用内调度器接管（system:oss_backup），旧的 cwq-oss-backup.timer 已停用"
  log "     两条路径同时启用会每天备份两次：同一份数据传两遍、备份记录翻倍"
  log "     要改回 systemd 那条：systemctl disable --now cwq-oss-backup.timer && systemctl enable --now cwq-oss-backup.timer"
elif [[ "$oss_timer_rc" -eq 3 ]]; then
  log "  ⚠️  产物里没有 cwq-oss-backup.* 单元，离站备份定时器没装上"
  log "     离站备份现在只发生在发版时与手工触发时"
elif [[ "$oss_timer_rc" -eq 5 ]]; then
  log "  ⚠️  OSS 参数没配全，离站备份定时器没启用 —— 离站备份现在只发生在手工触发时"
  log "     配好 endpoint / bucket / AccessKey（系统管理 → 数据安全）后："
  log "       systemctl enable --now cwq-oss-backup.timer"
else
  log "  ⚠️  离站备份定时器启用失败 —— 离站备份现在只发生在手工触发时"
  log "     手动补一次："
  log "       for u in cwq-oss-backup.service cwq-oss-backup.timer; do \\"
  log "         sed -e \"s|/opt/cwq/backups|${BACKUP_DIR}|g\" -e \"s|/opt/cwq|${APP}|g\" \\"
  log "           deploy/systemd/\$u > ${SYSTEMD_UNIT_DIR}/\$u; done"
  log "       systemctl daemon-reload && systemctl enable --now cwq-oss-backup.timer"
fi

# (1.5) 调度看门狗
#
# 计划任务由**外部调度服务**每分钟调一次 tick 驱动（见 README「启用定时调度」）。
# 那个服务挂了 → tick 不来 → 任务不被领取 → **所有定时任务静默停摆**，
# 而这件事应用自己发现不了（它只在被 tick 到时才醒着）。
#
# 看门狗就补这一段：每 15 分钟查一次「有任务到期没人领」，有就发告警邮件。
# 它**独立于应用**跑（systemd timer），所以它能发现"应用没被叫醒"。
watchdog_timer_rc=0
enable_watchdog_timer >/dev/null 2>&1 || watchdog_timer_rc=$?

if [[ "$watchdog_timer_rc" -eq 2 ]]; then
  log "  调度看门狗按要求保持关闭（标记文件：${WATCHDOG_TIMER_OFF_MARKER}）"
  log "     关掉它意味着「外部调度服务停了」这件事没人会被通知"
  log "     要恢复：systemctl enable --now cwq-scheduler-watchdog.timer && 删掉那个标记文件"
elif [[ "$watchdog_timer_rc" -eq 0 ]]; then
  next_run=$(systemctl show cwq-scheduler-watchdog.timer -p NextElapseUSecRealtime --value 2>/dev/null || echo "")
  log "  调度看门狗已启用${next_run:+（下次：${next_run}）}"
  log "     它每 15 分钟查一次「有计划任务到点没跑」，有就发告警邮件"
else
  log "  ⚠️  调度看门狗启用失败 —— 外部调度服务停掉时不会有任何通知"
  log "     手动装一次："
  log "       for u in cwq-scheduler-watchdog.service cwq-scheduler-watchdog.timer; do \\"
  log "         sed -e \"s|/opt/cwq|${APP}|g\" \\"
  log "           deploy/systemd/\$u > ${SYSTEMD_UNIT_DIR}/\$u; done"
  log "       systemctl daemon-reload && systemctl enable --now cwq-scheduler-watchdog.timer"
fi

# (1.6) 日志轮转规则
#
# **为什么必须自动装。** unit 里是 ``StandardOutput=append:…/api.log`` ——
# append 模式**不轮转**，而且没有任何东西管它的大小。日志只增不减。
#
# 以前这一步是手工的（见 deploy/tuning.md 第 11.3 节），于是它有两个坏处：
#   1. **靠人记得。** 换机、重装、新加的日志文件都会漏。
#   2. **规则里写死路径。** 手工装的那份要自己把 /opt/cwq 改成实际应用根；
#      改错的话 logrotate 盯的是一个不存在的路径，规则**看着装了、其实没转**。
#
# 这里渲染路径再写进 /etc/logrotate.d/，跟 unit 走同一套渲染（``render_unit`` 的
# 替换规则完全一致：先长后短）。**装完立刻演练一次**（logrotate -d），
# 演练报错就打出来 —— 装完不验等于没装。
#
# **查找顺序是「先脚本自己旁边那份，再 $APP/deploy」**，不是反过来。
# $APP/deploy 是这台机上「上一版发布工具」的落点，它可能是旧的；而脚本
# 自己旁边那份，是**本次发布真正在跑的这一版**。顺序反过来时，一台机器上
# 残留的旧目录会**遮蔽**新规则：新加的 cwq-backup 规则装不上，发布照样
# 打印「日志轮转规则已装」。生产机上就真有这么一份 2026-10-24 的旧副本
# （它的 logrotate/ 里只有 cwq-api）。
LOGROTATE_DIR="${LOGROTATE_DIR:-/etc/logrotate.d}"
JOURNALD_DIR="${JOURNALD_DIR:-/etc/systemd/journald.conf.d}"
install_logrotate_rules() {
  local src="" f dst
  for d in "$SCRIPT_DIR/logrotate" "$APP/deploy/logrotate"; do
    if [ -d "$d" ]; then src="$d"; break; fi
  done
  [ -n "$src" ] || return 3          # 产物里没有这份规则：不算失败，但没装上

  local installed=0
  for f in "$src"/cwq-*; do
    [ -f "$f" ] || continue
    dst="$LOGROTATE_DIR/$(basename "$f")"
    render_unit "$f" "$dst" || return 1
    installed=$((installed + 1))
  done
  [ "$installed" -gt 0 ] || return 3

  # 演练：不真转，只验规则本身（路径写错、语法错都会在这里报出来）。
  if command -v logrotate >/dev/null 2>&1; then
    for f in "$src"/cwq-*; do
      [ -f "$f" ] || continue
      local dst="$LOGROTATE_DIR/$(basename "$f")"
      if ! logrotate -d "$dst" >/dev/null 2>&1; then
        log "  ⚠️  logrotate 规则 $(basename "$f") 演练失败："
        logrotate -d "$dst" 2>&1 | sed 's/^/     /' | head -10
      fi
    done
  fi
  return 0
}

logrotate_rc=0
install_logrotate_rules >/dev/null 2>&1 || logrotate_rc=$?
if [[ "$logrotate_rc" -eq 0 ]]; then
  log "  日志轮转规则已装（${LOGROTATE_DIR}/cwq-*）：日志按天轮转、保留 7 份、压缩"
  log "     这一步以前是手工的（tuning.md 11.3），靠人记得 —— 换机就漏"
elif [[ "$logrotate_rc" -eq 3 ]]; then
  log "  ⚠️  产物里没有 deploy/logrotate/ 规则，日志轮转没装上 —— 日志只增不减"
else
  log "  ⚠️  日志轮转规则安装失败 —— 日志只增不减"
  log "     手动装一次："
  log "       for f in deploy/logrotate/cwq-*; do \\"
  log "         sed -e \"s|/opt/cwq/backups|${BACKUP_DIR}|g\" -e \"s|/opt/cwq|${APP}|g\" \\"
  log "           \$f > ${LOGROTATE_DIR}/\$(basename \$f); done"
fi

# (1.6.1) journald 的上限
#
# systemd 的默认值是「磁盘的 10%」（上限 4G）。这台机磁盘 49 G ⇒ 上限约 4.9 G，
# 被 4 G 封顶 —— 够大到把备份产物的地盘挤掉，而那 4 G 里绝大部分是几个月前
# 没人再看的启动日志。
#
# **按大小封顶、不按年龄删**：日志的价值在「最近出事了没」，不在「三个月前的
# 日志还在不在」。时间上限会按年龄销毁证据（某次未授权登录的痕迹），
# 大小上限只是「满了就从头写」。
install_journald_conf() {
  local src="" dst="$JOURNALD_DIR/cwq.conf"
  for d in "$SCRIPT_DIR/systemd" "$APP/deploy/systemd"; do
    if [ -f "$d/journald-cwq.conf" ]; then src="$d"; break; fi
  done
  [ -n "$src" ] || return 3
  mkdir -p "$JOURNALD_DIR" || return 1
  render_unit "$src/journald-cwq.conf" "$dst" || return 1
  # 改了 journald.conf 要重启 journald 才生效 —— 但**不重启也不该让发布失败**
  # （重启 journald 对正在跑的服务无影响，可下一次发布再补）。
  systemctl restart systemd-journald >/dev/null 2>&1 || true
  return 0
}

journald_rc=0
install_journald_conf >/dev/null 2>&1 || journald_rc=$?
if [[ "$journald_rc" -eq 0 ]]; then
  log "  journald 上限已装（${JOURNALD_DIR}/cwq.conf）：journal 总量封顶 500M"
else
  log "  ⚠️  journald 上限没装上 —— journal 会涨到磁盘的 10%（这台机约 4 G）"
  log "     手动装一次：cp deploy/systemd/journald-cwq.conf ${JOURNALD_DIR}/cwq.conf && systemctl restart systemd-journald"
fi

# (1.7) 发版残留目录
#
# ``.incoming.<pid>`` / ``.artifact.<pid>`` / ``.backend.incoming.<pid>`` 是
# 发布过程中的暂存目录。发布**成功**时会被删掉，但**失败时故意留着**
# （出事时要能翻现场）。
#
# 而「失败时留着」在长期运行下就是**只增不减**：每次失败留一个目录，
# 每个目录里是一整份后端代码 + 产物 tar.gz（实测单个约 1.1 MB）。没人会因为
# 「一个发布残留目录」去清它，于是它们一年年攒着。
#
# 这里只删**超过 7 天**的：刚失败的那次留着（现场还在有效期内），老的清掉。
# 留下的那一份在 ``${RELEASES}/${STAMP}/artifact`` 里还有一份产物副本，
# 所以删暂存目录不等于删现场。
prune_stale_staging() {
  local keep_days=7 d n=0
  for d in "$APP"/.incoming.* "$APP"/.artifact.* "$APP"/.backend.incoming.*; do
    [ -d "$d" ] || continue
    # 用 mtime 判龄（改名那一刻的目录 mtime）。
    #
    # **判据是 `+${keep_days}`，不是 `-${keep_days}`** —— 这两个前缀的意思
    # 正好相反，而原来的代码用的是 `-`：
    #   * ``-mtime -7`` = 「**7 天以内**修改过」（find 会把它**打印出来**）；
    #   * ``-mtime +7`` = 「**超过** 7 天」（同样会打印出来）。
    #
    # 原来写的是 `-`，于是 `[ -n "$(find ...)" ]` 对**新**目录成立 ——
    # **代码删掉的是刚失败的那一次、留下的是老的**，与上面那段注释
    # 「刚失败的那次留着，老的清掉」**正好相反**。
    # 后果是两头都坏：出事时「翻现场」的东西被清掉了，而真正该清的
    # 那些「只增不减、年年攒着」的反而永远留着。
    #
    # find 的输出非空 = 这个目录**够老**了 = 该删。
    if [ -n "$(find "$d" -maxdepth 0 -mtime "+${keep_days}" 2>/dev/null)" ]; then
      rm -rf "$d" && n=$((n + 1))
    fi
  done
  echo "$n"
}

stale_n=$(prune_stale_staging || echo 0)
if [[ "${stale_n:-0}" -gt 0 ]]; then
  log "  清掉 ${stale_n} 个超过 7 天的发版残留目录（.incoming.* / .artifact.* / .backend.incoming.*）"
fi

# (2) TRUSTED_PROXIES 没配 → IP 维度的登录节流形同虚设
#
# 不配时后端按 fail-closed 处理：**忽略** X-Forwarded-For，
# 于是全站共用 127.0.0.1 一个节流桶。后果不是「多一道防护」变弱，
# 而是这个桶会被**全站所有人共用** —— 一个来源反复试错，
# 会把整个公司（都经由同一个 nginx）一起拖进节流窗口。
#
# 它与 nginx 侧的 proxy_set_header X-Forwarded-For 是**一对**：
# 只配一边等于没配（配了 app 侧而 nginx 不发头 → 全是直连 IP；
# nginx 发了头而 app 不配 → 头被忽略）。
#
# **三种情况必须分开说，宁可漏报也不要误报。**
# 原来的写法只有两分（空 / 非空），而 grep 在**文件不存在**时退出码是 2
# （非 0）→ 走 else → 打印「已配置」。于是「.env 根本不存在」这个
# **更糟**的状态被报成了「已处理」：运维以为配了、其实没配，
# IP 维度节流退化成一个全站共用的桶。
#
# 触发路径不是假设：`deploy.sh` 第 3 步的 die 只在 `DATABASE_URL`
# 环境变量**也**为空时才拦，所以「DATABASE_URL=… deploy.sh」这条
# 完全合法的路径下 .env 可以压根不存在。
#
# ---------------------------------------------------------------------------
# **三档的处置不一样，这里说清楚为什么**
# ---------------------------------------------------------------------------
#
#   * 「文件不存在」/「没有这一项」 → **只告警**。
#     这两档说明的是「**读不到**」而不是「**读到了空的**」——
#     而读不到的时候，`.env` 可能压根不是这份部署的配置真源
#     （DATABASE_URL 走环境变量、配置在别处、容器注入…）。
#     在读不到事实的情况下断言「没配」，会把「配置在别处」误伤成
#     「部署不合格」。宁可漏报也不要误报。
#
#   * 「**这一项在、值是空的**」 → **阻断**。
#     这一档是**读到了事实**：配置文件在、这一项在、值就是空的。
#     而「空的」不是「没配」，是「**明确配成了空**」——
#     .env.example 的默认值恰好就是空的（照抄示例部署必然落在这个形态）。
#
# 后果（为什么这一档必须拦）：
#   * 后端按 fail-closed 处理：忽略 X-Forwarded-For → 全站共用
#     127.0.0.1 一个节流桶。**任何匿名用户**连续 30 次错误登录
#     （login_ip_max_failures=30 / login_ip_window_seconds=900）
#     就能把**全公司**的登录锁 15 分钟，而且可以无限重复触发；
#   * 每一条登录审计记录的来源 IP 都退化成 127.0.0.1 ——
#     IP 维度的事后追溯彻底失效。
#
# **豁免**：CWQ_DEPLOY_ALLOW_EMPTY_TRUSTED_PROXIES=1
# （与 CWQ_ALLOW_ANY_HOST=1 同一套命名风格）。
# 确实要接受这个风险时用它 —— 比如这台机器前面**没有**反代、
# 或者 IP 维度的限流另有实现。
# ---------------------------------------------------------------------------
: "${CWQ_DEPLOY_ALLOW_EMPTY_TRUSTED_PROXIES:=0}"
ENV_FILE="$APP/backend/.env"
if [[ ! -f "$ENV_FILE" ]]; then
  log "  ⚠️  ${ENV_FILE} 不存在 —— **无法确认** TRUSTED_PROXIES 是否配置"
  log "     读不到配置文件却报「已配置」，是比误报更糟的方向："
  log "     生产上会以为配了、其实没配，IP 维度节流退化成一个全站共用的桶。"
  log "     配法见 deploy/tuning.md 第八节。改完要重启 cwq-api 才生效。"
elif ! grep -qE '^[[:space:]]*TRUSTED_PROXIES[[:space:]]*=' "$ENV_FILE"; then
  log "  ⚠️  ${ENV_FILE} 里**没有** TRUSTED_PROXIES 这一项 —— IP 维度登录节流当前形同虚设（全站共用一个桶）"
  log "     配法见 deploy/tuning.md 第八节。改完要重启 cwq-api 才生效。"
elif grep -qE '^[[:space:]]*TRUSTED_PROXIES[[:space:]]*=[[:space:]]*"?[[:space:]]*"?[[:space:]]*$' "$ENV_FILE"; then
  if [[ "$CWQ_DEPLOY_ALLOW_EMPTY_TRUSTED_PROXIES" == "1" ]]; then
    log "  ⚠️  TRUSTED_PROXIES 是空的 —— 已按 CWQ_DEPLOY_ALLOW_EMPTY_TRUSTED_PROXIES=1 放行"
    log "     风险自负：全站共用一个节流桶，登录审计里的来源 IP 会退化成 127.0.0.1"
  else
    die "TRUSTED_PROXIES 是空的 —— **这一版的部署是不合格的**。
   发布本身已经完成（迁移与产物切换都已生效），但：
     * IP 维度的登录节流退化成一个**全站共用的桶** —— 任何匿名用户
       连续 30 次错误登录就能把全公司的登录锁 15 分钟，且可无限重复触发；
     * 每一条登录审计记录的来源 IP 都退化成 127.0.0.1，IP 维度的事后追溯失效。
   配法见 deploy/tuning.md 第八节（生产应为 TRUSTED_PROXIES=127.0.0.1），
   改完要重启 cwq-api 才生效。
   确实要接受这个风险：CWQ_DEPLOY_ALLOW_EMPTY_TRUSTED_PROXIES=1 deploy.sh"
  fi
else
  log "  TRUSTED_PROXIES 已配置"
fi

log "✅ 发布完成（${SHA}）"

# 暂存目录：产物已经解压进 ${APP}，这里只是下载暂存。
# 第 3 步解新代码用的那份暂存目录（${INCOMING}）与第 5 步覆盖现网前解包的
# 那份（${CODE_STAGE}）也一并清掉 —— 它们只在发布过程中有用。
# 中途失败时这几个目录都**故意留着**，方便翻现场；产物另有一份在
# ${RELEASES}/${STAMP}/artifact，所以留着并不等于「只有现场里有新代码」。
rm -rf "$STAGE" "$INCOMING" "$CODE_STAGE"

# 只保留最近 KEEP 份备份
ls -dt "$RELEASES"/*/ 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -rf

# 前端的版本化目录同理只留 KEEP 份。
#
# **保留的那几份不是「垃圾」**：上一版 release 目录还在，回退（trap 里
# 把 dist 软链指回去）之后，旧前端引用的 /assets/* 仍然打得开 ——
# 旧布局下那些文件在切换那一刻就没了，回退回去也是一堆 404。
if [[ -n "${FRONT_RELEASES:-}" && -d "$FRONT_RELEASES" ]]; then
  ls -dt "$FRONT_RELEASES"/dist-* 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -rf
fi
