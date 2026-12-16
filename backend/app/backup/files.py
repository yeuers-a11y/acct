"""原件（发票 PDF、对账单原件）的备份 —— 内容寻址的原件池。

**这份模块补的是什么洞。**
备份快照（:mod:`app.backup.export`）只带数据库表。发票 PDF 与对账单原件躺在
``data/invoices``、``data/statements`` 里 —— **磁盘坏了它们就没了**。而发票
原件是「这笔业务真的发生过」的唯一证据，对账单原件是「这笔钱为什么这么记」
的唯一依据：解析器会改、别名表会补、格式画像会更新，没有原件就没有重来的
余地。

**为什么不能把它们塞进快照 JSON。**
快照是流式写出的 gzip JSON，设计意图是「内存与账套大小无关」。把原件 base64
进去，体积要多 33%（gzip 对 base64 几乎压不动），而恢复那边
:func:`app.backup.export.read_snapshot` 本来就是一次 ``json.load``。

**为什么不是「每份备份打一个 tar」。**
那样最省事，但**同一批原件会被反复上传**：``data/statements/shared/`` 里现在
有一万多个文件、137 MB，一天一份备份就是每天 137 MB，OSS 额度几周就满。
（用户 2026-11-11：「发票和对账单做增量备份，不要重复备份，以免备份文件快速
占用 oss 空间额度」。）

**于是原件按内容寻址存在一个池子里。**
键 = ``{prefix}/blobs/{sha256 前两位}/{sha256}``。同一份内容（哪怕它属于不同
账套、不同批次）**一辈子只占一份空间**；每份快照只带一张清单（相对路径 →
sha256），原件本身只在第一次出现时上传。

**池子不参与分档清理。**
:mod:`app.backup.retention` 只列 ``{prefix}/{tier}/`` 下的对象，池子在
``{prefix}/blobs/`` —— 结构上就删不到。这是对的：blob 是所有备份**共用**的，
删掉一个就会让还在保留期内的备份恢复不出原件。代价是原件被删之后池子里会
留下孤儿 —— 那是「按当前库里的引用清一次」的事，属于另一件事。
"""
from __future__ import annotations

import codecs
import gzip
import hashlib
import json
import logging
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.backup import export as export_mod
from app.backup import oss_client
from app.core.durable_files import replace_durable

logger = logging.getLogger(__name__)

#: 原件池在 prefix 下的目录名。**不在任何 tier 目录里** —— tier 目录是
#: 「一份备份的产物」，按档位清理；池子是所有备份共用的，删不得。
BLOB_DIR = "blobs"

#: 清单在快照 header 里的段名。导出侧只认这一个键。
FILES_HEADER_KEY = "files"

#: 清单格式版本。清单是纯数据（路径 → sha256），加字段时升版本。
MANIFEST_VERSION = 1

#: 上传/下载原件的并发数。
#:
#: **从 8 降到 2，因为出网带宽是硬约束。** 生产机到 OSS 是 5 Mbps
#: （实测 0.57 MiB/s）。并发并不会让总吞吐变大 —— 它只是把同一条管子分给
#: 更多的 socket，于是**每个 socket 的单次写被拉长**：8 个线程各传一个大
#: 文件时，14 MiB 的那一个要占着 socket 二十几秒，而读写超时是 60 秒 ——
#: 2026-11-23 / 11-24 连续两晚的生产失败（账套 7 的三个发票 PDF）就是这么
#: 撞上 ``TimeoutError: The write operation timed out`` 的。
#:
#: 2 是「不把管子切碎」与「别让一份文件独占整轮」的折中：每个文件独占时
#: 一片 4 MiB 约 7 秒，两个同时传也只有 13 秒，离超时还差着一个数量级。
_WORKERS = 2

#: 相对路径第一段 → 恢复时落到哪个根目录。收集侧新增原件目录时，这里必须
#: 同步登记；漏登记的后果不是少恢复一份，而是整批原件被当成恶意路径拒绝。
_HEADS = ("invoices", "statements", "tax")


