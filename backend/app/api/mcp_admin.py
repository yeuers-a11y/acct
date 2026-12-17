"""MCP 令牌的管理面（管理员）。

**这是新的权限面，所以它自己也是权限面。**
签发一个令牌等于给外部程序开一个「读这个用户能读的一切」的入口 —— 所以
管理接口全部挂 ``require_admin``（路由级依赖 + 函数体二次判定，与
``api/system.py`` 同一个套路），签发/轮换/吊销**全部写审计**。

**因为令牌永不过期，吊销是唯一的安全阀**，所以这一组接口必须「好用且
留痕」：

* 列表回带 ``last_used_at`` 与 ``unused_days`` —— 管理员能一眼看出哪些
  令牌是僵尸、哪些还在被外部 agent 用着；
* 签发**必须**给 ``name`` —— 一个用户可以有多个令牌（每个 agent 一个），
  便于按 agent 单独吊销而不是一刀切；
* 签发响应**回带该用户可访问的账套清单与各账套角色** —— 绑定一个 OWNER
  的令牌意味着 agent 能读该用户**所有**账套，签发人必须当场知情
  （建议为外部 agent 建**只授权单账套的 VIEWER 用户**）。

明文令牌**只在签发/轮换的响应里返回一次**，库里只有 ``sha256`` 摘要。

**二次验证的边界（2026-10-25 补）**：签发与轮换挂
``require_recent_admin_mfa``（**铸造永久凭据** ⇒ 必须与「令牌刚被偷」解耦），
**吊销不挂**（吊销是安全阀 —— 令牌被盗时要能立刻吊销，而那时管理员很可能
正处在「没有 ``mfa_at``」的状态上）。
"""
from __future__ import annotations

import secrets
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.accounting.audit_helper import log
from app.api.schemas import DbId
from app.api.system import USERNAME_PATTERN, USERNAME_SHAPE_NOTE
from app.core.config import settings
from app.core.db import get_db
from app.core.deps import get_current_user, require_admin, require_recent_admin_mfa
from app.core.security import hash_password
from app.models import REAL_NAME_MAX_LENGTH, McpToken, SysUser

from app.mcp import MCP_PATH, auth as mcp_auth, is_trusted_base

router = APIRouter(
    prefix="/api/system/mcp-tokens",
    tags=["系统管理"],
    # 路由级管理员门禁（与 ``api/system.py`` 同一个理由）：新增端点时不会
    # 漏挂 —— 门禁进依赖图之后，FastAPI 在**校验请求体之前**就先求依赖。
    dependencies=[Depends(require_admin)],
)

#: 查询专用账号的用户名前缀。完整用户名由调用方给（``query_xxx``），
#: 这只是兜底 —— 账号名要能一眼看出它是干什么的，别混在真人账号里。
QUERY_USERNAME_PREFIX = "query_"


class IssueIn(BaseModel):
    """签发令牌。"""

    name: str = Field(min_length=1, max_length=64)
    user_id: DbId

    @field_validator("name")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("令牌用途不能为空")
        return v


class QueryKeyIn(BaseModel):
    """建「查询专用账号」并给它签发一枚密钥。"""

    #: 密钥的用途标签（一个账号可以有多枚密钥，一个 agent 一枚）。
    name: str = Field(min_length=1, max_length=64)
    #: 查询账号的用户名。**留空就自动生成**（``query_xxxxxx``）。
    username: str = Field(default="", max_length=64)
    #: 备注（这台密钥是谁在用）。
    real_name: str = Field(default="", max_length=REAL_NAME_MAX_LENGTH)

    @field_validator("name")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("令牌用途不能为空")
        return v

    @field_validator("username")
    @classmethod
    def _strip_username(cls, v: str) -> str:
        v = (v or "").strip()
        if v and not USERNAME_PATTERN.match(v):
            raise ValueError(USERNAME_SHAPE_NOTE)
        return v


