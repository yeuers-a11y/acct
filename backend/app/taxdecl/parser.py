"""把申报表 PDF 解析成「哪张表、哪个属期、每个行次多少钱」。

解析分三步：

1. **切段**：申报表一份 PDF 里常常有好几张表单（年报里就有 A000000、
   A100000、A105000、A106000……），先按「表单编号 A100000」和「增值税表标题」
   把文字层切成若干段，每段是一张表。
2. **认表**：每段按 :mod:`app.taxdecl.forms` 的行次口径表找行；
   找得到就说明这张表在这份文件里。
3. **取数**：按行的口径（本期/累计/全年）把格子里的数字取出来。

**取不到就报出来，不猜。** 每一张表都会带一条 ``warnings``，写明哪一行没抽到；
界面把它显示成「这份申报表有 N 行没能读出来」，而不是假装它就是 0 ——
申报表读错数比读不到更危险。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Iterable

from app.taxdecl import forms as F
from app.taxdecl.pdftext import Line, Token, extract_lines, is_money

#: 「——」「--」这类空栏
_DASH = {"——", "--", "—", "－", "-", "―"}


@dataclass
class FiledValue:
    """一个申报口径下的数。"""

    code: str
    name: str
    #: 本期数（增值税表的「本期数」栏）
    current: Decimal | None = None
    #: 本年累计（增值税表的「本年累计」栏、所得税预缴表的唯一一列）
    ytd: Decimal | None = None
    #: 全年数（所得税年报的唯一一列）
    annual: Decimal | None = None


@dataclass
class ParsedForm:
    """一段 = 一张表。"""

    form: str
    title: str
    period_start: date | None = None
    period_end: date | None = None
    values: dict[str, FiledValue] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return F.FORM_NAMES.get(self.form, self.form)


@dataclass
class ParsedDeclaration:
    """一份申报文件。"""

    filename: str
    forms: list[ParsedForm] = field(default_factory=list)
    taxpayer: str | None = None
    tax_no: str | None = None
    warnings: list[str] = field(default_factory=list)

    def form(self, code: str) -> ParsedForm | None:
        for f in self.forms:
            if f.form == code:
                return f
        return None


# --------------------------------------------------------------------------
# 切段
# --------------------------------------------------------------------------

#: 表单编号：A + 6 位数字（A100000 / A201020 …）。
_FORM_CODE_RE = re.compile(r"^A\d{6}")

#: 增值税那几页的标题（它们没有表单编号）。
_VAT_TITLE = "增值税及附加税费申报表"


@dataclass
class _Segment:
    title: str
    start: int
    end: int


def _segment_key(text: str) -> str | None:
    """这一行是不是某张表的标题？是的话返回表型。"""
    m = _FORM_CODE_RE.match(text)
    if m:
        code = m.group(0)
        if code == "A200000":
            return F.CIT_PREPAY
        if code == "A100000":
            return F.CIT_ANNUAL
        return None  # 其它表单编号：不是我们要比的那几张
    if _VAT_TITLE in text:
        # 一般纳税人的表**按月**申报，行次也与小规模表不同。当成小规模季度表
        # 入库，缺表核对会按「每季一张」去催 —— 那种账根本没有季度表可交，
        # 催出来的全是假的。认不出来，好过认成一张算错的表。
        if "一般纳税人适用" in text:
            return None
        return F.VAT_SME
    return None


def _segments(lines: list[Line]) -> list[tuple[str, int, int]]:
    """把行切成若干段，返回 (表型, 起始行号, 结束行号)。"""
    marks: list[tuple[str, int]] = []
    for i, line in enumerate(lines):
        key = _segment_key(line.text)
        if key:
            marks.append((key, i))
    if not marks:
        return []
    out = []
    for idx, (key, start) in enumerate(marks):
        end = marks[idx + 1][1] if idx + 1 < len(marks) else len(lines)
        out.append((key, start, end))
    return out


# --------------------------------------------------------------------------
# 取数
# --------------------------------------------------------------------------

def _find_anchor(lines: Iterable[Line], labels: str | tuple[str, ...]) -> tuple[Line, Token] | None:
    """找行内锚点。

    四级匹配，**先全表扫完一级再扫下一级**：

    1. **完全相等** —— 增值税表里「本期应纳税额」与「本期应纳税额减征额」
       两行，用「开头」匹配会挑中后一行，所以完全相等必须先试。
    2. **以它开头** —— 所得税表的项目名后面常跟公式
       （「实际利润额（3+4-5-6-7-8-9）…」）。
    3. **以它结尾** —— 增值税表的小标题带序号前缀
       （「（一）应征增值税不含税销售额（3%征收率）」）。
    4. **包含** —— 兜底。

    只在**同一张表的文字段**里找（见 :func:`_segments`），所以宽松匹配
    不会串到别的表上去。
    """
    if isinstance(labels, str):
        labels = (labels,)
    lines = list(lines)
    for test in (
        lambda t, lb: t == lb,
        lambda t, lb: t.startswith(lb),
        lambda t, lb: t.endswith(lb),
        lambda t, lb: lb in t,
    ):
        for label in labels:
            for line in lines:
                for tok in line.tokens:
                    if test(tok.text, label):
                        return line, tok
    return None


def _cells_after(line: Line, anchor: Token) -> list[Token]:
    """锚点右边的「金额格 / 空栏格」，按 **x 从左到右** 排序。

    两个都不能信 PDF 文字层的绘制顺序：正常文件从左到右，但个别导出工具
    先画右列。所以「哪些词元算右边」按 x 判定（「在锚点右边」），「顺序」
    也按 x 排 —— 这样「前半本期、后半累计」的切分才与视觉一致。
    """
    out = []
    for tok in sorted(line.after(anchor), key=lambda t: t.x0):
        if is_money(tok.text):
            out.append(tok)
        elif tok.text.strip() in _DASH:
            out.append(tok)
    return out


def _to_decimal(tok: Token) -> Decimal | None:
    if tok.text.strip() in _DASH:
        return None
    s = tok.text.replace(",", "").strip()
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    try:
        return Decimal(s)
    except Exception:
        return None


def _split_cells(cells: list[Token], kind: str) -> tuple[Decimal | None, Decimal | None]:
    """按行的口径把格子切成 (本期, 累计)。"""
    values = [_to_decimal(c) for c in cells]
    if kind in ("ytd", "annual"):
        return None, values[0] if values else None
    # current_ytd：格子数偶数 → 前半本期、后半累计
    if not values:
        return None, None
    if len(values) % 2 == 1:
        # 奇数格切不出两半；取第一格当累计只会静默错位。调用方
        # （_extract_rows）已经挡掉这种行，这里再兜一层。
        return None, None
    half = len(values) // 2
    current = _sum(values[:half])
    ytd = _sum(values[half:])
    return current, ytd


def _sum(values: list[Decimal | None]) -> Decimal | None:
    """求和；整段都是空栏则返回 None（「本栏不适用」不是 0）。"""
    if all(v is None for v in values):
        return None
    total = Decimal("0")
    for v in values:
        total += v or Decimal("0")
    return total


def _extract_rows(lines: list[Line], form: str) -> tuple[dict[str, FiledValue], list[str]]:
    values: dict[str, FiledValue] = {}
    warnings: list[str] = []
    for spec in F.FORM_ROWS.get(form, ()):
        hit = _find_anchor(lines, spec.label)
        if hit is None:
            # optional 的行（年报里的研发费用、其他收益）在**小企业版本**的
            # 申报表上根本没有这一行 —— 那不是「没读出来」，是「表上没有」。
            # 报出来就成了每次都有的假警报，真出事时反而看不见。
            if not spec.optional:
                warnings.append(f"未找到「{spec.name}」这一行")
            continue
        line, anchor = hit
        cells = _cells_after(line, anchor)
        if not cells:
            warnings.append(f"「{spec.name}」这一行没读到金额")
            continue
        # 格子数必须与口径吻合：增值税行 4 格（本期两列+累计两列）或 2 格
        # （本期+累计）；预缴/年报 1 格。数量不对说明某一格空白或被拆散，
        # 这时按顺序切会静默错位（本期丢、累计取到本期），宁可不取。
        expected = (1,) if spec.kind in ("ytd", "annual") else (2, 4)
        if len(cells) not in expected:
            warnings.append(
                f"「{spec.name}」这一行的金额格数异常（{len(cells)} 格），未取值")
            continue
        current, ytd = _split_cells(cells, spec.kind)
        annual = None
        if spec.kind == "annual":
            annual = ytd
            ytd = None
        values[spec.code] = FiledValue(
            code=spec.code, name=spec.name, current=current, ytd=ytd, annual=annual,
        )
    return values, warnings


# --------------------------------------------------------------------------
# 属期与纳税人
# --------------------------------------------------------------------------

_PERIOD_CN = re.compile(
    r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*至\s*"
    r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"
)
_PERIOD_ISO = re.compile(
    r"(\d{4})-(\d{1,2})-(\d{1,2})\s*至\s*(\d{4})-(\d{1,2})-(\d{1,2})"
)


def _parse_period(text: str) -> tuple[date | None, date | None]:
    m = _PERIOD_CN.search(text)
    if m:
        y1, m1, d1, y2, m2, d2 = (int(x) for x in m.groups())
        try:
            return date(y1, m1, d1), date(y2, m2, d2)
        except ValueError:
            return None, None
    m = _PERIOD_ISO.search(text)
    if m:
        y1, m1, d1, y2, m2, d2 = (int(x) for x in m.groups())
        try:
            return date(y1, m1, d1), date(y2, m2, d2)
        except ValueError:
            return None, None
    return None, None


_NAME_RE = re.compile(r"纳税人名称(?:（公章）)?\s*[：:]\s*(.+?)(?:金额单位|$)")
_TAXNO_RE = re.compile(r"纳税人识别号(?:（统一社会信用代码）)?\s*[：:]\s*([0-9A-Za-z]+)")


def _parse_header(lines: list[Line]) -> tuple[str | None, str | None]:
    """纳税人名称与识别号。

    扫全文，不只看开头几十行：年报的封面页可能排在第 2/4/6 页，唯一有
    纳税人字段的就是那一页。
    """
    name = None
    tax_no = None
    for line in lines:
        if name is None:
            m = _NAME_RE.search(line.text)
            if m:
                name = m.group(1).strip()
        if tax_no is None:
            m = _TAXNO_RE.search(line.text)
            if m:
                tax_no = m.group(1).strip()
    return name, tax_no


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------

def parse_declaration(pdf_path: str, filename: str = "") -> ParsedDeclaration:
    """解析一份申报表 PDF。"""
    return parse_lines(extract_lines(pdf_path), filename or pdf_path)


def parse_lines(lines: list[Line], filename: str = "") -> ParsedDeclaration:
    """从已经抽好的文字行里解析（与 PDF 无关，便于单测）。"""
    out = ParsedDeclaration(filename=filename)
    out.taxpayer, out.tax_no = _parse_header(lines)

    # 属期：整份文件取第一个（附列资料页会重复一遍）
    period_start = period_end = None
    for line in lines:
        period_start, period_end = _parse_period(line.text)
        if period_start:
            break

    segments = _segments(lines)
    if not segments:
        out.warnings.append("没认出这是什么申报表")
        return out

    seen_forms: set[str] = set()
    for key, start, end in segments:
        # 同一张表在 PDF 里出现两次（年报的封面清单页、增值税的附列资料页）
        # 只取第一段有值的，避免同一文件落出两行同表存档。
        if key in seen_forms:
            continue
        chunk = lines[start:end]
        values, warnings = _extract_rows(chunk, key)
        if not values:
            continue
        form = ParsedForm(form=key, title=chunk[0].text[:60],
                          period_start=period_start, period_end=period_end)
        form.values = values
        form.warnings = warnings
        out.forms.append(form)
        seen_forms.add(key)

    if not out.forms:
        out.warnings.append("这份文件里没有找到可识别的申报表")
    return out
