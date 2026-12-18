"""大结果的短期文件：返回体只留预览，完整 JSON 放到一条短期链接里。

**为什么要有这一层。**
一页 ``search_vouchers``（200 张凭证、每张带分录）就有几百 KB JSON。这条
响应得在一条 HTTP 流里完整走完 —— 客户端超时、网关掐连接、agent 解析到一半
崩，**agent 手里什么都不剩**。把内联响应压到几十 KB，整条链路才稳；完整数据
放在一个短期有效的链接里，需要时再取。

**链接即凭据。**
文件名是 32 字符随机串（``secrets.token_urlsafe(24)``）。它**不绑定登录**
—— 要能被用户直接在浏览器里打开。所以它等同一次性口令：过期即删，下载口
回 ``no-store`` 与 ``Referrer-Policy: no-referrer``，不让它经缓存或 Referer
扩散。

**为什么链接基址优先取配置、而不是请求的 Host。**
Host 头是客户端给的。拿它拼给用户点的链接，等于让调用方决定链接指向哪。
生产与 ``MCP_REVIEW_BASE_URL`` 同一套：先看配置；留空时才退回请求，
并告警一次（本机直连与内网部署靠这条兜底）。

退回请求时**只取 ``scheme://host``**，不取 ``request.base_url`` 的路径部分
—— 那段路径带着 MCP 适配器剥掉的 "/api"，再拼 ``ARTIFACT_URL_PATH``
就会变成 "/api/api/mcp/artifacts/…"（404）。见 ``_link_base``。
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from pydantic import BaseModel

from app.core.config import settings

from app.mcp.schemas import ArtifactCut, ArtifactFile

log = logging.getLogger("cwq")

#: 下载口路径。**必须在 /api/ 下**（见 ``app/main.py::_mount_mcp`` 的说明）。
ARTIFACT_URL_PATH = "/api/mcp/artifacts"

#: 文件名（= 链接里的那段）的形状。校验它，路径参数就进不了目录遍历。
ID_RE = re.compile(r"^[A-Za-z0-9_-]{32}$")

#: 出参里的列表路径：``items`` / ``items[0].entries`` / ``items[0].entries[1]``。
#: 拆成「字段名」与「下标」两种记号，用来判断某条路径当前还指不指向
#: 返回体里的东西（见 ``maybe_spill`` 里的 ``_resolve`` / ``_is_live``）。
_PATH_TOKEN = re.compile(r"([^.\[\]]+)|\[(\d+)\]")

_cfg_warned = False
_CREATED_DIRS: set[str] = set()
_LAST_PURGE_AT: dict[str, float] = {}
_PURGE_INTERVAL_SECONDS = 60.0
_MAX_ARTIFACT_FILES = 500


def _dir() -> Path:
    raw = str(settings.mcp_artifact_dir)
    path = Path(raw)
    if raw not in _CREATED_DIRS or not path.exists():
        path.mkdir(parents=True, exist_ok=True)
        _CREATED_DIRS.add(raw)
    return path


def _ttl() -> int:
    return max(0, int(settings.mcp_artifact_ttl_seconds or 0))


def is_trusted_base(base: str) -> bool:
    """只认 HTTPS，或本机明文 HTTP（与审核链接同一条判据）。

    **公开出来**，是因为「站点根地址」这件事有三处要用：审核链接、
    MCP 大结果链接、以及管理面拼给手机的 MCP 接入地址。第三处最要紧 ——
    那段地址里带着**永不过期的明文令牌**，基址不可信等于把令牌发到
    别人家的地址上。

    判主机用 ``urlsplit`` 而不是前缀匹配 —— 前缀匹配会把
    ``http://localhost.evil.com`` 当成本机放过去。

    **它只验协议与「是不是本机」，不验主机名是不是本站** ——
    ``https://任意主机/`` 都算过。所以它只配用来校验**运维自己写的配置值**；
    拿它去校验**请求里来的**地址等于没设防（伪造 ``Host`` 头就绕过了）。
    管理面拼手机接入地址那处因此**只认配置**，不拿请求的 base_url 兜底。
    """
    parts = urlsplit(base)
    host = (parts.hostname or "").lower()
    return bool(host) and (parts.scheme == "https"
                           or (parts.scheme == "http"
                               and host in ("localhost", "127.0.0.1")))


def _link_base(ctx) -> str:
    """链接基址：优先配置，其次请求。

    **拿请求兜底时不能用 ``request.base_url`` 的路径部分。** MCP 端点的
    ASGI 适配器（``app/mcp/asgi.py`` 的 ``McpPathAdapter``）把 "/api" 写进
    了 ``scope["root_path"]``，而 Starlette 的 ``base_url`` 正是拿
    ``root_path`` 当地基 —— 于是它带着这段**被剥掉**的前缀。再拼上
    ``ARTIFACT_URL_PATH``（本身已经含 "/api"）就会得到
    ``/api/api/mcp/artifacts/…``，那个地址 **404**。

    所以这里只取 ``scheme://host``，再补上**外层**根路径（部署在子路径下
    时才有，例如 "/fin"）。
    """
    global _cfg_warned
    base = (settings.mcp_review_base_url or "").strip().rstrip("/")
    if base:
        return base if is_trusted_base(base) else ""
    try:
        request = ctx.request_context.request if ctx is not None else None
    except Exception:  # pragma: no cover - 测试里的 scope 未必带 server
        return ""
    if request is None:
        return ""
    try:
        url = request.base_url
        base = f"{url.scheme}://{url.netloc}"
    except Exception:  # pragma: no cover - scope 未必带 host
        return ""
    scope = getattr(request, "scope", None) or {}
    prefix = str(scope.get("mcp_app_root_path") or "").rstrip("/")
    base = base + prefix
    if not is_trusted_base(base):
        return ""
    if not _cfg_warned:
        _cfg_warned = True
        log.warning("MCP 大结果链接的基址取自请求的 Host（%s）："
                    "生产请配置 MCP_REVIEW_BASE_URL", base)
    return base


def _purge_expired(directory: Path, *, force: bool = False) -> None:
    """按节流间隔清理过期文件，并在文件总数超出上限时淘汰最旧的文件。"""
    now = time.time()
    key = str(directory)
    if not force and (now - _LAST_PURGE_AT.get(key, 0.0)) < _PURGE_INTERVAL_SECONDS:
        return
    _LAST_PURGE_AT[key] = now
    deadline = now - _ttl()
    live: list[tuple[float, Path]] = []
    for path in directory.glob("*.json"):
        if path.name.endswith(".meta.json"):
            continue
        try:
            mtime = path.stat().st_mtime
            if mtime < deadline:
                path.unlink()
                _meta_path_of(path).unlink(missing_ok=True)
            else:
                live.append((mtime, path))
        except OSError:  # pragma: no cover - 并发删/权限问题不该拖着调用失败
            continue
    if len(live) > _MAX_ARTIFACT_FILES:
        live.sort(key=lambda item: item[0])
        for _mtime, old_path in live[:len(live) - _MAX_ARTIFACT_FILES]:
            try:
                old_path.unlink()
                _meta_path_of(old_path).unlink(missing_ok=True)
            except OSError:  # pragma: no cover
                continue


def _meta_path_of(data_path: Path) -> Path:
    return data_path.with_suffix(".meta.json")


def _owner_user_id_from_ctx(ctx) -> Optional[int]:
    if ctx is not None:
        try:
            from app.mcp.asgi import PRINCIPAL_KEY
            request = ctx.request_context.request
            state = (getattr(request, "scope", None) or {}).get("state") or {}
            principal = state.get(PRINCIPAL_KEY)
            uid = getattr(principal, "user_id", None)
            if uid is not None:
                return int(uid)
        except Exception:
            pass
    try:
        from app.mcp.asgi import current_request_capability
        cap = current_request_capability()
        principal = cap.get("principal") if isinstance(cap, dict) else None
        uid = getattr(principal, "user_id", None)
        return int(uid) if uid is not None else None
    except Exception:
        return None


#: 属于结构表头/成员元数据/跨账套定位概览的模型列表字段 —— 截断预览时必须保留完整，
#: 否则预览行里的 col_no / 成员归属 / 跨账套分布会失去对照表。
_NON_CUTTABLE_FIELDS = frozenset({"columns", "cols", "members", "book_hits", "touched_subjects"})


#: 支持截断预览的列式压缩块字段名（compress="columns" / "full" 产出的 dict 块）。
_COLUMNAR_FIELDS = frozenset({"rows_compressed", "period_rows_compressed", "periods_compressed"})


def _columnar_row_count(block: object) -> int:
    """判断一个对象是否是可截断的列式压缩块；是则返回行数，否则返回 0。"""
    if not isinstance(block, dict):
        return 0
    rows = block.get("rows")
    counts = block.get("counts")
    if not isinstance(rows, dict) or not isinstance(counts, dict):
        return 0
    try:
        n = int(counts.get("row_count") or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return n if n > 0 else 0


def _cut_candidates(model, path=""):
    """模型树里可以截成预览的列表与列式压缩块：顶层与嵌套都收。

    只认模型行（``list[str]`` 的 notes 不动）和列式压缩块，保留表头与成员元数据。
    路径用于说明「凭证没删，是它的 entries 被截了」。
    """
    found = []
    for name in type(model).model_fields:
        if name in _NON_CUTTABLE_FIELDS or name == "artifact":
            continue
        value = getattr(model, name, None)
        field_path = f"{path}.{name}" if path else name
        if isinstance(value, BaseModel):
            found.extend(_cut_candidates(value, field_path))
        elif isinstance(value, list) and value and isinstance(value[0], BaseModel):
            found.append((model, name, field_path, "list"))
            for index, item in enumerate(value):
                found.extend(_cut_candidates(item, f"{field_path}[{index}]"))
        elif name in _COLUMNAR_FIELDS and _columnar_row_count(value) > 0:
            found.append((model, name, field_path, "columnar"))
    return found


def _size(payload: str) -> int:
    return len(payload.encode("utf-8"))


def _wire_size(
    model: BaseModel,
    raw_json: Optional[str] = None,
    raw_dict: Optional[dict] = None,
    tool_name: Optional[str] = None,
    measuring: bool = False,
) -> tuple[int, Optional[str]]:
    """估算实际发往客户端的内联字节数，并在紧凑模式下顺手返回已渲染文本。

    * ``compact`` + ``omit_structured=True``（默认）：线上只发紧凑文本，按紧凑文本字节数判阈值；
    * ``compact`` + ``omit_structured=False``：线上同时发紧凑文本与 ``structuredContent`` JSON，
      两者字节数相加守预算，避免合并回包突破阈值；
    * ``json``：按原始 JSON 字节数守预算。
    """
    if getattr(settings, "mcp_response_format", "compact") == "compact":
        from app.mcp.compact import render_compact

        data = raw_dict if raw_dict is not None else model.model_dump(mode="json")
        compact_text = render_compact(data, tool_name=tool_name, check_notes=not measuring)
        compact_size = _size(compact_text)
        if bool(getattr(settings, "mcp_compact_omit_structured", True)):
            return compact_size, compact_text
        raw = raw_json if raw_json is not None else json.dumps(data, ensure_ascii=False)
        return _size(raw) + compact_size, compact_text
    raw = raw_json if raw_json is not None else model.model_dump_json()
    return _size(raw), None


#: 比对截断时不看的顶层键：信封与导航，不是数据。
_CUT_SKIP_KEYS = frozenset({"notes", "artifact", "next", "paging", "subject_paths"})


def compact_list_cuts(full, preview, path: str = "") -> list[tuple[str, int, int]]:
    """完整紧凑文档与内联紧凑文档之间，哪些「行列表」被截短了。

    只比**元素是对象**的列表（数据行），按下标对齐往下递归（预览总是保留前缀），
    返回 ``[(路径, 内联条数, 总条数)]``，路径与紧凑输出一致：``rows``、
    ``rows[0].entries``。预览里整块被省略的列表按内联 0 条算。
    """
    out: list[tuple[str, int, int]] = []
    if not isinstance(full, dict):
        return out
    preview = preview if isinstance(preview, dict) else {}
    for key, fv in full.items():
        if not path and key in _CUT_SKIP_KEYS:
            continue
        sub_path = f"{path}.{key}" if path else key
        pv = preview.get(key)
        if isinstance(fv, list):
            if not fv or not all(isinstance(x, dict) for x in fv):
                continue
            pl = pv if isinstance(pv, list) else []
            if len(pl) < len(fv):
                out.append((sub_path, len(pl), len(fv)))
            for index, (fi, pi) in enumerate(zip(fv, pl)):
                out.extend(compact_list_cuts(fi, pi, f"{sub_path}[{index}]"))
        elif isinstance(fv, dict):
            out.extend(compact_list_cuts(fv, pv, sub_path))
    return out


def _set_returned_fields(row: BaseModel) -> None:
    fields = type(row).model_fields
    if "entries_returned" in fields:
        row.entries_returned = len(row.entries)
    if "entries_complete" in fields:
        row.entries_complete = row.entries_returned >= row.entry_count


def maybe_spill(result, *, ctx=None, tool_name: Optional[str] = None):
    """返回体过大时落文件、留预览。**拿不准就原样返回**（数据优先）。

    ``settings.mcp_artifact_threshold_bytes`` <= 0 时整个功能关闭。
    """
    threshold = int(settings.mcp_artifact_threshold_bytes or 0)
    if threshold <= 0 or not isinstance(result, BaseModel):
        return result
    if "artifact" not in type(result).model_fields:
        return result

    keep = max(0, int(settings.mcp_artifact_preview_rows or 0))
    candidates = _cut_candidates(result)
    if not candidates:
        return result

    is_compact = getattr(settings, "mcp_response_format", "compact") == "compact"
    full_compact: Optional[dict] = None
    if is_compact:
        raw_dict = result.model_dump(mode="json")
        size, compact_text = _wire_size(result, raw_dict=raw_dict, tool_name=tool_name)
        if size <= threshold:
            if compact_text is not None:
                from app.mcp.compact import store_prerendered_compact
                store_prerendered_compact(compact_text)
            return result
        # **文件里放的是与内联同一套词汇的紧凑 JSON**：agent 内联看到的是
        # ``rows[].vn``，``read_artifact`` 读回来的也得是 ``rows[].vn`` ——
        # 从前文件里是出参模型的 ``items[].voucher_no``，续读时字段名全对不上。
        payload = compact_text if compact_text is not None else json.dumps(
            raw_dict, ensure_ascii=False, separators=(",", ":"))
        try:
            full_compact = json.loads(payload)
        except ValueError:  # pragma: no cover - 渲染器只产出 JSON
            full_compact = None
    else:
        payload = result.model_dump_json()
        size, compact_text = _wire_size(result, raw_json=payload)
        if size <= threshold:
            return result
    full_json_bytes = _size(payload)

    base = _link_base(ctx)
    if not base:
        log.warning("MCP 返回体 %d 字节且没有可信的站点基址，"
                    "本次不生成文件链接（保持内联返回）", size)
        if compact_text is not None:
            from app.mcp.compact import store_prerendered_compact
            store_prerendered_compact(compact_text)
        return result

    directory = _dir()
    _purge_expired(directory)
    artifact_id = secrets.token_urlsafe(24)
    path = directory / f"{artifact_id}.json"
    tmp_path = directory / f".{artifact_id}.{os.getpid()}.tmp"
    try:
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, path)
        mtime = path.stat().st_mtime
        owner_uid = _owner_user_id_from_ctx(ctx)
        if owner_uid is not None:
            meta_tmp = directory / f".{artifact_id}.{os.getpid()}.meta.tmp"
            meta_tmp.write_text(
                json.dumps({"owner_user_id": owner_uid}, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(meta_tmp, _meta_path_of(path))
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:  # pragma: no cover
            pass
        raise

    # 确认文件原子落盘且 mtime 读取成功后，再修改内存里的预览列表，避免异常留半截对象。
    expires_at = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(mtime + _ttl()))

    totals = {}
    orig_columnar: dict[str, dict] = {}
    for owner, name, field_path, kind in candidates:
        val = getattr(owner, name)
        if kind == "columnar":
            total_n = _columnar_row_count(val)
            totals[field_path] = (total_n, owner, name, kind)
            orig_columnar[field_path] = dict(val.get("rows") or {})
        else:
            totals[field_path] = (len(val), owner, name, kind)
    kept = {field_path: min(total, keep) for field_path, (total, _o, _n, _k) in totals.items()}

    def apply() -> None:
        """按 ``kept`` 把每组列表/列式压缩块截成预览，并同步行上的完整性字段。"""
        for field_path, (total_n, owner, name, kind) in totals.items():
            k = kept[field_path]
            if kind == "columnar":
                block = getattr(owner, name)
                if isinstance(block, dict):
                    if k <= 0:
                        block["rows"] = {}
                    else:
                        src = orig_columnar[field_path]
                        block["rows"] = {
                            col: (v[:k] if isinstance(v, list) else v)
                            for col, v in src.items()
                        }
                    counts = block.get("counts")
                    if isinstance(counts, dict):
                        counts["row_count"] = k
                        if "check" in counts:
                            counts["check"] = (k == total_n)
            else:
                rows = getattr(owner, name)[:k]
                setattr(owner, name, rows)
                for row in rows:
                    _set_returned_fields(row)
                _set_returned_fields(owner)

    #: **顶层列表**（``items`` / ``rows`` / ``links`` 这类没有 ``[`` 的路径）
    #: 是「这份结果里有哪些行」；嵌套列表（``items[0].entries``）是「这一行
    #: 里有哪些明细」。收敛时**先砍嵌套、最后才动顶层**。
    def _is_nested(field_path: str) -> bool:
        return "[" in field_path

    def _resolve(field_path: str):
        """路径当前指向的对象；不在返回体里了就是 None。

        ``items[0].entries`` → 先取 ``result.items``，再取第 0 行，再取它的
        ``entries``。任何一层取不到（行已被裁掉、列表已空）就是 None。
        """
        node = result
        for name, index in _PATH_TOKEN.findall(field_path):
            if index:
                if not isinstance(node, list) or int(index) >= len(node):
                    return None
                node = node[int(index)]
            else:
                node = getattr(node, name, None)
                if node is None:
                    return None
        return node

    def _is_live(field_path: str) -> bool:
        """这条路径还在返回体里吗。

        **顶层被裁掉的行，它的明细跟着消失。** 砍这种「死路径」一个字节都
        不减 —— 却要占掉一次收敛机会：实测 50 张凭证 × 3 条分录时，64 次
        迭代预算全被这些死路径吃掉，顶层一次都没被裁。

        **这是内联体收不回预算的两个成因之一**（另一个是顶层列表本身被
        钉死成裁不动，见 :data:`_MIN_TOP_ROWS`）。两个都要治：只治一个，
        内联体照样留在预算外（85 703 B，预算 65 536 B）。
        """
        if not _is_nested(field_path):
            return True
        return _resolve(field_path.rsplit(".", 1)[0]) is not None

    def cuts():
        # **只报仍然存在的行的嵌套截断。** 收敛会先砍嵌套再砍顶层：顶层
        # ``items`` 从 8 砍到 2 之后，``items[2].entries`` 这些行已经**不在
        # 返回体里**了，再报「items[2].entries 共 3 条、没有内联」是在描述
        # 一个调用方看不到的东西 —— 报 7 条嵌套截断而实际只有 2 行可见，
        # 会让 agent 以为有 7 行数据没拿到。
        return [
            ArtifactCut(field=field_path, returned=kept[field_path],
                        total=totals[field_path][0])
            for field_path in totals
            if kept[field_path] < totals[field_path][0]
            and _is_live(field_path)
        ]

    #: 顶层至少保留几行。
    #:
    #: **1 行，不是「按预览条数保底」。** 原来的写法是
    #: ``min(keep, max(1, min(各顶层列表的总行数)))`` —— **只有一个顶层
    #: 列表时它恰好等于 ``keep``**，于是 ``kept > min_top`` 永远不成立，
    #: 顶层列表**一行都裁不掉**（凭证检索那种「就一组 items」的形状正是
    #: 如此）。顶层行自己往往就占了大头字节，裁不动顶层就等于内联体再也
    #: 收不回预算里：实测 50 张凭证 × 3 条分录，内联 85 703 B、预算
    #: 65 536 B，而改动前是 43 663 B。
    #:
    #: 预算是硬约束，「留几行看看」是软偏好：真的一行都放不下时，连它
    #: 一起舍掉（note 会说「本次没有内联任何明细」）。
    _MIN_TOP_ROWS = 1

    def trim_largest(cur_size: int) -> bool:
        """按超限比例快速收窄一组，把内联体往预算里收；已经没法再砍时返回 False。

        **顺序：先砍嵌套的明细，最后才动顶层。** 按 ``threshold / cur_size``
        估算缩减比例（与折半取较小值），使超大结果在 2~4 次序列化内收敛，
        避免逐次折半消耗 64 轮全量序列化。
        """
        ratio = max(0.05, min(0.5, (threshold * 0.85) / max(1, cur_size)))
        nested = [path for path in totals
                  if _is_nested(path) and kept[path] and _is_live(path)]
        if nested:
            for path in nested:
                kept[path] = min(kept[path] // 2, int(kept[path] * ratio))
            return True
        top = [(kept[path], path) for path in totals
               if not _is_nested(path) and kept[path] > _MIN_TOP_ROWS]
        if top:
            _count, path = max(top)
            kept[path] = max(_MIN_TOP_ROWS, min(kept[path] // 2, int(kept[path] * ratio)))
            return True
        # 预算优先于预览偏好：宁可一行不留，也要把内联体收进预算里。
        top = [(kept[path], path) for path in totals
               if not _is_nested(path) and kept[path]]
        if top:
            _count, path = max(top)
            kept[path] = kept[path] // 2
            return True
        return False

    result.artifact = ArtifactFile(
        artifact_id=artifact_id,
        url=f"{base}{ARTIFACT_URL_PATH}/{artifact_id}",
        expires_at=expires_at, bytes=full_json_bytes, truncated=[])

    def note_text(current=None) -> str:
        current = cuts() if current is None else current
        cut_text = "、".join(
            (f"{c.field} 共 {c.total} 条、没有内联" if c.returned == 0
             else f"{c.field} 共 {c.total} 条、只内联了前 {c.returned} 条")
            for c in current)
        prefix = ("返回体较大：" + cut_text + "。") if cut_text else "返回体较大："
        return (
            prefix
            + f"完整结果见 artifact.url（{max(1, _ttl() // 60)} 分钟有效）或调 read_artifact({artifact_id!r})。"
            + ("没有内联明细，别转发链接。"
               if not any(kept.values()) else
               "不要把预览当全量，别转发链接。")
        )

    # **按实际序列化字节收敛**：preview_rows 只管「行数」，一行里塞几千条
    # 分录时 20 行仍可能超过阈值；预算连 artifact 与说明一起算。
    result.notes.append("")
    note_index = len(result.notes) - 1
    final_compact: Optional[str] = None
    for _ in range(64):
        apply()
        result.artifact.truncated = cuts()
        result.notes[note_index] = note_text()
        size, final_compact = _wire_size(result, tool_name=tool_name,
                                         measuring=full_compact is not None)
        if size <= threshold or not trim_largest(size):
            break

    # **``paging.returned`` 要说「这次内联了几条」**，不是页长：截成预览之后
    # 两者不再相等，按页长念会让 agent 以为后面还有好几页没取（见 schemas.Paging）。
    paging = getattr(result, "paging", None)
    final_cuts = cuts()
    paging_changed = False
    if paging is not None and final_cuts:
        # **本页被截了** —— 与「有没有下一页」是两件事：`has_more=false` 只说
        # 没有下一页，这一页本身仍可能少了行。agent 只看 has_more 会把「截过」
        # 读成「拿全了」。截了哪个字段都算（不只 items/rows/links）。
        paging.truncated = True
        paging_changed = True
        for cut in final_cuts:
            if cut.field in ("items", "rows", "links"):
                paging.returned = cut.returned
                break

    result.artifact.truncated = final_cuts
    if paging_changed:
        size, final_compact = _wire_size(result, tool_name=tool_name,
                                         measuring=full_compact is not None)
    if full_compact is not None and final_compact is not None:
        # 截断报告改用**紧凑输出里的路径**（``rows`` / ``rows[0].entries``）：
        # 按出参模型算出来的是 ``items``，而 agent 手里根本没有叫 items 的字段。
        # 直接拿「完整紧凑文档」与「内联紧凑文档」逐个列表比长度，不依赖任何
        # 字段名映射表。
        try:
            compact_cuts = [
                ArtifactCut(field=path, returned=kept_n, total=total_n)
                for path, kept_n, total_n in compact_list_cuts(
                    full_compact, json.loads(final_compact))
            ]
        except ValueError:  # pragma: no cover
            compact_cuts = None
        # 比不出来（渲染器把被截的块当成不透明对象原样透出）时，保留按出参模型
        # 算的那份 —— 宁可名字不对齐，也不能报成「什么都没截」。
        if compact_cuts:
            result.artifact.truncated = compact_cuts
            result.notes[note_index] = note_text(compact_cuts)
            size, final_compact = _wire_size(result, tool_name=tool_name)
    if size > threshold:
        result.notes.append(
            f"内联体仍为 {size} 字节，超过预算 {threshold} 字节："
            "固定字段本身已放不下，数据仍以 artifact 为准。")
        final_compact = None
    if final_compact is not None:
        from app.mcp.compact import store_prerendered_compact
        store_prerendered_compact(final_compact)
    log.info("MCP 返回体 %d 字节超阈值，已落文件：%s", size, artifact_id)
    return result


def resolve(artifact_id: str) -> Optional[Path]:
    """链接 → 文件。不存在、形状不对、过期都返回 ``None``。"""
    if not ID_RE.match(artifact_id or ""):
        return None
    path = _dir() / f"{artifact_id}.json"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    if time.time() - mtime > _ttl():
        try:
            path.unlink()
            _meta_path_of(path).unlink(missing_ok=True)
        except OSError:  # pragma: no cover
            pass
        return None
    return path


def _check_artifact_owner(path: Path, owner_user_id: Optional[int]) -> None:
    """校验 MCP 读取产物时的属主权限（按 fail-closed 原则严格校验 meta 侧车）。"""
    from app.mcp.errors import McpForbiddenError

    if owner_user_id is None:
        return
    meta_path = _meta_path_of(path)
    if not meta_path.exists():
        raise McpForbiddenError("大结果文件缺少有效属主元信息，拒绝通过 MCP 读取")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise McpForbiddenError("大结果文件缺少有效属主元信息，拒绝通过 MCP 读取") from exc
    if not isinstance(meta, dict) or meta.get("owner_user_id") is None:
        raise McpForbiddenError("大结果文件缺少有效属主元信息，拒绝通过 MCP 读取")
    expected = meta.get("owner_user_id")
    if (type(expected) is not int or expected < 1
            or type(owner_user_id) is not int or expected != owner_user_id):
        raise McpForbiddenError("无权读取其他账号生成的大结果文件")


def _extract_sliceable_lists(payload: dict) -> dict[str, list[dict]]:
    """从完整落盘 JSON 里提取可切片的列表字段（自动展开列式压缩块）。"""
    from app.mcp.compact import _is_columnar_block, _unpack_columnar_rows

    out: dict[str, list[dict]] = {}
    for key, val in payload.items():
        if key in ("notes", "artifact", "ignored_params", "next"):
            continue
        if isinstance(val, list) and val and isinstance(val[0], dict):
            out[key] = val
        elif key in _COLUMNAR_FIELDS and _is_columnar_block(val):
            base_key = key.removesuffix("_compressed")
            unpacked = _unpack_columnar_rows(val)
            if unpacked and base_key not in out:
                out[base_key] = unpacked
    return out


def read_artifact_raw(artifact_id: str, *, owner_user_id: Optional[int] = None) -> dict:
    """按属主校验读取完整落盘 JSON（供 MCP Resource 与 ``read_artifact`` 共用）。"""
    from app.mcp.errors import McpBadRequest, McpNotFoundError

    raw_id = (artifact_id or "").strip()
    if "/" in raw_id:
        raw_id = raw_id.rstrip("/").rsplit("/", 1)[-1]
    if not ID_RE.match(raw_id):
        raise McpBadRequest("artifact_id 格式无效：请传 artifact.artifact_id 或 artifact.url 末段 32 位随机串")
    path = resolve(raw_id)
    if path is None:
        raise McpNotFoundError("大结果文件不存在或已过期（默认 15 分钟自动清理），请重新执行原查询")
    _check_artifact_owner(path, owner_user_id)
    return json.loads(path.read_text(encoding="utf-8"))


def read_artifact_slice(
    artifact_id: str,
    *,
    owner_user_id: Optional[int] = None,
    field: Optional[str] = None,
    offset: int = 0,
    limit: int = 50,
    keyword: Optional[str] = None,
    fields: Optional[list[str]] = None,
) -> dict:
    """分页、过滤、投影读取已落盘的大结果文件（零数据库查询）。"""
    from app.mcp.errors import McpBadRequest

    raw_id = (artifact_id or "").strip()
    if "/" in raw_id:
        raw_id = raw_id.rstrip("/").rsplit("/", 1)[-1]
    payload = read_artifact_raw(raw_id, owner_user_id=owner_user_id)
    lists = _extract_sliceable_lists(payload)
    available = {k: len(v) for k, v in lists.items()}
    if not available:
        return {
            "artifact_id": raw_id,
            "available_fields": {},
            "field": field or "",
            "keyword": keyword,
            "offset": 0,
            "limit": max(1, min(int(limit or 50), 200)),
            "matched_total": 0,
            "returned": 0,
            "has_more": False,
            "rows": [],
        }

    chosen = (field or "").strip()
    if not chosen:
        for pref in ("items", "rows", "book_rows", "period_rows", "periods", "vouchers", "links", "sources", "results"):
            if pref in lists:
                chosen = pref
                break
        if not chosen:
            chosen = next(iter(lists))
    if chosen not in lists:
        raise McpBadRequest(
            f"大结果文件里没有字段 {chosen!r}；可读字段：{', '.join(f'{k}({n})' for k, n in available.items())}",
            detail={"available_fields": available},
        )

    rows = lists[chosen]
    kw = (keyword or "").strip().casefold()
    if kw:
        tokens = [t for t in kw.split() if t]
        filtered = []
        for row in rows:
            blob = json.dumps(row, ensure_ascii=False, separators=(",", ":")).casefold()
            if all(tok in blob for tok in tokens):
                filtered.append(row)
        rows = filtered

    eff_offset = max(0, int(offset or 0))
    eff_limit = max(1, min(int(limit or 50), 200))
    matched_total = len(rows)
    sliced = rows[eff_offset: eff_offset + eff_limit]

    # 紧凑格式里科目全路径 ``sp`` 只在每个科目**第一次出现**的那行给出；从中间
    # 切一段出来，后面的行就没有路径可看。把这一段用到的路径补在 subject_paths 里。
    subject_paths: dict[str, str] = {}
    if any(isinstance(r, dict) and "sc" in r and "sp" not in r for r in sliced):
        known = {str(r["sc"]): r["sp"] for r in lists[chosen]
                 if isinstance(r, dict) and r.get("sc") is not None and r.get("sp")}
        for r in sliced:
            if isinstance(r, dict) and "sp" not in r and str(r.get("sc")) in known:
                subject_paths[str(r["sc"])] = known[str(r["sc"])]

    if fields:
        want = [str(f).strip() for f in fields if str(f).strip()]
        if want:
            sliced = [{k: r.get(k) for k in want if k in r} for r in sliced]

    return {
        "subject_paths": subject_paths or None,
        "artifact_id": raw_id,
        "available_fields": available,
        "field": chosen,
        "keyword": keyword.strip() if isinstance(keyword, str) and keyword.strip() else None,
        "offset": eff_offset,
        "limit": eff_limit,
        "matched_total": matched_total,
        "returned": len(sliced),
        "has_more": (eff_offset + len(sliced)) < matched_total,
        "rows": sliced,
    }


def link_base(ctx) -> str:
    """对外可访问的站点根地址（优先 ``MCP_REVIEW_BASE_URL``，其次请求基址）。"""
    return _link_base(ctx)


__all__ = [
    "ARTIFACT_URL_PATH", "ID_RE", "is_trusted_base", "link_base", "maybe_spill",
    "read_artifact_raw", "read_artifact_slice", "resolve",
]