def _restore_target(rel: str) -> Path:
    """清单里的相对路径 → 落盘目标。**必须落在那个存储根目录之内。**

    清单来自归档 header，而归档是可以被篡改的文件。以前只校验了第一段
    （``invoices`` / ``statements``），``rest`` 原样拼进去 —— 于是：

    * ``invoices/../../x`` 直接写到存储根**之外**；
    * ``rest`` 以 ``/`` 开头时（``invoices//etc/x``），``Path`` 拼接会把
      左边整个丢掉 —— 这是同一处的第二个入口。

    两种都实测能落盘（写到执行恢复的那个账号有权限的任何位置），而
    sha256 校验挡不住：清单里的路径、blob 键、指纹都来自同一份被篡改的归档。

    规范化之后再做包含性判断，一次挡住 ``..``、绝对路径注入，以及父目录是
    指向根外的符号链接。
    """
    head, _, rest = rel.partition("/")
    if head not in _HEADS or not rest:
        raise ValueError(f"原件清单里的路径不合法：{rel!r}")
    root = dest_root(head).resolve()
    target = (root / rest).resolve()
    if target == root or not target.is_relative_to(root):
        raise ValueError(f"原件清单里的路径不合法：{rel!r}")
    return target


@dataclass(frozen=True)
class SourceFile:
    """一个待备份的原件：``rel`` 是归档内的相对路径，``path`` 是磁盘位置。"""

    rel: str
    path: Path


@dataclass
class UploadStats:
    """这一轮原件池的变化。"""

    #: 真正传上去的**唯一内容**数。
    uploaded: int = 0
    #: 池子里已经有了、这轮没重传的内容数。
    reused: int = 0
    #: 新传上去的字节数。
    bytes_new: int = 0


def blob_prefix(prefix: str) -> str:
    """原件池的前缀。"""
    return "/".join(p for p in ((prefix or "").strip("/"), BLOB_DIR) if p) + "/"


def blob_key(prefix: str, sha256: str) -> str:
    """内容寻址的对象键。

    **前两位分目录是散列打散** —— 十几万个 blob 挤在一个平铺目录下，
    OSS 的单目录列举会明显变慢。
    """
    return f"{blob_prefix(prefix)}{sha256[:2]}/{sha256}"


def dest_root(head: str) -> Path:
    """清单里相对路径第一段对应的**恢复落点**根目录。

    **恢复落点取当前配置，而不是打包时的绝对路径** —— 换了部署目录、
    换了机器时不必改数据，库里存的也一直只是相对路径。
    """
    from app.core.config import settings

    if head == "invoices":
        return Path(settings.invoice_storage_dir).expanduser()
    if head == "statements":
        return Path(settings.statement_storage_dir).expanduser()
    if head == "tax":
        return Path(settings.tax_storage_dir).expanduser()
    raise ValueError(f"未知的原件目录 {head!r}")


def _files_in(directory: Path, rel_prefix: str) -> list[SourceFile]:
    """列出目录下的全部原件（相对 ``rel_prefix``）。

    **跳过 ``.upload-`` 临时文件**：它们是正在上传、还没落成批次的中间态，
    备份它们没有意义，而且下一次备份时它们早就不在了。
    """
    if not directory.is_dir():
        return []
    out: list[SourceFile] = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.name.startswith(".upload-"):
            continue
        out.append(SourceFile(rel=f"{rel_prefix}/{path.relative_to(directory).as_posix()}",
                              path=path))
    return out