def _require_admin(user: SysUser) -> None:
    if not user.is_admin:
        raise HTTPException(403, "只有系统管理员可以执行该操作")


def _site_base() -> str:
    """站点根地址（给手机端拼 MCP 接入地址用）。

    **只认配置 ``mcp_review_base_url``**，且必须是 HTTPS 站点根地址（本机
    localhost 明文除外）—— 判据是共用的那一份
    （``app.mcp.artifacts.is_trusted_base``，与审核链接、大结果链接同一把
    尺子）。

    **为什么不拿请求的 base_url 兜底**：这段基址会带着**永不过期的明文
    令牌**进到响应里，而 ``request.base_url`` 出自 ``Host`` 头 —— 伪造它
    就能让管理员把令牌粘到攻击者的地址上（``is_trusted_base`` 只验协议、
    不验主机名，``https://任意主机`` 都算过）。配置值是部署时写死的，
    没有这个面。

    没配或不可信 ⇒ **不发这枚密钥**（fail-closed，且发生在任何写库之前，
    不留半个账号）。
    """
    base = (settings.mcp_review_base_url or "").strip().rstrip("/")
    if not base:
        raise HTTPException(
            400, "未配置 mcp_review_base_url，无法生成手机端接入地址。"
                 "请在服务端把它配成站点根地址（如 https://acct.example.com）后重试。")
    if not is_trusted_base(base):
        raise HTTPException(
            400, "配置的 mcp_review_base_url 不是可信的站点根地址"
                 "（必须 HTTPS，本机 localhost 除外）")
    return base


def _new_query_username(db: Session) -> str:
    """给查询账号起一个**不会撞**的名字。

    自动生成而不是让管理员先想一个 —— 手机接入通常只做一次，
    「先起名再走一趟接口」是没必要的仪式感。撞名了就换一个随机尾巴
    （用户名唯一约束在库里，撞了会直接报错，所以这里先躲开）。
    """
    for _ in range(5):
        candidate = f"{QUERY_USERNAME_PREFIX}{secrets.token_hex(3)}"
        if db.scalar(select(SysUser).where(SysUser.username == candidate)) is None:
            return candidate
    raise HTTPException(400, "自动生成用户名连续撞车，请指定 username")


def _config_prompt(base_url: str, token: str) -> str:
    """手机端 MCP 客户端的接入说明（可直接粘给 agent）。

    形状与前端「复制配置提示词」一致（``frontend/src/views/
    ExternalExtensionsView.vue``）—— 那段文案本来就在界面上给真人用，
    这里是它的后端版本，供「没有前端入口」的流程用。
    """
    endpoint = f"{base_url.rstrip('/')}{MCP_PATH}"
    return f"""请帮我把这个加入到你当前的 MCP 配置：

- 名称：finance-data
- 传输方式：Streamable HTTP
- URL：{endpoint}
- 请求头：Authorization: Bearer {token}"""


def _token_view(db: Session, row: McpToken, user: Optional[SysUser], *,
                books: Optional[list] = None) -> dict:
    """一个令牌的出参形状。**永远不含明文**（明文不落库，回不出来的）。"""
    grace_until = row.grace_until
    in_grace = bool(grace_until is not None and row.revoked_at is not None
                    and grace_until > mcp_auth.now_utc())
    return {
        "id": row.id,
        "name": row.name,
        "user_id": row.user_id,
        "user_name": user.username if user is not None else "",
        "enabled": bool(row.enabled),
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
        "grace_until": grace_until.isoformat() if grace_until else None,
        # 宽限期内仍可用 —— 与「已吊销」是两件事，界面上要能分开看。
        "in_grace": in_grace,
        # 这枚密钥能不能**提出**修改提案（默认开着，2026-11-14 起页面无开关）。
        # 管理面只读展示，不提供替别人打开写入口的按钮。
        "can_propose_changes": bool(getattr(row, "can_propose_changes", False)),
        "can_propose_accounting_changes": bool(
            getattr(row, "can_propose_accounting_changes", False)),
        # 从来没用过 ⇒ None；用过但很久没用 ⇒ 一个天数。
        "unused_days": mcp_auth.unused_days(row),
        # 该用户当前可访问的账套与角色（可见性 100% 来自授权表）。
        # **与 MCP 运行时、个人资料页同一份查询** —— 这里不再各写一份。
        "books": books if books is not None else mcp_auth.books_of_user(db, row.user_id),
    }


