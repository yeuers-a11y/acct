"""发票原件的本地文件留存。"""
from __future__ import annotations

import json
import logging
import os
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from app.core.config import settings
from app.core.durable_files import replace_durable, sync_file, sync_path

logger = logging.getLogger("cwq")

#: 上传、合并与来源清单的临时文件命名都只在本模块内产生。超过这个时长
#: 仍未改名/删除的只可能是进程被强杀后的孤儿；不能按「当前没有请求」判断，
#: 因为同一目录可能同时有其他 worker 在上传。
STALE_TEMP_HOURS = 6
_TEMP_PATTERNS = (".upload-*", ".*.tmp")


def root() -> Path:
    path = Path(settings.invoice_storage_dir).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def prune_stale_temps(*, now: datetime | None = None) -> int:
    """删除超过保留窗口的本模块临时文件，返回删除数量。

    ``fail_interrupted_parses`` 只能按数据库里的批次收尾；上传请求或合并
    进程在数据库行建立/提交之前被强杀时，磁盘上还会留下 ``.upload-*`` 或
    ``.*.tmp``。这些文件不在任何批次路径里，过期后永远不会再被访问。

    只匹配本模块生成的两类隐藏文件名，并要求 mtime 超过窗口：
    - 不碰正式原件（``batch_*.pdf``、uuid 文件）；
    - 不碰其他 worker 正在写入的新临时文件；
    - 单条清理失败只告警，不能反过来阻止服务启动。
    """
    base = Path(settings.invoice_storage_dir).expanduser()
    if not base.is_dir():
        return 0
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    cutoff = moment.timestamp() - STALE_TEMP_HOURS * 3600
    removed = 0
    for pattern in _TEMP_PATTERNS:
        for path in base.glob(pattern):
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_mtime >= cutoff:
                    continue
                path.unlink()
                removed += 1
            except FileNotFoundError:
                continue
            except OSError as exc:
                logger.warning("清理过期发票临时文件失败（跳过 %s）：%s", path, exc)
    if removed:
        logger.warning("清理了 %d 份过期的发票临时文件（%s）", removed, base)
    return removed


