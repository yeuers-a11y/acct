import pytest


def test_凭证打印导出超行数在取数前拒绝(
        client, auth, book, periods, monkeypatch):
    from app.accounting import vouchers

    monkeypatch.setattr(
        vouchers, "voucher_output_counts",
        lambda *args, **kwargs: (1, 50_001),
    )
    monkeypatch.setattr(
        vouchers, "query_vouchers_for_output",
        lambda *args, **kwargs: pytest.fail("已在统计阶段拒绝，不应继续装整批凭证"),
    )
    params = {"period_id": periods[1].id}

    for path in ("vouchers.html", "vouchers.xlsx"):
        response = client.get(
            f"/api/books/{book.id}/print/{path}", params=params, headers=auth)
        assert response.status_code == 413, response.text
        assert "50,001" in response.json()["detail"]