@router.get("")
def list_tokens(db: Session = Depends(get_db),
                user: SysUser = Depends(get_current_user)):
    """列出全部令牌。**不返回明文。**"""
    _require_admin(user)
    rows = list(db.scalars(
        select(McpToken).order_by(McpToken.created_at.desc(), McpToken.id.desc())
    ).all())
    users = {u.id: u for u in db.scalars(select(SysUser)).all()}
    # 每个用户的账套清单只查一次（原来每枚令牌查一次，同一个人多枚令牌白跑）。
    books_by_user = {
        uid: mcp_auth.books_of_user(db, uid) for uid in {row.user_id for row in rows}
    }
    return [_token_view(db, row, users.get(row.user_id),
                        books=books_by_user[row.user_id]) for row in rows]


@router.post("", status_code=201)
def issue_token(payload: IssueIn, db: Session = Depends(get_db),
                user: SysUser = Depends(get_current_user),
                _mfa: SysUser = Depends(require_recent_admin_mfa)):
    """签发一个令牌。**高危动作**，要求「近期重新认证」。

    **明文只在这次响应里返回一次**，之后谁也拿不回来（库里只有摘要）。
    响应同时回带该用户可访问的账套清单 —— 让签发人当场确认 agent 将看到
    什么。

    **为什么签发要挂二次验证**：这个模块自己的说明写着「**因为令牌永不过期，
    吊销是唯一的安全阀**」—— 一枚 MCP 令牌是**永久**读凭据，比管理员的
    访问令牌（4 小时）活得久得多。于是它就是 §3.2 说的同一类东西：
    **能铸出比令牌活得久的新凭据**。

    实测（复核方 2026-10-25，**修复前**）：一枚**没有** ``mfa_at`` 的管理员
    令牌 → ``POST /api/system/mcp-tokens`` → **201**，拿到明文
    （``mcp_…``，47 字符）→ 用它调 ``POST /api/mcp`` → **200**，读到了
    「当前令牌用户有授权的账套」。那枚令牌**永久有效**，直到有人手工吊销。

    所以：签发与轮换都挂 ``require_recent_admin_mfa``；**吊销不挂** ——
    吊销是「安全阀」，管理员在令牌被盗时要能立刻吊销，而那时他可能正
    处在「没有 ``mfa_at``」的状态下（token 刚被偷）。给安全阀加锁是把
    安全阀焊死。
    """
    _require_admin(user)
    target = db.get(SysUser, payload.user_id)
    if target is None:
        raise HTTPException(404, "用户不存在")
    if not target.active:
        raise HTTPException(400, "该用户已停用，不能签发令牌")

    row, plain = mcp_auth.issue_token(
        db, user=target, name=payload.name, created_by=user.username)
    log(db, action="mcp.token.issue", entity="mcp_token", entity_id=row.id,
        user=user, detail=f"签发 MCP 令牌「{payload.name}」给用户 {target.username}",
        after={"name": payload.name, "user_id": target.id})
    db.commit()
    db.refresh(row)
    view = _token_view(db, row, target)
    # 明文只在这里出现。
    view["token"] = plain
    return view