def collect(db: Session | Connection, scope: str,
            book_id: Optional[int]) -> list[SourceFile]:
    """列出属于这个备份目标的原件。

    **账套级**取两样：本账套目录下的对账单原件（宿主按账套分目录存放），
    以及**本账套的发票批次**对应的 PDF。

    发票原件的目录是**所有账套共用**的（``data/invoices/batch_{批次id}.pdf``），
    所以只能按批次表反查 —— 靠目录切分会把别的账套的发票也塞进来。

    **系统级**只取共享卡的对账单原件（``data/statements/shared/``）：那些不属于
    任何一本账，与共享卡插件的 ``user`` 作用域数据一样，只随系统备份走。
    """
    from app.bankstatement import storage as statement_storage
    from app.invoice import storage as invoice_storage
    from app.models import (
        SCOPE_BOOK,
        BankStatement,
        BankStatementSource,
        TaxDeclaration,
    )
    from app.models.invoice import InvoiceBatch

    out: list[SourceFile] = []

    def _referenced(rel: str, path: Path) -> SourceFile:
        if not path.is_file():
            raise export_mod.ExportRefused(
                f"数据库仍引用原件 {rel}，但磁盘上已经没有这个文件。"
                "拒绝把缺证据的快照标成成功；请先核实该记录或从既有备份补回原件。")
        return SourceFile(rel=rel, path=path)

    if scope == SCOPE_BOOK:
        if book_id is None:
            raise ValueError("账套级备份必须给出 book_id。")
        statement_base = statement_storage.root()
        statement_book = str(int(book_id))
        statement_book_root = (statement_base / statement_book).resolve()
        out.extend(_files_in(statement_base / statement_book,
                              f"statements/{statement_book}"))
        statement_sources = {
            source.rel: source for source in out
        }
        for table in (BankStatement, BankStatementSource):
            for stored_path in db.scalars(
                    select(table.file_path).where(
                        table.book_id == book_id)).all():
                rel = (stored_path or "").strip()
                if not rel:
                    continue
                path = statement_storage.path_for(rel)
                if path == statement_book_root or not path.is_relative_to(
                        statement_book_root):
                    raise ValueError(
                        f"对账单原件路径非法：{rel!r} 不属于账套 {book_id}")
                archived = f"statements/{rel}"
                if archived not in statement_sources:
                    statement_sources[archived] = _referenced(archived, path)
        out = list(statement_sources.values())
        for batch_id, file_path, status in db.execute(
                select(InvoiceBatch.id, InvoiceBatch.file_path,
                       InvoiceBatch.status).where(
                    InvoiceBatch.book_id == book_id)).all():
            # 作废批次的原件按业务定义已经删除，留下旧 file_path 只是历史行；
            # 它不构成“库里仍引用一件应当存在的证据”，不能因此卡住整本账备份。
            if status == "DISCARDED":
                continue
            rel = (file_path or "").strip()
            if not rel:
                continue
            out.append(_referenced(
                f"invoices/{rel}", invoice_storage.path_for(rel)))
        from app.taxdecl import storage as tax_storage
        for stored_name in db.scalars(
                select(TaxDeclaration.stored_name).where(
                    TaxDeclaration.book_id == book_id)).all():
            rel = (stored_name or "").strip()
            if not rel:
                continue
            out.append(_referenced(
                f"tax/{rel}", tax_storage.path_for(rel)))
    else:
        statement_base = statement_storage.root()
        out.extend(_files_in(statement_base / "shared", "statements/shared"))
    return out


def collect_for_snapshot(
        db: Session | Connection, scope: str, book_id: Optional[int]
) -> tuple[dict, list[SourceFile]]:
    """在调用方的数据库快照里收集原件，并把清单与文件列表一起交给导出。

    清单与数据库行必须来自同一个 REPEATABLE READ 快照。若先另起事务查文件、
    再导数据库，中间新确认的发票或申报会进入快照，却不在清单里：备份格式
    完全正常，恢复时那条记录却永久缺原件。
    """
    sources = collect(db, scope, book_id)
    items = {source.rel: export_mod.file_sha256(source.path)
             for source in sources}
    return manifest_section(items), sources


def manifest_section(items: dict[str, str]) -> dict:
    """快照 header 里那一段清单的样子。

    **只有相对路径，没有绝对路径** —— 清单会离开这台机器（传到 OSS、躺在运维
    的笔记本上），而落点由恢复那台机器的配置决定。
    """
    return {"version": MANIFEST_VERSION, "pool": BLOB_DIR, "items": items}


