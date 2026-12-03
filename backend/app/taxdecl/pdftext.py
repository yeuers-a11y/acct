"""从申报表 PDF 的文字层取出「视觉行 + 带坐标的词元」。

**为什么不能按纯文本抽数。** 增值税申报表的一行里，「本期数 / 本年累计」
四个金额是连着写的：

    （一）应征增值税不含税销售额（3%征收率） 1 0.00 9,356.44 0.00 9,356.44

光看字符流分不出哪个 0.00 是本期、哪个是累计；而栏次本身也是数字
（``9=10+11+12``、``7(7≥8)``），按「标签后面第一个数」这种朴素切法一定会错位。

**所以这里按字符坐标还原。** pypdfium2 能给出每个字符的外框，
于是可以先把文字层还原成**视觉行**（按 y 聚类），再把每行切成带 x 区间的
**词元**。剩下的「哪一列是哪一列」交给 :mod:`app.taxdecl.forms` 的行次口径表
去定 —— 那里说的是「栏次 1 有四格，前两格是本期」，与本模块无关。

本模块只做「文字 → 行 → 词元」，不含任何税务口径知识。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Iterator

from app.core.text_clean import scrub_control_chars

try:  # pragma: no cover - 运行环境通过 requirements 安装
    import pypdfium2 as pdfium
except ImportError:  # pragma: no cover
    pdfium = None


#: 同一个视觉行内，两个字符的 y 中心相差多少以内算同一行（PDF 点）。
#:
#: 中文与数字的字高不同（数字矮一些），y 中心会差几个点；4 点能容下这种
#: 差异，又不至于把相邻的两行并成一行（表格行高通常 12 点以上）。
_LINE_TOLERANCE = 4.0

#: 词元之间的空白：PDF 文字层里用来分隔「标签 / 栏次 / 金额」。
#:
#: **不包含 U+00A0（不换行空格）** —— 它在申报表里当普通空格用
#: （「1 营业收入」），但排版上仍然分隔两个字段，所以要算作空白。
_SPACE = " \t\u00a0"


@dataclass(frozen=True)
class Token:
    """一行里的一个词元（中文标签通常整段是一个词元）。"""

    text: str
    x0: float
    x1: float
    y0: float
    y1: float

    @property
    def cx(self) -> float:
        """水平中心 —— 用来判断「落在哪一列」。"""
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2


@dataclass(frozen=True)
class Line:
    """一个视觉行。"""

    tokens: tuple[Token, ...]

    @property
    def text(self) -> str:
        return "".join(t.text for t in self.tokens)

    def find(self, needle: str) -> Token | None:
        """按子串找词元（标签匹配用）。"""
        for t in self.tokens:
            if needle in t.text:
                return t
        return None

    def after(self, token: Token) -> list[Token]:
        """取某个词元**之后**（按 x）的词元 —— 栏次与金额都在标签右边。"""
        return [t for t in self.tokens if t.x0 >= token.x1 - 0.5]

    def before(self, token: Token) -> list[Token]:
        return [t for t in self.tokens if t.x1 <= token.x0 + 0.5]


def _char_boxes(tp) -> list[tuple[float, float, float, float]]:
    n = tp.count_chars()
    boxes: list[tuple[float, float, float, float]] = []
    for i in range(n):
        try:
            box = tp.get_charbox(i)
        except Exception:  # pragma: no cover - 个别字形取不到外框
            box = (0.0, 0.0, 0.0, 0.0)
        boxes.append((box[0], box[1], box[2], box[3]))
    return boxes


def _tokens_of(chars: list[tuple[str, tuple[float, float, float, float]]]) -> list[Token]:
    """把字符流切成词元：连续非空白字符算一个词元。"""
    out: list[Token] = []
    buf: list[tuple[str, tuple[float, float, float, float]]] = []

    def flush() -> None:
        if not buf:
            return
        text = "".join(c for c, _ in buf)
        x0 = min(b[0] for _, b in buf)
        x1 = max(b[2] for _, b in buf)
        y0 = min(b[1] for _, b in buf)
        y1 = max(b[3] for _, b in buf)
        out.append(Token(text, x0, x1, y0, y1))
        buf.clear()

    for ch, box in chars:
        if ch in _SPACE:
            flush()
            continue
        if ch in "\r\n":
            flush()
            continue
        buf.append((ch, box))
    flush()
    return out


def _page_lines(tp) -> list[Line]:
    raw = tp.get_text_range() or ""
    raw = scrub_control_chars(raw)
    boxes = _char_boxes(tp)
    if len(boxes) != len(raw):
        # 理论上等长；真不等长就按短的来，绝不猜。
        raw = raw[: len(boxes)]

    # **用 PDFium 自己的换行符切行，不用 y 聚类。**
    #
    # 为什么不按 y 聚类：逗号、句号是**基线对齐**的小字形，它们的外框中心
    # 比同行的数字低好几个点。按 y 聚类会把「9,356.44」里的逗号甩到另一
    # 行去，数字被劈成两半 —— 而逗号是金额唯一的千分位标记，劈开就再也
    # 认不出这是金额。
    #
    # PDFium 吐出来的文字流本来就带着 \r\n，位置与视觉行一致，
    # 直接用它切行最省事也最准。
    rows: list[list[tuple[str, tuple[float, float, float, float]]]] = [[]]
    for ch, box in zip(raw, boxes):
        if ch in "\r\n":
            rows.append([])
            continue
        rows[-1].append((ch, box))

    lines: list[Line] = []
    for row in rows:
        if not row:
            continue
        toks = _tokens_of(row)
        if toks:
            lines.append(Line(tuple(toks)))
    return lines


def extract_lines(pdf_path: str) -> list[Line]:
    """整份 PDF 的视觉行（按页、页内自上而下）。"""
    if pdfium is None:  # pragma: no cover
        raise RuntimeError("缺少 pypdfium2 依赖，请安装后再解析申报表")
    doc = pdfium.PdfDocument(pdf_path)
    out: list[Line] = []
    try:
        for index in range(len(doc)):
            page = doc[index]
            tp = page.get_textpage()
            try:
                out.extend(_page_lines(tp))
            finally:
                try:
                    tp.close()
                except Exception:  # pragma: no cover
                    pass
    finally:
        doc.close()
    return out


def iter_lines(pdf_path: str) -> Iterator[Line]:  # pragma: no cover - 便利函数
    yield from extract_lines(pdf_path)


def all_text(pdf_path: str) -> str:
    """纯文本（调试用；与 :func:`extract_lines` 同源）。"""
    return "\n".join(line.text for line in extract_lines(pdf_path))


def money_tokens(line: Line) -> list[Token]:
    """这一行里像「金额」的词元（千分位 + 两位小数）。"""
    return [t for t in line.tokens if is_money(t.text)]


def is_money(text: str) -> bool:
    """是不是金额：可选负号、千分位、**必须两位小数**。

    为什么要两位小数：栏次是纯整数（``1``、``20=15-16``），税率是百分比
    （``25.00%`` 里带 %），只有金额是「列至角分」的两位小数。用「必须带
    小数点」这一条就把栏次挡在外面了，不用另写栏次判据。

    ``0.25`` 这种也认（税率行），所以取数时仍要按行次排除不该算的行。
    """
    s = (text or "").strip().replace(",", "")
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    if s.startswith("-"):
        s = s[1:]
    if s.count(".") != 1:
        return False
    whole, frac = s.split(".")
    return whole.isdigit() and len(frac) == 2 and whole != ""


def dash_tokens(line: Line) -> list[Token]:
    """空栏（申报表用「——」表示本栏不适用）。"""
    return [t for t in line.tokens if t.text.strip("—-–－") == "" and t.text.strip()]


def iter_pages_lines(pdf_path: str) -> Iterable[list[Line]]:  # pragma: no cover
    yield from ()
