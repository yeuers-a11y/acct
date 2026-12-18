"""周期记账的变量引擎与凭证构造（原生形态）。

**它从前是一个插件**（``plugins/com.cwq.periodic``），2026-11-22 内化进宿主 ——
这些用例跟着搬到 ``app.periodic.service`` 上：**纯函数没改一行**，改的只有
「从哪儿导入」。
"""
from decimal import Decimal

import pytest

from app.periodic import service as plugin


def _values(year, month, rule=None, voucher_date=None):
    return {item["name"]: item["value"]
            for item in plugin._variable_catalog(year, month, rule, voucher_date)}


def _rule(entries=None, **extra):
    row = {
        "id": 1,
        "name": "养老保险",
        "day_of_month": 25,
        "entries": entries or [],
        "remark": "",
        "attachments": 1,
    }
    row.update(extra)
    return row


# ---------------------------------------------------------------------------
# 变量表
# ---------------------------------------------------------------------------

def test_catalog_covers_month_year_and_context():
    values = _values(2026, 3)
    assert values["本月"] == "202603"
    assert values["本月起"] == "20260301"
    assert values["本月止"] == "20260331"
    assert values["本月区间"] == "20260301-20260331"
    assert values["上月"] == "202602"
    assert values["上月区间"] == "20260201-20260228"
    assert values["下月"] == "202604"
    assert values["上上月"] == "202601"
    assert values["本年"] == "2026"
    assert values["本年区间"] == "20260101-20261231"
    assert values["去年"] == "2025"
    assert values["期间"] == "2026年3月"
    assert values["上月期间"] == "2026年2月"


def test_catalog_crosses_year_boundary():
    values = _values(2026, 1)
    assert values["上月"] == "202512"
    assert values["上月区间"] == "20251201-20251231"
    assert values["上月期间"] == "2025年12月"
    assert values["去年"] == "2025"


def test_catalog_handles_leap_february():
    assert _values(2028, 3)["上月区间"] == "20280201-20280229"
    assert _values(2026, 3)["上月区间"] == "20260201-20260228"


def test_catalog_adds_voucher_and_rule_context():
    when = plugin._resolve_day(2026, 3, 31)
    values = _values(2026, 3, {"name": "办公室租金"}, when)
    assert values["规则名"] == "办公室租金"
    assert values["凭证日期"] == "2026-03-31"
    assert values["凭证年月日"] == "20260331"


def test_catalog_every_entry_has_name_value_and_description():
    for item in plugin._variable_catalog(2026, 3):
        assert item["name"]
        assert "value" in item
        assert item["desc"]


# ---------------------------------------------------------------------------
# 模板解析
# ---------------------------------------------------------------------------

def test_resolve_replaces_known_variables():
    values = _values(2026, 3)
    text, unknown = plugin._resolve_template("养老保险费{本月区间}", values)
    assert text == "养老保险费20260301-20260331"
    assert unknown == []


def test_resolve_handles_previous_month_range():
    """用户提的场景：3 月交上个月的个税。"""
    values = _values(2026, 3)
    text, _ = plugin._resolve_template("个人所得税{上月区间}", values)
    assert text == "个人所得税20260201-20260228"


def test_resolve_keeps_unknown_variables_and_reports_them():
    values = _values(2026, 3)
    text, unknown = plugin._resolve_template("摘要{上月区間}", values)
    assert text == "摘要{上月区間}"
    assert unknown == ["上月区間"]


def test_resolve_tolerates_literal_braces():
    values = _values(2026, 3)
    text, unknown = plugin._resolve_template("金额 {} 元", values)
    assert text == "金额 {} 元"
    assert unknown == []


# ---------------------------------------------------------------------------
# 凭证构造：变量真的进凭证
# ---------------------------------------------------------------------------

def _draft(row, year, month):
    resolved = {"1001": 11, "1002": 12}
    draft, problem, warnings = plugin._build_draft(None, row, resolved, year, month)
    assert problem == ""
    return draft, warnings


@pytest.mark.parametrize(("raw", "expected"), [
    ("坏", []),
    (123, []),
    ({"code": "1001"}, []),
    (["坏", None, {"code": "1001", "direction": "DEBIT",
                   "amount": "100.00", "summary": ""}],
     [{"code": "1001", "direction": "DEBIT",
       "amount": "100.00", "summary": ""}]),
])
def test_规则展示只保留对象分录(raw, expected):
    assert plugin._present({"id": 1, "entries": raw})["entries"] == expected


class _SubjectCtx:
    def subject_read(self, book_id, year=None):
        return [
            {"code": "1001", "id": 11, "name": "库存现金",
             "active": True, "is_leaf": True},
            {"code": "1002", "id": 12, "name": "银行存款",
             "active": True, "is_leaf": True},
        ]