def read_manifest(data: dict) -> dict[str, str]:
    """从一份解开来的快照里取出清单。**老归档没有这一段，返回空字典。**"""
    header = data.get("header") if isinstance(data, dict) else None
    section = header.get(FILES_HEADER_KEY) if isinstance(header, dict) else None
    items = section.get("items") if isinstance(section, dict) else None
    return dict(items) if isinstance(items, dict) else {}


#: 读快照头时每次取多少字节。
_CHUNK = 64 * 1024

#: 快照头的上限。清单里有一万个原件时它约 1.5 MB —— 超过这个数就说明
#: **这份文件不是本系统导出的**（或者已经损坏），继续读下去等于把整份
#: 归档攒进内存。
_MAX_HEADER_BYTES = 32 * 1024 * 1024


def read_header(path: Path) -> dict:
    """只读快照的 header，**不把整份归档读进内存**。

    **为什么不能直接 ``read_snapshot`` 一次就完事。** 恢复要解析整份归档，
    那已经是「全表都在内存里」的状态；再解析一遍就是两份 —— 恢复一本大账套
    时那是实打实的内存翻倍，而这台生产机只有 1.6 GB。

    快照的写法是固定的：``{"header":`` 开头，紧跟 header 对象。读到它就够。
    """
    decoder = json.JSONDecoder()
    prefix = '{"header":'
    incremental = codecs.getincrementaldecoder("utf-8")()
    buf = ""
    first = True
    try:
        with gzip.open(path, "rb") as fh:
            while True:
                chunk = fh.read(_CHUNK)
                if not chunk:
                    break
                buf += incremental.decode(chunk)
                if first:
                    first = False
                    if not buf.startswith(prefix):
                        # 开头就不是这个格式 —— 不必再读下去（读下去就是
                        # 把整份归档攒进内存，正是这里要避免的事）。
                        raise export_mod.ExportRefused(
                            f"{path.name} 不是本系统导出的备份。")
                if len(buf) > _MAX_HEADER_BYTES:
                    raise export_mod.ExportRefused(
                        f"{path.name} 的快照头超过 {_MAX_HEADER_BYTES // 1024} KiB —— "
                        "它要么不是本系统导出的，要么已经损坏。")
                # JSON 允许冒号后有空白；导出侧写的是紧挨着的，这里照样跳过。
                idx = len(prefix)
                while idx < len(buf) and buf[idx] in " \t\r\n":
                    idx += 1
                try:
                    obj, _ = decoder.raw_decode(buf, idx)
                except ValueError:
                    continue        # header 还没读完，再读一块
                if isinstance(obj, dict):
                    return obj
    except (OSError, EOFError, gzip.BadGzipFile) as exc:
        raise export_mod.ExportRefused(
            f"归档解不开（{path.name}）：{exc}。它可能没传完，或已被截断。") from exc
    raise export_mod.ExportRefused(
        f"{path.name} 的快照头读不出来 —— 它不是本系统导出的备份。")


def _existing_shas(bucket, prefix: str) -> set[str]:
    """池子里已经有的内容指纹。

    **列一次前缀，而不是每个文件 HEAD 一次。** 一万个文件就是一万次请求
    （每次约 50 毫秒，十几分钟），列前缀是一百多次分页请求（几秒）。
    """
    return {obj.key.rsplit("/", 1)[-1]
            for obj in oss_client.iter_objects(bucket, blob_prefix(prefix))}