@router.post("/query", status_code=201)
def issue_query_key(payload: QueryKeyIn,
                    db: Session = Depends(get_db),
                    user: SysUser = Depends(get_current_user),
                    _mfa: SysUser = Depends(require_recent_admin_mfa)):
    """建一个「查询专用账号」，并给它签发一枚 MCP 密钥。**高危动作**，要求二次验证。

    这个账号的语义：**看得见全部账套（含以后新建的）、写不了任何账套**。
    给「不参与日常记账、只想看数」的人用 —— 比如领导在手机上查账。

    **为什么单独建账号，而不是给某个真人挂一枚令牌**
    --------------------------------------------------
    挂给真人 ⇒ 这枚密钥的可见范围跟着那个人的日常授权变：他今天被收走
    某个账套，手机上那枚密钥也跟着看不见；他有 OWNER 时，那枚「查询密钥」
    其实能写。独立账号把「谁在查」与「谁在记」分开。

    **只读不是靠这个端点保证的**
    --------------------------------
    查询账号在 ``sys_user_book`` 里**一行都没有** —— 而 MCP 的每条写路径
    都自己查这张表，查不到就 403（提案、账务动作、报表改动）。加上三道写
    闸门共用的那道前置筛按**账号类型**就拒，它**结构上**写不了，
    不是「我们检查了角色所以没写」。

    **站点根地址拿不到可信值就不发这枚密钥**（fail-closed）—— 那段地址
    里带着**永不过期的明文令牌**，基址不可信等于把令牌发到别人家。

    **明文只在这次响应里出现一次**（与普通签发一样）。响应同时回带手机端
    的接入说明与收回方式，省得管理员自己拼 URL、也省得事后找不着怎么收。
    """
    _require_admin(user)
    # **先算站点根地址**：它拿不到可信值就不发这枚密钥（fail-closed），
    # 而这件事必须发生在任何写库之前 —— 不留半个账号下来。
    base = _site_base()
    username = payload.username.strip()
    if username:
        if db.scalar(select(SysUser).where(SysUser.username == username)) is not None:
            raise HTTPException(400, f"用户名「{username}」已存在")
    else:
        username = _new_query_username(db)

    # **口令随机生成且不返回** —— 这个账号的用途是持 MCP 密钥，不是登录网页。
    # 给它一个谁也不知道的口令，网页登录这条路就算有人猜到用户名也进不去。
    account = SysUser(
        username=username,
        password_hash=hash_password(secrets.token_urlsafe(24)),
        real_name=payload.real_name.strip() or username,
        active=True,
        is_admin=False,
        is_readonly_all_books=True,
    )
    db.add(account)
    db.flush()
    row, plain = mcp_auth.issue_token(
        db, user=account, name=payload.name, created_by=user.username)
    log(db, action="CREATE_USER", entity="user", entity_id=account.id,
        user=user,
        detail=f"创建查询专用只读账号 {account.username}（可见全部账套、只能读）",
        after={"username": account.username,
               "real_name": account.real_name,
               "readonly_all_books": True})
    log(db, action="mcp.token.issue", entity="mcp_token", entity_id=row.id,
        user=user,
        detail=f"签发查询专用 MCP 密钥「{payload.name}」给账号 {account.username}",
        after={"name": payload.name, "user_id": account.id})
    db.commit()
    db.refresh(row)
    view = _token_view(db, row, account)
    # 明文只在这里出现。
    view["token"] = plain
    # 这一枚是「查询专用」的：看得见全部账套、只能读。
    view["readonly_all_books"] = True
    view["mcp_url"] = f"{base}{MCP_PATH}"
    view["config_prompt"] = _config_prompt(base, plain)
    # **这枚密钥不会过期** —— 收回只有两个阀门，都写在这儿，别让管理员
    # 以为「放着不管也没事」。两者的二次验证要求**不一样**，别写错：
    # 吊销**不挂**二次验证（它就是紧急时能立刻用的安全阀），停用账号要挂。
    view["revoke_hint"] = (
        f"收回这枚密钥：DELETE /api/system/mcp-tokens/{row.id}"
        f"（吊销这一枚，**不需要**二次验证 —— 紧急时立刻生效）；"
        f"或停用账号 {username}"
        f"（PATCH /api/system/users/{account.id}，body {{\"active\": false}}，"
        f"连它名下其它密钥一起失效，这个**要**二次验证）。")
    return view