@pytest.mark.parametrize(("dirty_entries", "has_draft"), [
    ("坏", False),
    (123, False),
    ({"code": "1001"}, False),
    (["坏", None,
      {"code": "1001", "direction": "DEBIT", "amount": "100.00", "summary": ""},
      {"code": "1002", "direction": "CREDIT", "amount": "100.00", "summary": ""}],
     True),
])
def test_科目解析与草稿构造容错脏分录(dirty_entries, has_draft):
    resolved, problems = plugin._resolve_subjects(
        _SubjectCtx(), 7, [{"id": 1, "entries": dirty_entries}], 2026)
    draft, problem, warnings = plugin._build_draft(
        None, _rule(entries=dirty_entries), resolved, 2026, 3)

    assert problems == []
    assert isinstance(warnings, list)
    if has_draft:
        assert draft is not None
        assert [entry["subject_id"] for entry in draft["entries"]] == [11, 12]
        assert [(entry["direction"], entry["amount"])
                for entry in draft["entries"]] == [("DEBIT", "100.00"),
                                                   ("CREDIT", "100.00")]
    else:
        assert resolved == {}
        assert draft is None
        assert "分录" in problem


def test_build_draft_expands_variables_into_entry_summary():
    row = _rule(entries=[
        {"code": "1001", "direction": "DEBIT", "amount": "100.00",
         "summary": "养老保险费{本月区间}"},
        {"code": "1002", "direction": "CREDIT", "amount": "100.00",
         "summary": "养老保险费{本月区间}"},
    ])
    draft, warnings = _draft(row, 2026, 3)
    assert draft["entries"][0]["summary"] == "养老保险费20260301-20260331"
    assert draft["entries"][1]["summary"] == "养老保险费20260301-20260331"
    assert warnings == []


def test_build_draft_expands_variables_into_remark():
    row = _rule(entries=[
        {"code": "1001", "direction": "DEBIT", "amount": "100.00", "summary": ""},
        {"code": "1002", "direction": "CREDIT", "amount": "100.00", "summary": ""},
    ], remark="缴{上月区间}社保")
    draft, warnings = _draft(row, 2026, 3)
    assert draft["remark"] == "缴20260201-20260228社保"
    assert warnings == []


def test_build_draft_keeps_auto_summary_when_summary_is_blank():
    row = _rule(entries=[
        {"code": "1001", "direction": "DEBIT", "amount": "100.00", "summary": ""},
        {"code": "1002", "direction": "CREDIT", "amount": "100.00", "summary": ""},
    ])
    draft, _ = _draft(row, 2026, 3)
    assert draft["entries"][0]["summary"] == "2026年3月 养老保险"


def test_build_draft_warns_about_unknown_variable_but_still_builds():
    row = _rule(entries=[
        {"code": "1001", "direction": "DEBIT", "amount": "100.00", "summary": "社保{上月区間}"},
        {"code": "1002", "direction": "CREDIT", "amount": "100.00", "summary": ""},
    ])
    draft, warnings = _draft(row, 2026, 3)
    assert draft["entries"][0]["summary"] == "社保{上月区間}"
    assert len(warnings) == 1
    assert "上月区間" in warnings[0]


def test_build_draft_variables_follow_the_posted_month_not_today():
    """补记 2 月时，{上月区间} 指 1 月 —— 跟着要记的那个月走，不跟着今天走。

    否则 4 月补记 2 月的凭证，摘要会和当初 2 月自动生成的那张对不上。
    """
    row = _rule(entries=[
        {"code": "1001", "direction": "DEBIT", "amount": "100.00", "summary": "{本月区间}"},
        {"code": "1002", "direction": "CREDIT", "amount": "100.00", "summary": "{上月区间}"},
    ])
    february, _ = _draft(row, 2026, 2)
    assert february["entries"][0]["summary"] == "20260201-20260228"
    assert february["entries"][1]["summary"] == "20260101-20260131"


def test_build_draft_truncates_expanded_summary():
    row = _rule(entries=[
        {"code": "1001", "direction": "DEBIT", "amount": "100.00", "summary": "{本月区间}"},
        {"code": "1002", "direction": "CREDIT", "amount": "100.00", "summary": ""},
    ])
    row["entries"][0]["summary"] = "x" * 250 + "{本月区间}"
    draft, _ = _draft(row, 2026, 3)
    assert len(draft["entries"][0]["summary"]) <= plugin.ENTRY_SUMMARY_MAX