def _write_temp(directory: Path, writer) -> str:
    """写一个临时文件，返回它的**相对**文件名。

    ``writer`` 收到一个已打开的二进制句柄，自己往里写。
    写完是 ``os.replace`` 到最终名之前的临时名 —— 同目录，
    所以改名是原子的（不会读到半个文件）。
    """
    fd, temp_name = tempfile.mkstemp(prefix=".upload-", suffix=".pdf", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            writer(handle)
            sync_file(handle)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return os.path.basename(temp_name)


def stage_temp_bytes(data: bytes) -> str:
    """把一份源文件（**已经在内存里**）落到临时名，返回相对路径。

    这是给「调用方手里就是字节」的旧接口用的；新上传走
    :func:`app.core.uploads.save_upload_to_temp`，那个才是内存里不放大头的那个。
    """
    directory = root()
    return _write_temp(directory, lambda handle: handle.write(data))


def promote(temp_relative: str, final_relative: str) -> str:
    """把临时文件改名为最终名，返回最终相对路径。

    **改名而不是重写**：内容原样保留（单文件上传时落盘的就是用户传上来的
    原文件，一个字节都不改 —— 这是既有行为，改名天然满足）。
    """
    replace_durable(path_for(temp_relative), path_for(final_relative))
    return final_relative


def merge_pdfs(sources: list[tuple[str, str]], batch_id: int) -> str:
    """按顺序把多份源 PDF 合成一份，页码连续，返回相对路径。

    为什么合并而不是把每个文件的页码错开记进批次：解析器按**页**切发票
    （``extract_pages_text`` → 每页一条记录），合并后这条链路一个字都不用改，
    页码天然连续，也就是「一份合并 PDF = 一个批次 N 张发票」的老行为。

    ``sources`` 是 ``(暂存相对路径, 用户上传时的文件名)``，后者只用于报错时点名。

    一份源文件都读不出来（加密、损坏、根本不是 PDF）时**整批失败**并点名是谁：
    这类文件属于「本该解析却解析不了」，静默跳过等于用户以为传进去了。
    非 PDF 文件的跳过在接口层就完成了，压根不会走到这里。

    **合并前先校验总页数**（审查 H-07）：合并出来的 PDF 会被逐页取文本层、
    逐页解析成发票，页数就是这一批要处理的工作量。不校验的话，一百份
    扫描件会被合成一份几千页的 PDF，然后一路走到解析器里才炸。
    """
    import pypdfium2 as pdfium

    directory = root()
    filename = f"batch_{batch_id}.pdf"
    target = directory / filename
    pages_limit = max(1, int(settings.invoice_max_pdf_pages))
    total_pages = 0
    for relative, source_name in sources:
        try:
            probe = pdfium.PdfDocument(path_for(relative))
        except Exception as exc:  # noqa: BLE001 —— pdfium 的异常类型随版本变
            raise ValueError(f"源文件无法读取（可能已加密或已损坏）：{source_name}") from exc
        try:
            total_pages += len(probe)
        finally:
            probe.close()
        if total_pages > pages_limit:
            raise ValueError(
                f"这批文件加起来有 {total_pages} 页，超过单批上限 {pages_limit} 页"
                f"（超在 {source_name}）；请分成几批上传")
    fd, temp_name = tempfile.mkstemp(prefix=f".{filename}.", suffix=".tmp", dir=directory)
    os.close(fd)
    document = None
    try:
        document = pdfium.PdfDocument.new()
        for relative, source_name in sources:
            try:
                source = pdfium.PdfDocument(path_for(relative))
            except Exception as exc:  # noqa: BLE001 —— pdfium 的异常类型随版本变
                raise ValueError(f"源文件无法读取（可能已加密或已损坏）：{source_name}") from exc
            try:
                document.import_pages(source)
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"源文件无法读取（可能已加密或已损坏）：{source_name}") from exc
            finally:
                source.close()
        document.save(temp_name)
        document.close()
        document = None
        sync_path(temp_name)
        replace_durable(temp_name, target)
    except Exception:
        if document is not None:
            document.close()
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return filename


def sources_name(batch_id: int) -> str:
    return f"batch_{batch_id}_sources.json"


def write_sources(batch_id: int, sources: list[tuple[str, str]]) -> None:
    """记下「上传时的文件名 ↔ 暂存文件」，等后台任务来合并。

    合并挪到后台任务之后（用户 2026-11-03：上传后不许再等合并），而**原始
    文件名只在这份清单里有** —— 合并完就算页码来源，随即删掉。
    """
    directory = root()
    target = path_for(sources_name(batch_id))
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(json.dumps(
                [{"name": name, "file": relative}
                 for name, relative in sources],
                ensure_ascii=False).encode("utf-8"))
            sync_file(handle)
        replace_durable(temp_name, target)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def read_sources(batch_id: int) -> list[tuple[str, str]]:
    """读回那份清单；没有或读坏了就当没有源文件。"""
    try:
        raw = json.loads(path_for(sources_name(batch_id)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    return [(str(item.get("name") or ""), str(item["file"]))
            for item in raw if isinstance(item, dict) and item.get("file")]


def discard_sources(batch_id: int) -> None:
    """清掉还没合并的源文件与清单。

    合并完、合并失败、批次作废、服务重启收尾 —— 四条路都要调它，
    否则源文件会一直占着磁盘。清源文件按名字扫一遍：清单可能刚好没写成。
    """
    delete(sources_name(batch_id))
    for path in root().glob(f"batch_{batch_id}_src*.pdf"):
        try:
            path.unlink()
        except OSError:
            pass


def path_for(relative_path: str) -> Path:
    base = root().resolve()
    path = (base / relative_path).resolve()
    if base not in path.parents:
        raise ValueError("发票原件路径非法")
    return path


def delete(relative_path: str) -> None:
    try:
        path_for(relative_path).unlink()
    except FileNotFoundError:
        pass