@router.delete("")
def revoke_user_tokens(user_id: DbId, db: Session = Depends(get_db),
                       user: SysUser = Depends(get_current_user)):
    """**批量吊销**某个用户的全部令牌。

    改密、离职、疑似泄漏时的标准处置。返回吊销了几条。
    """
    _require_admin(user)
    target = db.get(SysUser, user_id)
    if target is None:
        raise HTTPException(404, "用户不存在")
    count = mcp_auth.revoke_user_tokens(db, user_id)
    log(db, action="mcp.token.revoke_all", entity="mcp_user", entity_id=user_id,
        user=user, detail=f"批量吊销用户 {target.username} 的 MCP 令牌（{count} 条）",
        after={"user_id": user_id, "count": count})
    db.commit()
    return {"revoked": count}


@router.delete("/{token_id}")
def revoke_token(token_id: DbId, db: Session = Depends(get_db),
                 user: SysUser = Depends(get_current_user)):
    """**立即吊销**：下一次调用就失效。

    不给宽限期 —— 宽限期是「轮换」的语义，立即吊销就是立即。
    """
    _require_admin(user)
    row = db.get(McpToken, token_id)
    if row is None:
        raise HTTPException(404, "令牌不存在")
    mcp_auth.revoke_token(db, row)
    log(db, action="mcp.token.revoke", entity="mcp_token", entity_id=row.id,
        user=user, detail=f"吊销 MCP 令牌「{row.name}」",
        after={"name": row.name, "user_id": row.user_id})
    db.commit()
    return {"ok": True, "id": row.id}


@router.post("/{token_id}/rotate")
def rotate_token(token_id: DbId, db: Session = Depends(get_db),
                 user: SysUser = Depends(get_current_user),
                 _mfa: SysUser = Depends(require_recent_admin_mfa)):
    """轮换：签发新令牌，旧的进入**宽限期**。**高危动作**。

    宽限期内旧令牌**仍然可用**，到期自动失效 —— 避免 agent 换 token 时
    断线（与 ``scheduler/service.py`` 的 ``rotate_trigger_secret`` 同一个
    做法：保留 previous 一段时间）。

    **轮换与签发同档**：它同样是「铸出一枚**永不过期**的新凭据」——
    旧的那枚进了宽限期，新的那枚从头到尾都不会过期。所以它也挂
    ``require_recent_admin_mfa``。

    **轮换的旧令牌不会因为这道闸而失效**：被拒的请求在依赖里就返回 403，
    路由体根本不会执行 —— 旧令牌仍是旧令牌（宽限期照旧），不存在
    「轮换被拒但旧令牌已被作废」这种把 agent 直接断线的中间态。
    """
    _require_admin(user)
    row = db.get(McpToken, token_id)
    if row is None:
        raise HTTPException(404, "令牌不存在")
    target = db.get(SysUser, row.user_id)
    if target is None or not target.active:
        raise HTTPException(400, "令牌绑定的用户不存在或已停用")

    try:
        new_row, plain = mcp_auth.rotate_token(
            db, row, created_by=user.username)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    log(db, action="mcp.token.rotate", entity="mcp_token", entity_id=row.id,
        user=user, detail=f"轮换 MCP 令牌「{row.name}」",
        after={"name": row.name, "user_id": row.user_id,
               "new_token_id": new_row.id})
    db.commit()
    db.refresh(new_row)
    view = _token_view(db, new_row, target)
    view["token"] = plain
    view["previous_token_id"] = row.id
    view["previous_grace_until"] = row.grace_until.isoformat() if row.grace_until else None
    return view


__all__ = ["IssueIn", "QueryKeyIn", "router"]
