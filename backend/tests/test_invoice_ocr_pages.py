"""OCR 返回的页序必须与 PDF 页序对齐（审查 F23）。

OCR 服务对没识别出文字的页会返回 ``markdown.text == ""`` 的 layout。
``_markdown_pages`` 原来把空页整个跳过，返回的列表因此比 PDF 少一页 ——
``parser`` 用列表下标当页码，``invoice_record.page_index`` 就整体前移，
「看原件」和打印出来的附件都是别的页。
"""
from __future__ import annotations

import json

from app.invoice import ocr_client
from app.invoice import parser as parser_mod


def _jsonl(*texts: str) -> str:
    rows = [
        json.dumps(
            {"result": {"layoutParsingResults": [{"markdown": {"text": text}}]}},
            ensure_ascii=False,
        )
        for text in texts
    ]
    return "\n".join(rows)


def test_空白页保留位置(monkeypatch):
    """空页要留一个空串占位，下标才是 PDF 页号。"""
    monkeypatch.setattr(ocr_client.settings, "invoice_max_pdf_pages", 10)
    monkeypatch.setattr(ocr_client.settings, "invoice_max_text_chars", 10000)

    pages = ocr_client._markdown_pages(_jsonl("第一页", "", "第三页"))

    assert pages == ["第一页", "", "第三页"]
    assert pages[2] == "第三页", "空页被跳过后，第三页会被当成第二页"


def test_OCR兜底解析的页码按真实页序(monkeypatch):
    """OCR 兜底里 ``page_index`` 必须与 PDF 真实页号一致。"""
    monkeypatch.setattr(parser_mod, "extract_pages_text", lambda path: [""])
    monkeypatch.setattr(
        parser_mod, "ocr_pdf_to_texts",
        lambda *args, **kwargs: ["", "发票号码：24417000000011111111"],
    )

    invoices, used = parser_mod.parse_pdf_with_fallback(
        "/tmp/发票.pdf", {"api_url": "http://ocr.test", "token": "t"})

    assert used is True
    by_page = {invoice.page_index: invoice for invoice in invoices}
    # 空白页只作为**页码占位**保留，不再产出「缺少发票号码」的空发票
    # （收口核验 D2）。
    assert sorted(by_page) == [1], f"页码不是真实页序或空页成了发票：{sorted(by_page)}"
    assert by_page[1].meta.invoice_no == "24417000000011111111", \
        "有文字的那一页被记到了前一个页号上"


def test_空白页不把一张分页票拆成两张同号发票():
    """收口核验 D2：空页夹在分页票两页之间时，不能隔断相邻性。

    旧的占位实现把空页留在分组输入里：第 1 页、空页、第 2 页被分成三组，
    第 1/2 页各自成一张同号发票 → ``_parse_staged`` 的 ``duplicate_in_file``
    命中 → 整批上传被拒。空页还自己落成一条无号码记录。
    """
    page1 = "发票号码：24417000000011111111\n共2页 第1页\n项目 金额 10.00"
    page2 = "发票号码：24417000000011111111\n共2页 第2页\n税额 1.00 价税合计 11.00"
    invoices = [parser_mod.parse_page(0, page1),
                parser_mod.parse_page(1, ""),
                parser_mod.parse_page(2, page2)]
    merged = parser_mod.merge_invoice_pages(invoices)
    assert len(merged) == 1, [(i.page_index, i.meta.invoice_no) for i in merged]
    assert merged[0].page_index == 0
    assert merged[0].meta.invoice_no == "24417000000011111111"


def test_只有空白页时不产出空发票():
    merged = parser_mod.merge_invoice_pages(
        [parser_mod.parse_page(0, ""), parser_mod.parse_page(1, "   ")])
    assert merged == []