def upload_pool(bucket, prefix: str, files: list[SourceFile]
                ) -> tuple[dict[str, str], UploadStats]:
    """把原件放进池子，返回（清单，统计）。

    **只有池子里没有的内容才真传。** 同一个文件重复备份多少次，OSS 上都只占
    一份 —— 这就是「增量备份」在 OSS 上的全部含义。

    **清单按相对路径给，但内容按指纹去重**：两份路径不同、内容相同的文件
    （比如同一张发票被归档进两个批次）只占一份空间，恢复时各写一份。
    """
    manifest: dict[str, str] = {}
    by_sha: dict[str, SourceFile] = {}
    for f in files:
        sha = export_mod.file_sha256(f.path)
        manifest[f.rel] = sha
        by_sha.setdefault(sha, f)

    if not by_sha:
        # 这个目标没有原件 —— 别去列池子（列一次是一万多个对象的分页列举）。
        return manifest, UploadStats()
    existing = _existing_shas(bucket, prefix)
    todo = [(sha, f) for sha, f in by_sha.items() if sha not in existing]
    stats = UploadStats(reused=len(by_sha) - len(todo))
    if not todo:
        return manifest, stats

    def _one(item: tuple[str, SourceFile]) -> int:
        sha, f = item
        try:
            oss_client.put_file(bucket, blob_key(prefix, sha), str(f.path))
        except oss_client.OssError as exc:
            # **报错要指出是哪个文件。** 内容寻址的键是一串 sha256，
            # 排障的人拿着它只能回去反查 —— 而原件池里几十个内容摆在一起时，
            # 「哪个文件没传上去」才是要回答的第一个问题。
            size_mb = f.path.stat().st_size / 1024 / 1024
            raise oss_client.OssError(
                f"原件 {f.rel}（{size_mb:.1f} MiB）上传失败：{exc}") from exc
        return f.path.stat().st_size

    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        for size in pool.map(_one, todo):
            stats.uploaded += 1
            stats.bytes_new += size
    logger.info("原件池新增 %d 个内容（%.1f KiB），复用 %d 个",
                stats.uploaded, stats.bytes_new / 1024, stats.reused)
    return manifest, stats


def restore_pool(bucket, prefix: str, items: dict[str, str]) -> tuple[int, int]:
    """把清单里的原件从池子里取回来写回磁盘，返回（文件数，字节数）。

    **落盘前核对指纹。** 键就是指纹，对不上说明拿到的不是那一份东西 ——
    原件写错了地方比原件缺失更难查，而这两件事在事后看起来一模一样。
    """
    if not items:
        return 0, 0

    # **先把每一条路径都校验完，再落第一个文件。** 清单里混进一条坏路径时，
    # 恢复必须整批失败，而不是「写进去一半、剩下的没有」。
    targets = {rel: _restore_target(rel) for rel in items}

    def _one(item: tuple[str, str]) -> tuple[Path, Path, int]:
        rel, sha = item
        target = targets[rel]
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".restore", dir=target.parent)
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            oss_client.download_file(bucket, blob_key(prefix, sha), str(temp_path))
            if export_mod.file_sha256(temp_path) != sha:
                raise ValueError(f"原件 {rel} 的内容与它的键对不上，拒绝落盘")
            with open(temp_path, "r+b") as handle:
                handle.flush()
                os.fsync(handle.fileno())
            size = temp_path.stat().st_size
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise
        return target, temp_path, size

    written = 0
    total = 0
    futures = []
    staged: list[tuple[Path, Path, int]] = []
    try:
        with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
            futures = [pool.submit(_one, item) for item in sorted(items.items())]
            for future in futures:
                staged.append(future.result())
    except BaseException:
        for future in futures:
            if not future.done() or future.cancelled():
                continue
            try:
                _target, temp_path, _size = future.result()
            except BaseException:
                continue
            temp_path.unlink(missing_ok=True)
        raise

    # 下载与指纹校验全部通过后才替换正式文件；中途网络失败或某份内容不对，
    # 目标目录里一个正式文件都不会出现。临时文件与目标同目录，replace 不跨盘。
    while staged:
        target, temp_path, size = staged.pop(0)
        try:
            replace_durable(temp_path, target)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            for _target, remaining, _size in staged:
                remaining.unlink(missing_ok=True)
            raise
        written += 1
        total += size
    return written, total