@pytest.mark.parametrize("entries, reason", [
    # 科目在目标账套里解析不出来（停用、删掉、或本来就是别的账套的编码）——
    # 这是最常撞上的一条：规则能存下来，试算时就该说「跳过了」，
    # 而不是让 /preview 整个 500。
    ([{"code": "9999", "direction": "DEBIT", "amount": "100.00"},
      {"code": "9998", "direction": "CREDIT", "amount": "100.00"}],
     "分录的科目都没有解析成功"),
    # 有一条解析不出来，剩下的就不平了：同样得回一句能看懂的跳过原因。
    ([{"code": "9999", "direction": "DEBIT", "amount": "100.00"},
      {"code": "1002", "direction": "CREDIT", "amount": "100.00"}],
     "不相等"),
    ([{"code": "1001", "direction": "DEBIT", "amount": "abc"},
      {"code": "1002", "direction": "CREDIT", "amount": "100.00"}],
     "没有有效金额"),
])
def test_build_draft_reports_bad_rule_as_a_three_tuple(entries, reason):
    """草稿建不出来时也要回三元组：调用方按下标解包，少一个就是 500。"""
    draft, problem, warnings = plugin._build_draft(None, _rule(entries=entries),
                                                   {"1001": 11, "1002": 12}, 2026, 3)
    assert draft is None
    assert reason in problem
    assert warnings == []


# ---------------------------------------------------------------------------
# /variables 接口
# ---------------------------------------------------------------------------

class _FakeRegistrar:
    def __init__(self):
        self.routes = {}
        self.hooks = {}
        self.tasks = {}

    def get(self, path, endpoint):
        self.routes[("GET", path)] = endpoint

    def post(self, path, endpoint):
        self.routes[("POST", path)] = endpoint

    def hook(self, name, handler):
        self.hooks[name] = handler

    def task(self, name, handler):
        self.tasks[name] = handler


class _FakeCtx:
    pass


def _variables_endpoint():
    registrar = _FakeRegistrar()
    plugin.register(registrar)
    assert ("POST", "/variables") in registrar.routes
    endpoint = registrar.routes[("POST", "/variables")]
    return lambda payload: endpoint(payload, ctx=_FakeCtx())


def test_variables_endpoint_returns_catalog_and_resolution():
    endpoint = _variables_endpoint()
    data = endpoint({"year": 2026, "month": 3, "template": "费{上月区间}"})
    assert data["year"] == 2026
    assert data["month"] == 3
    assert data["resolved"] == "费20260201-20260228"
    assert data["unknown"] == []
    names = {item["name"] for item in data["variables"]}
    assert "本月区间" in names
    assert "上月区间" in names


def test_variables_endpoint_reports_unknown_variable():
    endpoint = _variables_endpoint()
    data = endpoint({"year": 2026, "month": 3, "template": "{不存在}"})
    assert data["resolved"] == "{不存在}"
    assert data["unknown"] == ["不存在"]


def test_variables_endpoint_defaults_to_current_month():
    endpoint = _variables_endpoint()
    data = endpoint({"template": "{本月}"})
    today = plugin._today()
    assert data["year"] == today.year
    assert data["month"] == today.month


def test_variables_endpoint_includes_rule_context():
    endpoint = _variables_endpoint()
    data = endpoint({"year": 2026, "month": 3, "day_of_month": 25,
                     "rule_name": "办公室租金", "template": "{凭证日期}"})
    assert data["resolved"] == "2026-03-25"
    values = {item["name"]: item["value"] for item in data["variables"]}
    assert values["规则名"] == "办公室租金"


def test_variables_endpoint_rejects_bad_day():
    endpoint = _variables_endpoint()
    with pytest.raises(Exception):
        endpoint({"year": 2026, "month": 3, "day_of_month": 40})


# ---------------------------------------------------------------------------
# 端到端：走宿主自己的 HTTP 路由
#
# 上面那些用例直接调业务函数，绕过了路由装配、body 分发与授权那道门。这一段走
# 真实的路：``POST /api/periodic/variables``，**带着宿主自己的授权**。
# ---------------------------------------------------------------------------

@pytest.fixture
def periodic(db, admin_user):
    """宿主自己的周期记账前缀，并给这个账号开通授权。"""
    from app.periodic.access import grant_periodic_access

    grant_periodic_access(db, admin_user.id, granted_by=admin_user.id)
    return "/api/periodic"


