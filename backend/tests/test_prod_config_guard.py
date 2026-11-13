"""生产配置的启动硬校验（审计 P3-04）。

审计的原话是「**区分不等于阻断**」：``/api/health`` 早就靠 secret 是否
以 ``dev-`` 开头来判断环境了，说明团队知道要区分，但那个判断只影响
健康检查的返回值 —— 带着默认 secret 的进程照样正常启动、正常签发令牌。

对一套记账系统来说这意味着：任何拿到默认配置启动的人，
签出来的 token 全世界都能伪造（HS256 是对称签名，密钥就是源码里的
那一串）。

这些配置**没有被利用过**，这里要修的是「不该能启动」而不是「已出事」。
所以用例直接调校验函数，而不是真的起进程 —— 校验逻辑必须能脱离
FastAPI 启动单独测。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core.config import Settings, validate_production_settings

GOOD_SECRET = "a" * 48
# 库口令 16 位（审查 L-08：生产校验现在要求库口令 ≥16 字符，且**按真实
# 口令算**而不是按连接串里的百分号编码字面量算）。
GOOD_DB = "postgresql+psycopg://cwq:Str0ngP%40ssXYZwAB@db.internal:5432/cwq"


def _prod(**kw):
    """一份**合规**的生产配置。

    ``trusted_proxies`` 与 ``mcp_allowed_hosts`` 也在里面：这两项现在是
    **阻断**级的（审查 §3.44 / §4.3-2），留空就起不来 —— 所以「合规」的
    基准配置必须把它们配上（豁免口见 ``*_WARN_ONLY``，另有专门的文件
    ``tests/test_audit_fix_prod_config_gates.py`` 逐项验）。
    """
    base = dict(jwt_secret=GOOD_SECRET, database_url=GOOD_DB,
                trusted_proxies="127.0.0.1",
                mcp_allowed_hosts="acct.example.com:*")
    base.update(kw)
    return Settings(**base)


def _check(s):
    """按**生产**环境校验。

    必须显式传 env="prod"：conftest 里设了 APP_ENV=test，不写的话
    detect_env 会返回 test，校验直接跳过 —— 下面这些用例就全成了
    「DID NOT RAISE」。这是本文件第一个版本的真实经历。
    """
    return validate_production_settings(s, env="prod")


# --------------------------------------------------------------------- 正常放行


def test_合规生产配置通过校验():
    _check(_prod())          # 不抛异常即通过


def test_默认配置在没人显式声明环境时也必须被拦下():
    """**这条是整个修复的核心。**

    审计说的「区分不等于阻断」具体就是这个形态：旧口径是
    「secret 以 dev- 开头 ⇒ dev」，而默认 secret 恰好就叫
    dev-secret-change-me-before-deploy —— 配置自己给自己开了免检，
    于是带默认密钥启动一路畅通。

    所以必须验证：什么都不配（app_env 取默认 prod）时，默认配置被拦。
    显式 app_env="" 是为了不让 conftest 里的 APP_ENV=test 混进来。
    """
    with pytest.raises(ValueError):
        validate_production_settings(
            Settings(jwt_secret="dev-secret-change-me-before-deploy", app_env=""))


def test_dev环境不校验():
    """开发机用默认 secret 是正常的 —— 拦掉它只会让人学会用绕过开关。"""
    s = Settings(jwt_secret="dev-secret-change-me-before-deploy")
    validate_production_settings(s, env="dev")
    validate_production_settings(s, env="test")


# --------------------------------------------------------------------- 必须拦下


def test_默认secret拒绝启动():
    with pytest.raises(ValueError) as e:
        _check(_prod(jwt_secret="dev-secret-change-me-before-deploy"))
    assert "JWT" in str(e.value).upper() or "secret" in str(e.value).lower()


def test_secret太短拒绝启动():
    """HS256 的密钥长度直接决定暴力破解的成本。太短等于没设。"""
    with pytest.raises(ValueError):
        _check(_prod(jwt_secret="short"))


@pytest.mark.parametrize("secret,why", [
    ("dev-secret-change-me-before-deploy", "官方默认值"),
    ("changeme", "常见的占位符"),
    ("secret", "secret 字样"),
    ("your-secret-here", "模板占位符"),
])
def test_弱口令清单里的secret一律拒绝(secret, why):
    with pytest.raises(ValueError):
        _check(_prod(jwt_secret=secret))


def test_数据库URL带默认口令拒绝启动():
    """config.py 里的默认口令是 cwq123，写死在源码里。"""
    with pytest.raises(ValueError) as e:
        _check(_prod(
            database_url="postgresql+psycopg://cwq:cwq123@localhost:15432/cwq"))
    assert "口令" in str(e.value) or "密码" in str(e.value)


def test_一次报出所有问题():
    """配置错了就让人一项项试错，是把人往「干脆全用默认值」推。
    该一次说清哪儿不对。"""
    with pytest.raises(ValueError) as e:
        _check(_prod(
            jwt_secret="dev-secret-change-me-before-deploy",
            database_url="postgresql+psycopg://cwq:cwq123@localhost:5432/cwq"))
    msg = str(e.value)
    assert msg.count("\n") >= 2 or "；" in msg or "," in msg, (
        f"应当一次列出全部问题，实际：{msg}")


# --------------------------------------------------------------------- 健康检查口径


def test_健康检查的环境判定与校验用的是同一个口径():
    """原来健康检查靠 secret 是否以 dev- 开头判断环境 —— 那只是**显示**。

    如果校验用另一套口径，就会出现「校验说你是 prod、健康检查说你是
    dev」这种自相矛盾，排查时很难看出来。
    """
    from app.core.config import detect_env

    # 显式指定优先
    assert detect_env(_prod(), env="dev") == "dev"
    assert detect_env(_prod(), env="prod") == "prod"
    # **没声明就是 prod**：判定「像不像开发环境」等于让配置自己给自己
    # 开免检，而默认配置恰好就长成 dev-secret-* 的样子。
    #
    # 这里必须显式 app_env=""：conftest 设了 APP_ENV=test，pydantic-settings
    # 会把它读进 Settings，不覆盖的话读到的就不是默认值了。
    assert detect_env(Settings(jwt_secret=GOOD_SECRET, app_env="")) == "prod"
    assert detect_env(Settings(jwt_secret="dev-secret-change-me-before-deploy",
                               app_env="")) == "prod"
    assert detect_env(Settings(app_env="dev")) == "dev"


def test_校验会记入日志(caplog):
    """运维要能从日志确认「这次启动到底过了哪些检查」。"""
    import logging

    with caplog.at_level(logging.INFO, logger="app.core.config"):
        _check(_prod())
    assert caplog.records, "配置校验结果没有写进日志"


# --------------------------------------------------------------------- 日志级别


def test_日志级别默认INFO且可配置():
    """P3-14：级别以前完全取决于外部环境怎么配。"""
    assert _prod().log_level == "INFO"
    assert _prod(log_level="WARNING").log_level == "WARNING"
    # 小写也要认 —— 部署脚本里手写 "debug" 的人比你想象的多
    assert _prod(log_level="debug").log_level == "DEBUG"


def test_生产环境开DEBUG拒绝启动():
    """DEBUG + DB_ECHO 会把带绑定参数的 SQL 连同账套数据打进日志。"""
    with pytest.raises(ValueError) as e:
        _check(_prod(log_level="DEBUG"))
    assert "LOG_LEVEL" in str(e.value)


def test_dev环境允许DEBUG():
    """开发机要能开调试，否则「本地能复现、日志里看不到」两件事会互相打架。"""
    s = _prod(log_level="DEBUG")
    validate_production_settings(s, env="dev")


def test_非法日志级别直接拒绝构造():
    """静默回退到 INFO 会把「我以为在打 DEBUG」藏起来：没人会去看少了什么。"""
    with pytest.raises(Exception) as e:
        Settings(jwt_secret=GOOD_SECRET, log_level="TRACE")
    assert "LOG_LEVEL" in str(e.value)


# --------------------------------------------------------------------- DB_ECHO


def test_生产环境开DB_ECHO拒绝启动():
    """**DB_ECHO 自己就该拦，而不是靠 LOG_LEVEL 顺便拦。**

    `test_生产环境开DEBUG拒绝启动` 看着像已经覆盖了这件事，其实没有：
    那条拦的是「LOG_LEVEL=DEBUG」，而 `echo` 是交给 SQLAlchemy engine 的，
    与 Python 的日志级别是**两套机制**。所以 `LOG_LEVEL=INFO + DB_ECHO=true`
    能从那条校验下面完整走过去。

    走下去之后会发生什么：正常启动、没有任何警告，然后安静地把带绑定参数的
    SQL —— 也就是全公司每一张凭证的金额 —— 一行行写进日志文件。
    这种失效没有任何症状可观察，所以必须在启动前挡住。
    """
    with pytest.raises(ValueError) as e:
        _check(_prod(db_echo=True))
    assert "DB_ECHO" in str(e.value)


def test_DB_ECHO不是靠DEBUG那条顺带拦住的():
    """把这条钉住，是因为「看着已经拦了」正是当初漏掉它的原因。

    上面的 `test_生产环境开DEBUG拒绝启动` 会让人以为 DB_ECHO 已经管住了。
    真正要守住的是：**即便日志级别是正常的 INFO**，开 DB_ECHO 也必须被拒。
    """
    s = _prod(db_echo=True, log_level="INFO")
    assert s.log_level == "INFO", "前提写错了：这条用的就是 INFO"
    with pytest.raises(ValueError):
        _check(s)


# ------------------------------------------------------- JWT 算法白名单（P2-11）


def test_生产环境JWT_ALGORITHM必须是HMAC家族():
    """密钥的长度、弱口令、默认值都查了，**唯独没查算法**。

    现在补上。`none` 是最坏的一种：它意味着「签名不参与验证」。
    当前 PyJWT 在 `algorithms=["none"]` 下会拒绝无签名 token，所以这还
    不是活着的洞；但它是「一次重构就变成真漏洞」的那类缺口 ——
    哪天有人改成按 token 自带的 alg 选算法，这里就是最后一道拦。
    """
    for bad in ("none", "None", "RS256", "ES256", "PS256", "hs256", ""):
        with pytest.raises(ValueError) as e:
            _check(_prod(jwt_algorithm=bad))
        assert "JWT_ALGORITHM" in str(e.value), f"报错里没点名 JWT_ALGORITHM：{bad}"


def test_HMAC算法白名单放行():
    for ok in ("HS256", "HS384", "HS512"):
        _check(_prod(jwt_algorithm=ok))      # 不抛异常即通过


def test_算法这条不靠dev环境顺带通过():
    """dev/test 会整体跳过生产校验 —— 所以「算法不合法但环境是 dev」
    仍然能构造出来，这不构成问题；这里要钉住的是**生产**下确实拦得住。"""
    s = _prod(jwt_algorithm="none")
    assert s.jwt_algorithm == "none", "前提写错了：这条用的确实是非法算法"
    with pytest.raises(ValueError):
        _check(s)


def test_dev环境允许DB_ECHO():
    """开发机要能看 SQL，否则「本地复现不了」和「库里明明是这样」会打架。"""
    validate_production_settings(_prod(db_echo=True), env="dev")


def test_DB_ECHO默认关闭且可配置():
    assert _prod().db_echo is False
    assert _prod(db_echo=True).db_echo is True


def test_DB_ECHO与DEBUG是两个独立问题():
    """两个都开时，错误里**两条**都要出现 —— 少说一条，运维就只改一条，
    改完再发一次还是起不来，然后开始怀疑这个校验是不是坏了。"""
    with pytest.raises(ValueError) as e:
        _check(_prod(db_echo=True, log_level="DEBUG"))
    msg = str(e.value)
    assert "DB_ECHO" in msg
    assert "LOG_LEVEL" in msg



# --------------------------------------------------------------------- 审查 H-01
#
# 管理员邮箱 MFA 的验证链接基址。
#
# **这一条为什么进 problems 而不是 warning**：留空时宿主退回 ``request.base_url``
# —— 那是**客户端给的 Host 头**。于是攻击者拿到管理员口令后，带
# ``Host: evil.example`` 登录一次，系统会向管理员邮箱发出一封**域名正规、
# 系统自己发出**的邮件，但链接指向攻击者的域名；管理员点开 → 令牌落到对方
# 服务器 → 对方换到管理员访问令牌。**二次验证反而成了投递通道。**
#
# 这与 JWT 密钥同一档：一次配置缺失 = 一条完整的管理员接管链。


def test_MFA开着而链接基址为空时拒绝启动():
    with pytest.raises(ValueError) as e:
        _check(_prod(admin_mfa_enabled=True, admin_mfa_link_base=""))
    assert "ADMIN_MFA_LINK_BASE" in str(e.value)


def test_MFA链接基址不是https时拒绝启动():
    with pytest.raises(ValueError) as e:
        _check(_prod(admin_mfa_enabled=True, admin_mfa_link_base="http://acct.example.com"))
    assert "ADMIN_MFA_LINK_BASE" in str(e.value)


def test_MFA链接基址配对了就放行():
    _check(_prod(admin_mfa_enabled=True, admin_mfa_link_base="https://acct.example.com"))


def test_MFA没开时不要求配链接基址():
    """MFA 默认关着 —— 为一个没开的功能拒绝启动，是拿可用性换一个不存在的风险。"""
    _check(_prod(admin_mfa_enabled=False, admin_mfa_link_base=""))


def test_dev环境不要求MFA链接基址():
    validate_production_settings(
        _prod(admin_mfa_enabled=True, admin_mfa_link_base=""), env="dev")


# --------------------------------------------------------------------- 审查 L-03
#
# MCP 的 Host 白名单（DNS 重绑定防护）。
#
# **口径变了**：现在是「MCP 开着就必须配白名单」（审查 §4.3-2）。原来
# 「默认不拦」的理由是「``.env.example`` 里 ``MCP_ALLOWED_HOSTS=`` 本来
# 就是空的（而 ``MCP_ENABLED=true``），默认就拦的话照抄示例的部署会直接
# 起不来」—— 而 ``MCP_ENABLED`` 默认 true 意味着**照抄示例的部署正好落在
# 「MCP 开着 + 白名单空」这个形态里**，启动闸门对它是完全沉默的。
#
# 想要豁免的部署用 ``MCP_ALLOWED_HOSTS_WARN_ONLY=true``（本机直连、不对外
# 的部署确实不需要白名单）。逐项的断言在
# ``tests/test_audit_fix_prod_config_gates.py``。


def test_MCP强制模式下没配Host白名单就拒绝启动():
    with pytest.raises(ValueError) as e:
        _check(_prod(mcp_enabled=True, mcp_enforce_allowed_hosts=True,
                     mcp_allowed_hosts=""))
    assert "MCP_ALLOWED_HOSTS" in str(e.value)


def test_MCP非强制模式下没配Host白名单现在也拒绝启动():
    """**口径变了**：``MCP_ENFORCE_ALLOWED_HOSTS`` 不再是开关本身。

    「MCP 开着 + 白名单空」是**默认形态**（``MCP_ENABLED`` 默认 true），
    所以它现在**一律**拒绝启动 —— 不再取决于那个默认 false 的开关。
    豁免口是 ``MCP_ALLOWED_HOSTS_WARN_ONLY=true``。
    """
    with pytest.raises(ValueError) as e:
        _check(_prod(mcp_enabled=True, mcp_enforce_allowed_hosts=False,
                     mcp_allowed_hosts=""))
    assert "MCP_ALLOWED_HOSTS" in str(e.value)


# --------------------------------------------------------------------- 审查 M-13
#
# ``.env.example`` 里的 ``APP_ENV``。
#
# **它原来写的是 ``APP_ENV=dev``** —— 于是「``cp .env.example .env`` 然后直接
# 上生产」这条最常见的路径，会把**全部**生产配置校验一起关掉：弱 JWT 密钥
# 能签发任意用户的令牌、``/docs`` 与 ``/openapi.json`` 对外暴露完整路由表、
# CORS 中间件被装上。三条防线同时失效，而进程不会给任何提示。
#
# 下面这条把「示例文件里那个键必须是空的」钉死。


def test_env_example里的APP_ENV必须留空():
    """留空 = 走 config.py 的默认 prod = fail-closed（审查 M-13）。

    这条用例守的是**文件内容**，不是运行时行为 —— 因为风险恰恰在于
    「照抄示例直接上线」这条路径：只要示例里写着 ``APP_ENV=dev``，
    一次 ``cp`` 就是一次自我免检。
    """
    from pathlib import Path

    example = Path(__file__).resolve().parents[2] / ".env.example"
    text = example.read_text(encoding="utf-8")
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    assert values.get("APP_ENV", "") == "", (
        f".env.example 里的 APP_ENV={values.get('APP_ENV')!r} —— "
        "照抄示例上线会把全部生产配置校验一起关掉。留空（= 默认 prod）。")


# --------------------------------------------------------------------- 审查 L-08
#
# 数据库口令的长度下限。
#
# **长度必须按"真实口令"量，而不是按连接串里的字面量量。**
# 连接串里的口令是**百分号编码**的，而百分号编码能把一个字符撑成三个 ——
# 于是 ``%41%41%41%41%41%41``（真实口令 6 个字符）在字面上是 18 个字符，
# 能轻松越过长度下限。而百分号编码是**任何含特殊字符的口令都必须用**的形式，
# 不是刻意构造的边角情况。


def test_库口令长度按真实口令算而不是按编码后的字面量():
    from app.core.config import _db_password

    assert _db_password("postgresql+psycopg://cwq:%41%41%41%41%41%41@h:5432/d") == "AAAAAA"
    assert _db_password("postgresql+psycopg://cwq:Str%40ngP%40ss@h:5432/d") == "Str@ngP@ss"
    assert _db_password("postgresql+psycopg://cwq:cwq123@h:5432/d") == "cwq123"


def test_百分号编码撑长度的口令过不了长度下限():
    """6 个字符的真实口令，编码成 18 个字面量 —— 仍然必须被拦。"""
    with pytest.raises(ValueError) as e:
        _check(_prod(database_url="postgresql+psycopg://cwq:%41%41%41%41%41%41@h:5432/d"))
    assert "数据库密码" in str(e.value)


def test_够长的库口令放行():
    _check(_prod(database_url="postgresql+psycopg://cwq:Str0ngP%40ssXYZwAB@h:5432/d"))


# --------------------------------------------------------------------- 连接预算
#
# 2026-11-08 生产 500 的根因：应用侧池上限 **30** > 普通角色可用槽位 **27**。
#
# 这个缺口能长期存活，是因为**没有任何一处断言过这条不等式**：
# `deploy/tuning.md` 第 111 行把「池上限 30」与 `max_connections 30` 写成
# 「精确对齐」，而 `superuser_reserved_connections` 那 3 个槽从来没进过算式。
#
# 下面三条把这条等式钉死。它们读的是**仓库里的三份声明**：
#
#   · `config.py` 的池默认值             （应用侧）
#   · `.env.example` 的进程数与在途上限   （部署侧）
#   · `deploy/tuning.md` 的 ALTER SYSTEM （PG 侧）
#
# 任何一份改了、另外两份没跟上，测试就红 —— 2026-11-08 的缺口正是这么长出来的。
#
# 用 `model_fields[...].default` 而不是 `Settings()`：要断言的是**仓库里
# 提交的那份默认值**，不是某台机器上被 `.env` 覆盖之后的样子。


def _root() -> Path:
    return Path(__file__).resolve().parents[2]


def _default(name: str):
    """``Settings`` 上某个字段的**类默认值**（不读 .env、不读环境变量）。"""
    return Settings.model_fields[name].default


def _env_example() -> dict[str, str]:
    """把 ``.env.example`` 读成键值表（与 ``test_env_example里的APP_ENV必须留空`` 同一套解析）。"""
    values: dict[str, str] = {}
    for line in (_root() / ".env.example").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


def _tuning_md() -> str:
    return (_root() / "deploy" / "tuning.md").read_text(encoding="utf-8")


def test_连接池上限必须装得进PG的可用槽里():
    """**这条是 2026-11-08 生产 500 的护栏。**

    完整等式（少算任何一项都会重现那次事故）::

        进程数 × (pool_size + max_overflow)      ← 应用侧上限
        + 其它进程的预留                          ← 看门狗 / OSS 备份 / pg_dump
        + superuser_reserved_connections          ← PG 自己要留的
        ≤ max_connections                         ← 实际生效值

    事故当天：应用侧 2 × (5 + 10) = 30，PG 侧 30 − 3 = 27，**超 3 个槽**。
    突发时 PG 直接拒绝建连（``FATAL: remaining connection slots are reserved
    for roles with the SUPERUSER attribute``）→ 接口 500。

    **注意那个报错不是** ``sorry, too many clients already``：两者来自不同的
    拒绝路径，在 PG 日志里 grep 后者是 0 命中，判错会让排查方向整个跑偏。
    """
    workers = int(_env_example()["CWQ_API_WORKERS"])
    pool_ceiling = workers * (_default("db_pool_size") + _default("db_pool_max_overflow"))
    reserve = _default("db_other_conn_reserve")
    usable = _default("db_max_connections") - _default("db_superuser_reserved_connections")
    assert pool_ceiling + reserve <= usable, (
        f"连接预算装不下：{workers} 进程 × "
        f"({_default('db_pool_size')} + {_default('db_pool_max_overflow')}) "
        f"= {pool_ceiling}，加其它进程预留 {reserve} = {pool_ceiling + reserve}，"
        f"而 PG 普通角色只有 {usable} 个槽"
        f"（max_connections {_default('db_max_connections')} − "
        f"superuser_reserved {_default('db_superuser_reserved_connections')}）。"
        "超了就是 2026-11-08 那次：突发时新连接被 PG 直接拒，接口 500。"
    )


def _nginx_keepalive() -> int:
    """``deploy/nginx/*.conf`` 里 upstream 声明的 keepalive，取最大值。

    **只看非注释行** —— 这两份配置里大段注释在解释 keepalive，正文里没有分号。
    """
    values = [
        int(m.group(1))
        for conf in sorted((_root() / "deploy" / "nginx").glob("*.conf"))
        for line in conf.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
        for m in [re.match(r"\s*keepalive\s+(\d+)\s*;", line)]
        if m
    ]
    assert values, "deploy/nginx/*.conf 里找不到 upstream keepalive"
    return max(values)


def test_在途请求上限必须盖得住nginx的keepalive():
    """``--limit-concurrency`` 数**开着的 socket 与在途请求**，两份各算各的。

    uvicorn 的判据是 ``len(self.connections) >= limit or len(self.tasks) >= limit``
    （h11_impl.py），空闲的 keep-alive 连接照样留在 connection 那一份里。
    nginx 上游配了 ``keepalive 4``，也就是说**常态**就有 4 条连接挂着 ——
    上限低于它，一波突发之后正常请求直接被回 503，而且看起来像「服务挂了」。

    这条原来断言的是反方向（「不得超过每 worker 的连接上限 10」），
    并在 2026-11-08 把默认值从 32 压到了 10。压错了：数据库那一侧的保护
    由 ``DB_POOL_SIZE + DB_POOL_MAX_OVERFLOW`` 加 ``DB_POOL_TIMEOUT`` 负责
    （超时转 503，见 ``main.pool_timeout_handler``），不靠这个值。
    """
    keepalive = _nginx_keepalive()
    concurrency = int(_env_example()["CWQ_API_MAX_CONCURRENCY"])
    assert concurrency >= keepalive, (
        f"CWQ_API_MAX_CONCURRENCY={concurrency} 低于 nginx upstream 的 "
        f"keepalive {keepalive} —— 它数的是开着的 socket，空闲 keep-alive "
        "连接也占名额，正常请求会被当成超限回 503。"
    )


# nginx 的 ``worker_processes auto`` 在 4 核生产机上就是 4 个 worker。
# keepalive 是**每个 nginx worker 各一份**，所以这一项要乘它。
NGINX_WORKERS = 4


def test_空闲上游连接不能占满uvicorn的socket名额():
    """**按「最坏全落在一个 worker 上」算，不是按总量算。**

    这条原来只比总量：``nginx worker 数 × keepalive × 2 ≤
    uvicorn worker 数 × --limit-concurrency``。总量对上了，**倾斜没算** ——
    这个 upstream **只有一个 server**（``server 127.0.0.1:8000``，
    uvicorn 的几个 worker 共享同一个监听 socket），**空闲连接归哪个
    uvicorn worker 由内核决定**，而且一旦建立就**粘住**（内核唤醒的是
    同一个在 epoll 上等待的 worker）。最坏情况下，**所有 nginx worker
    的空闲连接都落在同一个 uvicorn worker 上**。

    那个 worker 的名额被空闲连接吃光 → 新连接直接被回 503
    （uvicorn 判的是 ``len(self.connections) >= limit or len(self.tasks) >= limit``，
    空闲 keep-alive
    连接照样占名额），现象像「服务挂了」。

    **这不是理论**：保留窗口内（2026-10-31 起）的 21 条 503 **全是**这种
    19 字节的 uvicorn 拒绝 —— 17 条是 ``/api/print/invoices/…`` 的 PNG（11-01
    一次 64 页打印），4 条是 11-08 的 ``/api/books/30/…``（PG 连接槽耗尽顶过
    上限，属下游症状）。另有 8 条 92 字节的插件 JSON 503 发生在 10-29
    （日志已轮转掉，现在核不回来），不是 uvicorn 发的。

    所以判据落在**每个 uvicorn worker**上：最坏空闲连接数
    （= nginx worker 数 × keepalive）不能超过它的 socket 名额的一半。
    """
    keepalive = _nginx_keepalive()
    concurrency = int(_env_example()["CWQ_API_MAX_CONCURRENCY"])
    worst_case_idle = NGINX_WORKERS * keepalive
    assert worst_case_idle * 2 <= concurrency, (
        f"nginx 的 {NGINX_WORKERS} 个 worker × keepalive {keepalive} = "
        f"{worst_case_idle} 条空闲上游连接，**最坏会全落在同一个 uvicorn "
        f"worker 上**（upstream 只有一个 server，归哪个 worker 由内核决定）。"
        f"那个 worker 只有 {concurrency} 个 socket 名额"
        f"（--limit-concurrency，空闲 keep-alive 连接照样占名额），"
        f"空闲连接吃掉一半以上，新连接就会直接被回 503。"
    )


def _max_invoice_pages() -> int:
    """``print_pages.MAX_INVOICE_PAGES`` —— 一次打印最多带多少张发票页。"""
    text = (_root() / "backend" / "app" / "invoice" / "print_pages.py").read_text(
        encoding="utf-8")
    m = re.search(r"^MAX_INVOICE_PAGES\s*=\s*(\d+)", text, re.M)
    assert m, "print_pages.py 里找不到 MAX_INVOICE_PAGES"
    return int(m.group(1))


def test_socket名额要装得下一次多页打印的并发():
    """**一次多页打印会让几十上百个 PNG 请求同时在飞。**

    打印页里那张 ``<img>`` 是**裸请求**（token 在 localStorage，
    ``iframe.src`` 带不上 Authorization），浏览器一拿到打印页就把全部页
    一起拉。生产实测：同一秒最多 26 个 PNG 请求，那一分钟 74 个；
    硬上限是 ``MAX_INVOICE_PAGES``（200）。

    每个请求从建立到响应写完都**占着一个 socket**，而 ``--limit-concurrency``
    数的就是 socket —— 名额不够就是 503（19 字节的
    ``Service Unavailable``），现象像「打印就坏几张图」。

    判据按**每个 worker**算：``一次打印的页数 ÷ worker 数`` 加上
    最坏情况下的空闲连接数，不能超过该 worker 的 socket 名额。
    """
    pages = _max_invoice_pages()
    keepalive = _nginx_keepalive()
    api_workers = int(_env_example()["CWQ_API_WORKERS"])
    concurrency = int(_env_example()["CWQ_API_MAX_CONCURRENCY"])
    need = pages // api_workers + NGINX_WORKERS * keepalive
    assert need <= concurrency, (
        f"一次打印最多 {pages} 张发票页，{api_workers} 个 uvicorn worker "
        f"平均要扛 {pages // api_workers} 个并发 PNG 请求，加上最坏 "
        f"{NGINX_WORKERS} × keepalive {keepalive} = "
        f"{NGINX_WORKERS * keepalive} 条空闲连接，需要 {need} 个 socket 名额，"
        f"而 --limit-concurrency 只有 {concurrency} —— 不够就是 503。"
    )


def _nginx_keepalive_timeout() -> int:
    """``deploy/nginx/*.conf`` 里 upstream 的 ``keepalive_timeout``（秒），取最小。"""
    values = [
        int(m.group(1))
        for conf in sorted((_root() / "deploy" / "nginx").glob("*.conf"))
        for line in conf.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
        for m in [re.match(r"\s*keepalive_timeout\s+(\d+)\s*s\s*;", line)]
        if m
    ]
    assert values, "deploy/nginx/*.conf 里找不到 upstream keepalive_timeout"
    return min(values)


def _uvicorn_timeout_keep_alive() -> int:
    """``start_server.py`` 里 uvicorn 的 ``--timeout-keep-alive``（秒）。"""
    text = (_root() / "backend" / "scripts" / "start_server.py").read_text(
        encoding="utf-8")
    m = re.search(r"--timeout-keep-alive',\s*'(\d+)'", text)
    assert m, "start_server.py 里找不到 --timeout-keep-alive"
    return int(m.group(1))


def test_nginx的空闲上游连接必须比后端先放弃():
    """nginx upstream 的 ``keepalive_timeout`` 必须**小于** uvicorn 的
    ``--timeout-keep-alive``。

    两边**正好打平**（都是 60 秒）时，到点 nginx 认为「这条还能复用」，
    uvicorn 同时把它关了 —— 于是复用到一条正在关闭的连接，
    nginx 收到 ``upstream prematurely closed connection`` → 回 502。
    保留窗口内共 11 次，其中**真正落成 502 的只有 3 条**
    （502 一共 160 条：153 条是发版重启窗口的 ``connect() failed``、
    4 条是 ``recv() failed``）。

    **必须让 nginx 先放弃**：早 10 秒（50s vs 60s）就够，
    不用改 uvicorn 那一侧（那是「后端多久不吭声就断开」的语义，
    改它会影响真实的慢请求）。
    """
    nginx_timeout = _nginx_keepalive_timeout()
    uvicorn_timeout = _uvicorn_timeout_keep_alive()
    assert nginx_timeout < uvicorn_timeout, (
        f"nginx upstream 的 keepalive_timeout 是 {nginx_timeout}s，"
        f"uvicorn 的 --timeout-keep-alive 是 {uvicorn_timeout}s —— "
        "两边打平或 nginx 更慢，就会复用到一条正在关闭的连接，"
        "nginx 回 502（upstream prematurely closed）。"
    )


def test_PG侧的max_connections与仓库声明一致():
    """``deploy/tuning.md`` 里 ALTER SYSTEM 写的数，必须与 ``config.py`` 一致。

    **这条防的是「两边各说各话」**。2026-11-08 的缺口正是这么来的：
    tuning.md 说「与 config.py 的默认值精确对齐」，而对齐的那个算式本身
    漏了超级用户预留。现在两边各有一份声明，测试逼它们对上 ——
    否则上面两条算的连接预算，算的不是生产上真正生效的那个 ``max_connections``。
    """
    found = re.findall(r"ALTER SYSTEM SET max_connections\s*=\s*'(\d+)'", _tuning_md())
    assert found, "deploy/tuning.md 里找不到 ALTER SYSTEM SET max_connections"
    for value in found:
        assert int(value) == _default("db_max_connections"), (
            f"deploy/tuning.md 里写的 max_connections={value}，"
            f"而 config.py 的 db_max_connections={_default('db_max_connections')}。"
        )

