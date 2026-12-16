"""原件入备份的测试。

盯的是三件事，按重要性排：

1. **原件真的进了备份** —— 发票 PDF 与对账单原件不在快照里，而在内容寻址的
   原件池里；快照的 header 记着「这一份备份带了哪些原件」，恢复据此去取。
2. **不重复占空间** —— 同一份原件备第二遍时，OSS 上不新增对象。这是用户
   2026-11-11 明确要求的：「发票和对账单做增量备份，不要重复备份，以免备份
   文件快速占用 oss 空间额度」。
3. **恢复能把原件取回来** —— 落在对的目录，内容与指纹对得上。

第 2 条是这份测试存在的主要理由。一个只测「导出成功」的备份测试，证明的
只是 gzip 写出来了 —— 而那不是退路，也不是用户要的。
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from app.backup import export as export_mod
from app.backup import files as files_mod
from app.backup import retention
from app.backup.export import ExportRefused
from app.backup.oss_client import RemoteObject
from app.core.config import settings
from app.models import (
    BankStatement,
    BankStatementSource,
    SCOPE_BOOK,
    SCOPE_SYSTEM,
    TaxDeclaration,
)
from app.models.invoice import InvoiceBatch
from app.taxdecl import storage as tax_storage


class _FakeBucket:
    """假的 OSS：只存字节，顺带记下每次上传的键。"""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.puts: list[str] = []


def _fake_oss(monkeypatch, bucket: _FakeBucket) -> None:
    """把 oss_client 的三个动作换成内存实现。"""
    monkeypatch.setattr(
        files_mod.oss_client, "iter_objects",
        lambda b, prefix: [RemoteObject(key=k, size=len(v), last_modified=None)
                           for k, v in b.objects.items() if k.startswith(prefix)])

    def _put(b, key, path):
        b.objects[key] = Path(path).read_bytes()
        b.puts.append(key)
        return "etag"

    monkeypatch.setattr(files_mod.oss_client, "put_file", _put)

    def _download(b, key, path):
        Path(path).write_bytes(b.objects[key])

    monkeypatch.setattr(files_mod.oss_client, "download_file", _download)


@pytest.fixture
def 存储目录(tmp_path, monkeypatch):
    """把原件目录指到 tmp_path —— 测试不该碰真实的 data/。"""
    monkeypatch.setattr(settings, "invoice_storage_dir", str(tmp_path / "invoices"))
    monkeypatch.setattr(settings, "statement_storage_dir", str(tmp_path / "statements"))
    monkeypatch.setattr(settings, "tax_storage_dir", str(tmp_path / "tax"))
    return tmp_path


def _放原件(存储目录: Path, rel: str, content: bytes) -> Path:
    """按归档内的相对路径放一个原件，返回它的磁盘位置。"""
    root = 存储目录 / ("invoices" if rel.startswith("invoices/") else "statements")
    path = root / rel.split("/", 1)[1]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


# ------------------------------------------------------------ 归属


def test_collect_scopes_files_to_the_target(db, book, 存储目录, monkeypatch):
    """账套级只收**这本账**的原件；共享卡原件归系统级。

    发票原件的目录是所有账套共用的（``data/invoices/batch_{批次id}.pdf``），
    所以只能按批次表反查 —— 靠目录切分会把别的账套的发票也塞进来。
    """
    _放原件(存储目录, "invoices/batch_1.pdf", b"%PDF-1.4 one")
    _放原件(存储目录, f"statements/{book.id}/a.csv", b"a,b")
    _放原件(存储目录, "statements/shared/s.xlsx", b"x")
    db.add(InvoiceBatch(book_id=book.id, filename="a.pdf", file_path="batch_1.pdf"))
    db.commit()

    账套的 = {f.rel for f in files_mod.collect(db, SCOPE_BOOK, book.id)}
    assert 账套的 == {"invoices/batch_1.pdf", f"statements/{book.id}/a.csv"}

    系统的 = {f.rel for f in files_mod.collect(db, SCOPE_SYSTEM, None)}
    assert 系统的 == {"statements/shared/s.xlsx"}


def test_collect_skips_batches_without_a_file(db, book, 存储目录):
    """没有原件的批次（还在上传、或已被清理）不产生空引用。"""
    db.add(InvoiceBatch(book_id=book.id, filename="a.pdf", file_path=""))
    db.commit()
    assert files_mod.collect(db, SCOPE_BOOK, book.id) == []


def test_collect_refuses_referenced_file_missing_from_disk(db, book, 存储目录):
    """库里有引用、盘上没文件时不能静默跳过，否则备份会缺原件还报成功。"""
    db.add(InvoiceBatch(
        book_id=book.id, filename="失踪.pdf", file_path="missing.pdf"))
    db.commit()

    with pytest.raises(ExportRefused, match="数据库仍引用原件"):
        files_mod.collect(db, SCOPE_BOOK, book.id)


def test_collect_ignores_discarded_invoice_originals(db, book, 存储目录):
    """作废批次按定义已删原件；残留的历史路径不能让整本账永远备不了份。"""
    db.add(InvoiceBatch(
        book_id=book.id, filename="作废.pdf", file_path="already-deleted.pdf",
        status="DISCARDED"))
    db.commit()

    assert files_mod.collect(db, SCOPE_BOOK, book.id) == []


def test_collect_refuses_invoice_path_outside_storage(db, book, 存储目录):
    """损坏的库记录不能把发票目录外的文件当成原件上传。"""
    secret = 存储目录 / "outside.pdf"
    secret.write_bytes(b"not an invoice")
    db.add(InvoiceBatch(
        book_id=book.id, filename="伪造.pdf", file_path="../outside.pdf"))
    db.commit()

    with pytest.raises(ValueError, match="路径非法"):
        files_mod.collect(db, SCOPE_BOOK, book.id)


def test_collect_refuses_missing_bank_statement_source(
        db, book, subjects, 存储目录):
    """补传留下的来源行也在库里；盘上缺一份就不能把备份照样标成功。"""
    statement = BankStatement(
        book_id=book.id,
        account_subject_id=subjects["1002"].id,
        account_subject_code="1002",
        filename="对账单.csv",
        file_path="",
    )
    db.add(statement)
    db.flush()
    db.add(BankStatementSource(
        book_id=book.id,
        statement_id=statement.id,
        filename="补传.csv",
        file_path=f"{book.id}/missing-source.csv",
        container_format="CSV",
    ))
    db.commit()

    # 同目录仍有另一份文件：目录枚举本身不是“库里每份原件都在”的证明。
    _放原件(存储目录, f"statements/{book.id}/still-there.csv", b"a,b")
    with pytest.raises(ExportRefused, match="数据库仍引用原件"):
        files_mod.collect(db, SCOPE_BOOK, book.id)


def test_collect_refuses_missing_legacy_bank_statement_file(
        db, book, subjects, 存储目录):
    """没有来源行的老对账单只看 ``file_path``，缺文件也必须拒绝。"""
    db.add(BankStatement(
        book_id=book.id,
        account_subject_id=subjects["1002"].id,
        account_subject_code="1002",
        filename="老对账单.csv",
        file_path=f"{book.id}/missing-legacy.csv",
    ))
    db.commit()

    _放原件(存储目录, f"statements/{book.id}/still-there.csv", b"a,b")
    with pytest.raises(ExportRefused, match="数据库仍引用原件"):
        files_mod.collect(db, SCOPE_BOOK, book.id)


def test_collect_refuses_bank_statement_path_outside_book(
        db, book, subjects, 存储目录):
    """损坏的对账单记录不能把共享目录或别的账套原件带进账套备份。"""
    _放原件(存储目录, "statements/shared/existing.csv", b"a,b")
    db.add(BankStatement(
        book_id=book.id,
        account_subject_id=subjects["1002"].id,
        account_subject_code="1002",
        filename="错放的对账单.csv",
        file_path="shared/existing.csv",
    ))
    db.commit()

    with pytest.raises(ValueError, match="不属于账套"):
        files_mod.collect(db, SCOPE_BOOK, book.id)


def test_collect_includes_tax_declaration_originals(db, book, 存储目录):
    """申报表的数据库行在账套快照里，它指向的 PDF 也必须进同一份备份。"""
    sha = "a" * 64
    stored = tax_storage.save_bytes(book.id, sha, b"%PDF tax return")
    db.add(TaxDeclaration(
        book_id=book.id, form="VAT_SME", year=2026, quarter=1,
        filename="申报表.pdf", stored_name=stored, sha256=sha,
    ))
    db.commit()

    assert {item.rel for item in files_mod.collect(db, SCOPE_BOOK, book.id)} == {
        f"tax/{stored}",
    }
    assert files_mod.dest_root("tax") == 存储目录 / "tax"


# ------------------------------------------------------------ 增量：不重复占空间


def test_second_backup_uploads_nothing_new(db, book, 存储目录, monkeypatch):
    """**用户 2026-11-11 提的硬要求：增量备份，不要重复备份。**

    同一份原件备第二遍时，OSS 上不能多出一个对象 —— 否则一天一份备份就把
    额度吃光。
    """
    _放原件(存储目录, "invoices/batch_1.pdf", b"%PDF-1.4 one")
    db.add(InvoiceBatch(book_id=book.id, filename="a.pdf", file_path="batch_1.pdf"))
    db.commit()

    bucket = _FakeBucket()
    _fake_oss(monkeypatch, bucket)
    sources = files_mod.collect(db, SCOPE_BOOK, book.id)

    清单一, 第一轮 = files_mod.upload_pool(bucket, "acct-backup", sources)
    assert 第一轮.uploaded == 1 and 第一轮.reused == 0

    清单二, 第二轮 = files_mod.upload_pool(bucket, "acct-backup", sources)
    assert 第二轮.uploaded == 0, "同一份原件被重复上传了"
    assert 第二轮.reused == 1
    assert 清单一 == 清单二
    assert len(bucket.objects) == 1, "OSS 上多出了对象 —— 空间在涨"


def test_没有原件时不列池子(db, book, 存储目录, monkeypatch):
    """空目标不该触发一次上万对象的分页列举。

    一轮备份有多个目标（每本账 + 系统），每个都列一遍池子就是多几次上万对象的
    列举 —— 而大多数账本目录里根本没有原件。
    """
    列过: list[str] = []
    bucket = _FakeBucket()
    monkeypatch.setattr(files_mod.oss_client, "iter_objects",
                        lambda b, prefix: 列过.append(prefix) or [])

    清单, 统计 = files_mod.upload_pool(bucket, "acct-backup", [])

    assert 列过 == []
    assert 清单 == {} and 统计.uploaded == 0


def test_原件上传失败要说清是哪个文件(db, book, 存储目录, monkeypatch):
    """**报错要能直接定位到文件。**

    内容寻址的键是一串 sha256 —— 拿着它只能回去反查，而原件池里几十个内容
    摆在一起时，「哪个文件没传上去」才是要回答的第一个问题
    （2026-11-24 账套 7 的三个发票 PDF 就是这么被找到的）。
    """
    _放原件(存储目录, "invoices/batch_1.pdf", b"%PDF-1.4 one")
    db.add(InvoiceBatch(book_id=book.id, filename="a.pdf", file_path="batch_1.pdf"))
    db.commit()

    bucket = _FakeBucket()
    monkeypatch.setattr(files_mod.oss_client, "iter_objects", lambda b, prefix: [])

    def _炸(b, key, path):
        raise files_mod.oss_client.OssError("上传失败：写超时")

    monkeypatch.setattr(files_mod.oss_client, "put_file", _炸)
    sources = files_mod.collect(db, SCOPE_BOOK, book.id)

    with pytest.raises(files_mod.oss_client.OssError) as excinfo:
        files_mod.upload_pool(bucket, "acct-backup", sources)

    assert "batch_1.pdf" in str(excinfo.value), \
        f"报错里没有文件名：{excinfo.value}"


def test_same_content_two_paths_shares_one_blob(db, book, 存储目录, monkeypatch):
    """两份路径不同、内容相同的文件只占一份空间，恢复时各写一份。"""
    _放原件(存储目录, "invoices/batch_1.pdf", b"same bytes")
    _放原件(存储目录, f"statements/{book.id}/a.csv", b"same bytes")
    db.add(InvoiceBatch(book_id=book.id, filename="a.pdf", file_path="batch_1.pdf"))
    db.commit()

    bucket = _FakeBucket()
    _fake_oss(monkeypatch, bucket)
    sources = files_mod.collect(db, SCOPE_BOOK, book.id)
    清单, 统计 = files_mod.upload_pool(bucket, "acct-backup", sources)

    assert 统计.uploaded == 1
    assert len(bucket.objects) == 1
    assert len(清单) == 2
    assert len(set(清单.values())) == 1


def test_blob_pool_is_not_pruned_by_retention(monkeypatch):
    """原件池**不能**被分档清理删掉。

    池子是所有备份共用的：删掉一个 blob，还在保留期内的备份就恢复不出
    它的原件了。而清理只列 ``{prefix}/{tier}/`` —— 池子在 ``{prefix}/blobs/``，
    结构上就列不到。
    """
    listed: list[str] = []

    def fake_iter(bucket, prefix):
        listed.append(prefix)
        return iter([])

    monkeypatch.setattr(retention, "iter_objects", fake_iter)
    retention.apply_retention(_FakeBucket(), "acct-backup",
                              {"daily": 30, "weekly": 365, "monthly": 0})

    assert "acct-backup/blobs/" not in listed
    assert files_mod.blob_prefix("acct-backup") == "acct-backup/blobs/"


# ------------------------------------------------------------ 快照里带清单


def test_snapshot_header_carries_the_manifest(db, book, tmp_path):
    """快照的 header 带着「这一份备份带了哪些原件」。"""
    out = tmp_path / "b.json.gz"
    export_mod.export_scope(
        db, scope=SCOPE_BOOK, book_id=book.id, book_label="测试账套", out_path=out,
        files_manifest=files_mod.manifest_section({"invoices/batch_1.pdf": "abc"}))
    data = json.loads(gzip.decompress(out.read_bytes()))

    assert data["header"]["files"]["items"] == {"invoices/batch_1.pdf": "abc"}
    assert files_mod.read_manifest(data) == {"invoices/batch_1.pdf": "abc"}


def test_snapshot_manifest_and_rows_share_one_repeatable_read_snapshot(
        db, book, tmp_path):
    """清单查询之后提交的新批次，不能出现在同一份数据库快照里。"""
    from sqlalchemy import select

    from app.backup import export as export_mod
    from app.core.db import SessionLocal
    from app.models.invoice import InvoiceBatch

    out = tmp_path / "b.json.gz"
    inserted: list[int] = []

    def collect_manifest(conn):
        # 第一个 SELECT 建立 REPEATABLE READ 快照；随后另一个事务提交新批次。
        assert conn.scalar(
            select(InvoiceBatch.id).where(InvoiceBatch.book_id == book.id)
        ) is None
        other = SessionLocal()
        try:
            batch = InvoiceBatch(
                book_id=book.id, filename="延迟提交.pdf", file_path="")
            other.add(batch)
            other.commit()
            inserted.append(batch.id)
        finally:
            other.close()
        return files_mod.manifest_section({}), []

    export_mod.export_scope(
        db, scope=SCOPE_BOOK, book_id=book.id, book_label="测试账套",
        out_path=out, files_collector=collect_manifest)
    data = export_mod.read_snapshot(out)
    exported_ids = {row["id"] for row in data["tables"]["invoice_batch"]["rows"]}

    assert inserted and inserted[0] not in exported_ids
    assert db.scalar(
        select(InvoiceBatch.id).where(InvoiceBatch.id == inserted[0])) == inserted[0]


def test_old_archive_without_manifest_is_fine():
    """加「原件入备份」之前导出的归档没有这一段 —— 恢复照样能跑。"""
    assert files_mod.read_manifest({"header": {}}) == {}
    assert files_mod.read_manifest({}) == {}


def test_read_header_reads_only_the_head(tmp_path):
    """只读快照头，不把整份归档读进内存。

    恢复本来就要全表在内存里；再解析一遍是实打实的内存翻倍，而这台生产机
    只有 1.6 GB。
    """
    out = tmp_path / "b.json.gz"
    body = {"header": {"format": export_mod.FORMAT, "version": 1, "scope": "book"},
            "tables": {"voucher": {"columns": ["id"], "rows": [[i] for i in range(50000)]}}}
    with gzip.open(out, "wb") as fh:
        fh.write(json.dumps(body).encode("utf-8"))

    header = files_mod.read_header(out)
    assert header["format"] == export_mod.FORMAT


def test_read_header_rejects_a_file_that_is_not_a_snapshot(tmp_path):
    """解不开的东西一律拒绝，不给「尽力而为」留路。"""
    bad = tmp_path / "bad.gz"
    bad.write_bytes(b"not a gzip at all")
    with pytest.raises(ExportRefused):
        files_mod.read_header(bad)


# ------------------------------------------------------------ 恢复


def test_restore_pool_writes_originals_back(db, book, 存储目录, monkeypatch):
    """磁盘上的原件没了，能从池子里原样取回来。"""
    _放原件(存储目录, "invoices/batch_1.pdf", b"%PDF-1.4 one")
    _放原件(存储目录, f"statements/{book.id}/a.csv", b"a,b")
    db.add(InvoiceBatch(book_id=book.id, filename="a.pdf", file_path="batch_1.pdf"))
    db.commit()

    bucket = _FakeBucket()
    _fake_oss(monkeypatch, bucket)
    sources = files_mod.collect(db, SCOPE_BOOK, book.id)
    清单, _ = files_mod.upload_pool(bucket, "acct-backup", sources)

    # 磁盘坏了：原件全没了
    for f in sources:
        f.path.unlink()

    写的, 字节 = files_mod.restore_pool(bucket, "acct-backup", 清单)

    assert 写的 == 2 and 字节 == len(b"%PDF-1.4 one") + len(b"a,b")
    assert (存储目录 / "invoices" / "batch_1.pdf").read_bytes() == b"%PDF-1.4 one"
    assert (存储目录 / "statements" / str(book.id) / "a.csv").read_bytes() == b"a,b"


def test_下载大对象按块流式落盘(tmp_path):
    from app.backup import oss_client

    chunks = [b"abc", b"defg", b""]

    class _Result:
        def __init__(self):
            self.requested = []

        def read(self, size):
            self.requested.append(size)
            return chunks.pop(0)

    result = _Result()

    class _Bucket:
        def get_object(self, key):
            assert key == "large.bin"
            return result

    target = tmp_path / "large.bin"
    oss_client.download_file(_Bucket(), "large.bin", str(target))

    assert target.read_bytes() == b"abcdefg"
    assert result.requested == [oss_client.DOWNLOAD_CHUNK] * 3


def test_restore_pool_writes_tax_declaration_originals_back(
        db, book, 存储目录, monkeypatch):
    """税务申报原件也必须能从同一个池子恢复到 tax 根目录。"""
    content = b"%PDF tax return"
    sha = "c" * 64
    stored = tax_storage.save_bytes(book.id, sha, content)
    db.add(TaxDeclaration(
        book_id=book.id, form="VAT_SME", year=2026, quarter=1,
        filename="申报表.pdf", stored_name=stored, sha256=sha,
    ))
    db.commit()

    bucket = _FakeBucket()
    _fake_oss(monkeypatch, bucket)
    sources = files_mod.collect(db, SCOPE_BOOK, book.id)
    清单, _ = files_mod.upload_pool(bucket, "acct-backup", sources)
    target = tax_storage.path_for(stored)
    target.unlink()

    写的, 字节 = files_mod.restore_pool(bucket, "acct-backup", 清单)

    assert 写的 == 1 and 字节 == len(content)
    assert target.read_bytes() == content


def test_restore_refuses_content_that_does_not_match_its_key(存储目录, monkeypatch):
    """键就是指纹；对不上就拒绝落盘。

    原件写错了地方比原件缺失更难查，而这两件事在事后看起来一模一样。
    """
    bucket = _FakeBucket()
    _fake_oss(monkeypatch, bucket)
    键 = files_mod.blob_key("acct-backup", "a" * 64)
    bucket.objects[键] = "被改过的内容".encode("utf-8")

    with pytest.raises(ValueError):
        files_mod.restore_pool(bucket, "acct-backup",
                               {"invoices/batch_1.pdf": "a" * 64})


def test_restore_pool_failure_mid_batch_does_not_leave_earlier_files(
        存储目录, monkeypatch):
    """后一份原件校验失败时，前一份已经下载好的也不能提前落到正式路径。"""
    import hashlib

    bucket = _FakeBucket()
    _fake_oss(monkeypatch, bucket)
    good = b"good original"
    good_sha = hashlib.sha256(good).hexdigest()
    bad_sha = "b" * 64
    bucket.objects[files_mod.blob_key("acct-backup", good_sha)] = good
    bucket.objects[files_mod.blob_key("acct-backup", bad_sha)] = b"not matching"

    with pytest.raises(ValueError):
        files_mod.restore_pool(bucket, "acct-backup", {
            "invoices/a_good.pdf": good_sha,
            "invoices/z_bad.pdf": bad_sha,
        })

    assert not (存储目录 / "invoices" / "a_good.pdf").exists()
    assert not list((存储目录 / "invoices").glob("*.restore"))


def _restore_script():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "backup_to_oss.py"
    spec = importlib.util.spec_from_file_location("backup_to_oss_test_module", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_restore_command_fails_when_originals_cannot_be_fetched(tmp_path, monkeypatch):
    """数据库已恢复也不能把“原件没回来”报成整次成功。"""
    from types import SimpleNamespace

    script = _restore_script()
    archive = tmp_path / "book.json.gz"
    archive.write_bytes(b"placeholder")
    monkeypatch.setattr(script.files_mod, "read_header", lambda _path: {"files": {}})
    monkeypatch.setattr(
        script.files_mod, "read_manifest",
        lambda _data: {"invoices/a.pdf": "a" * 64},
    )
    monkeypatch.setattr(
        script.export_mod, "restore",
        lambda _session, _path, dry_run=False: {"book": 1},
    )
    monkeypatch.setattr(script, "_取回原件", lambda _session, _manifest: 4)
    monkeypatch.setattr(script, "_待重填的凭据", lambda _session: [])
    session = SimpleNamespace(commit=lambda: None)

    code = script._restore(session, SimpleNamespace(
        restore=str(archive), restore_dry_run=False))

    assert code == 4


def test_restore_拒绝逃出存储根的路径(存储目录, monkeypatch):
    """清单里的路径必须落在存储根之内（2026-11-26）。

    清单来自归档 header，而归档是可以被篡改的文件 —— 里面若写着
    ``invoices/../../x`` 或 ``invoices//etc/x``，恢复就会往**存储根之外**
    写文件（后者是 ``Path`` 拼接遇到绝对路径把左边丢掉）。实测两种都能落盘，
    而以执行恢复的账号身份能写到哪，就是它能写到哪。

    整批失败是对的：半份恢复比没有恢复更容易让人以为「已经好了」。
    """
    bucket = _FakeBucket()
    _fake_oss(monkeypatch, bucket)
    payload = b"pwned"
    import hashlib
    sha = hashlib.sha256(payload).hexdigest()
    bucket.objects[files_mod.blob_key("acct-backup", sha)] = payload

    for rel in ("invoices/../../escape.txt", "invoices//tmp/escape.txt",
                "invoices", "docs/x.txt"):
        with pytest.raises(ValueError):
            files_mod.restore_pool(bucket, "acct-backup", {rel: sha})

    # 一条都没写出去
    assert not (存储目录.parent / "escape.txt").exists()