def test_variables_over_http(periodic, client, auth):
    response = client.post(periodic + "/variables", headers=auth,
                           json={"year": 2026, "month": 3, "template": "养老保险费{本月区间}"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["resolved"] == "养老保险费20260301-20260331"
    assert data["unknown"] == []
    names = {item["name"] for item in data["variables"]}
    assert {"本月区间", "上月区间"} <= names
    # 凭证日期、规则名是**规则上下文**里的变量：不带规则来问，就不该出现在清单里。
    assert "凭证日期" not in names

    with_rule = client.post(periodic + "/variables", headers=auth,
                            json={"year": 2026, "month": 3, "day_of_month": 25,
                                  "rule_name": "养老保险", "template": "{凭证日期}"})
    assert with_rule.status_code == 200, with_rule.text
    assert with_rule.json()["resolved"] == "2026-03-25"


def test_unknown_variable_over_http(periodic, client, auth):
    response = client.post(periodic + "/variables", headers=auth,
                           json={"year": 2026, "month": 3, "template": "社保{上月区間}"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["resolved"] == "社保{上月区間}"
    assert data["unknown"] == ["上月区間"]


def test_without_grant_the_route_is_not_there(client, auth):
    """没授权 = 这个功能不存在（404），不是 403 —— 与共享卡同一个口径。"""
    response = client.post("/api/periodic/variables", headers=auth,
                           json={"year": 2026, "month": 3, "template": "x"})
    assert response.status_code == 404, response.text


# ---------------------------------------------------------------------------
# 编号边界
# ---------------------------------------------------------------------------

HUGE = 2_147_483_648


def _rule_payload(book, **extra):
    return {
        "book_id": book.id, "name": "办公室租金", "day_of_month": 5,
        "entries": [
            {"code": "560207", "direction": "DEBIT", "summary": "", "amount": "1000"},
            {"code": "1002", "direction": "CREDIT", "summary": "", "amount": "1000"},
        ],
        "remark": "", "attachments": 0, "enabled": True,
        "start_label": "2026-01", "end_label": "", "note": "",
        **extra,
    }


def _plan_payload(book, **extra):
    return {
        "book_id": book.id, "name": "软件使用费", "total_amount": "3600",
        "period_count": 12, "start_label": "2026-01", "day_of_month": 1,
        "debit_code": "560211", "credit_code": "1801", "summary": "",
        "remark": "", "attachments": 1, "enabled": True,
        **extra,
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [("start_label", "0000-01"), ("end_label", "3000-01")],
)
def test_规则起止年月遵守执行年份范围(
        periodic, client, auth, book, field, value):
    response = client.post(
        periodic + "/rules",
        headers=auth,
        json=_rule_payload(book, **{field: value}),
    )

    assert response.status_code == 422, response.text
    assert "年份要在 1970 到 2999 之间" in response.text


@pytest.mark.parametrize("label", ["1970-01", "2999-12"])
def test_规则起止年月保留合法边界(label):
    assert plugin._label(label, "起始年月") == label


@pytest.mark.parametrize(
    ("converter", "payload"),
    [
        (plugin._db_id, float("inf")),
        (plugin._year_month, {"year": float("inf"), "month": 1}),
        (plugin._clean_rule, {
            "name": "无穷日期", "day_of_month": float("inf"), "entries": [],
        }),
        (plugin._clean_plan, {
            "name": "无穷期数", "total_amount": "100",
            "period_count": float("inf"), "start_label": "2026-01",
            "day_of_month": 1, "debit_code": "560207",
            "credit_code": "1002",
        }),
    ],
)
def test_周期记账拒绝无穷数值(converter, payload):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught:
        converter(payload)

    assert caught.value.status_code == 422


@pytest.mark.parametrize("amount", [
    "1e1000",
    "1e999999",
    "1e999999999999999999",
])
def test_周期记账拒绝超出量级的指数金额(amount):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught:
        plugin._clean_rule({
            "name": "超大金额",
            "day_of_month": 1,
            "entries": [
                {"code": "560207", "direction": "DEBIT", "amount": amount},
                {"code": "1002", "direction": "CREDIT", "amount": amount},
            ],
            "start_label": "2026-01",
        })

    assert caught.value.status_code == 422
    assert "金额过大" in caught.value.detail


def test_摊销计划拒绝超出量级的指数金额():
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught:
        plugin._clean_plan({
            "name": "超大摊销",
            "total_amount": "1e1000",
            "period_count": 12,
            "start_label": "2026-01",
            "day_of_month": 1,
            "debit_code": "560211",
            "credit_code": "1801",
        })

    assert caught.value.status_code == 422
    assert "金额过大" in caught.value.detail


def test_脏台账中的无穷摊销期数按零处理():
    assert plugin._amort_periods({"period_count": float("inf")}) == 0


def test_规则列表容错脏分录(periodic, client, auth, db, book):
    from app.models.periodic import PeriodicRule

    created = client.post(periodic + "/rules", headers=auth,
                          json=_rule_payload(book))
    assert created.status_code == 200, created.text
    row = db.get(PeriodicRule, created.json()["id"])
    valid = {"code": "1001", "direction": "DEBIT",
             "amount": "100.00", "summary": ""}
    row.entries = ["坏", None, valid]
    db.commit()

    response = client.get(periodic + "/rules", headers=auth,
                          params={"book_id": book.id})

    assert response.status_code == 200, response.text
    target = next(item for item in response.json()["rules"]
                  if item["id"] == row.id)
    assert target["entries"] == [valid]


def test_预览容错脏分录并保持摘要对齐(periodic, client, auth, db, book):
    from app.models.periodic import PeriodicRule

    created = client.post(periodic + "/rules", headers=auth,
                          json=_rule_payload(book))
    assert created.status_code == 200, created.text
    row = db.get(PeriodicRule, created.json()["id"])
    original = list(row.entries)
    row.entries = ["坏", None, *original]
    db.commit()

    response = client.post(
        periodic + "/preview", headers=auth,
        json={"book_id": book.id, "year": 2026, "month": 1})

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["plans"]) == 1
    assert [entry["code"] for entry in body["plans"][0]["entries"]] == [
        "560207", "1002"]


def test_预览容错标量分录(periodic, client, auth, db, book):
    from app.models.periodic import PeriodicRule

    created = client.post(periodic + "/rules", headers=auth,
                          json=_rule_payload(book))
    assert created.status_code == 200, created.text
    row = db.get(PeriodicRule, created.json()["id"])
    row.entries = 123
    db.commit()

    response = client.post(
        periodic + "/preview", headers=auth,
        json={"book_id": book.id, "year": 2026, "month": 1})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["plans"] == []
    assert body["skipped"][0]["reason"] == "分录的科目都没有解析成功"


def test_周期记账路径与查询编号越界在请求层拒绝(periodic, client, auth, book):
    """规则/计划/台账编号与查询里的账套编号越界时返回参数校验 422。"""
    for url in (
        f"/rules/{HUGE}/delete",
        f"/plans/{HUGE}/delete",
        f"/runs/{HUGE}/undo",
        f"/amort/runs/{HUGE}/undo",
    ):
        response = client.post(periodic + url, headers=auth,
                               json={"book_id": book.id})
        assert response.status_code == 422, (url, response.status_code, response.text[:200])
        assert isinstance(response.json().get("detail"), list), (url, response.json())

    query = client.get(periodic + "/rules", headers=auth,
                       params={"book_id": HUGE})
    assert query.status_code == 422, query.text
    assert isinstance(query.json().get("detail"), list), query.json()


def test_周期记账请求体编号与筛选编号越界被拒绝(
        periodic, client, auth, book):
    """更新规则/计划时请求体里的 id，以及试算/执行筛选编号越界返回 422。"""
    for url, payload in (
        ("/rules", _rule_payload(book, id=HUGE)),
        ("/plans", _plan_payload(book, id=HUGE)),
    ):
        response = client.post(periodic + url, headers=auth, json=payload)
        assert response.status_code == 422, (
            url, response.status_code, response.text[:200])

    for url, key in (
        ("/preview", "rule_ids"),
        ("/run", "rule_ids"),
        ("/amort/preview", "plan_ids"),
        ("/amort/run", "plan_ids"),
    ):
        response = client.post(
            periodic + url, headers=auth,
            json={"book_id": book.id, "year": 2026, "month": 1, key: [HUGE]})
        assert response.status_code == 422, (
            url, response.status_code, response.text[:200])


def test_周期记账排序号无效或越界时安全规整(periodic, client, auth, book):
    """排序号是展示次序，不是记账字段；非法或挤出 int32 时不能落成 500。"""
    cases = (
        ("not-an-int", 0),
        (HUGE, 2_147_483_647),
        (-HUGE, -2_147_483_648),
    )
    for index, (sort_no, expected) in enumerate(cases):
        response = client.post(
            periodic + "/rules", headers=auth,
            json=_rule_payload(book, name=f"排序规则{index}", sort_no=sort_no))
        assert response.status_code == 200, (
            "rule", sort_no, response.status_code, response.text[:300])
        assert response.json()["sort_no"] == expected, response.json()

        response = client.post(
            periodic + "/plans", headers=auth,
            json=_plan_payload(book, name=f"排序计划{index}", sort_no=sort_no))
        assert response.status_code == 200, (
            "plan", sort_no, response.status_code, response.text[:300])
        assert response.json()["sort_no"] == expected, response.json()
