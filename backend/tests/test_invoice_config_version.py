"""发票自动制证配置的乐观并发版本号。

保存是整包覆盖六个字段。两个页签/设备各拿着打开时的旧快照，后保存的一方
会把另一方刚改的字段写回旧值。版本号对不上时回 409，不静默覆盖。
"""
from __future__ import annotations


def test_首次保存版本为1再次保存递增(client, auth, book):
    r = client.put(f"/api/books/{book.id}/invoices/config", headers=auth, json={
        "taxpayer_id": "第一版", "expected_version": 0,
    })
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 1

    r2 = client.put(f"/api/books/{book.id}/invoices/config", headers=auth, json={
        "taxpayer_id": "第二版", "expected_version": 1,
    })
    assert r2.status_code == 200, r2.text
    assert r2.json()["version"] == 2
    assert client.get(f"/api/books/{book.id}/invoices/config",
                      headers=auth).json()["taxpayer_id"] == "第二版"


def test_旧快照版本号保存回409且不覆盖别人刚存的内容(client, auth, book):
    first = client.put(f"/api/books/{book.id}/invoices/config", headers=auth, json={
        "taxpayer_id": "别人刚存", "expected_version": 0,
    })
    assert first.status_code == 200, first.text

    stale = client.put(f"/api/books/{book.id}/invoices/config", headers=auth, json={
        "taxpayer_id": "旧快照覆盖", "expected_version": 0,
    })
    assert stale.status_code == 409, stale.text
    assert "刷新" in stale.json()["detail"]
    assert client.get(f"/api/books/{book.id}/invoices/config",
                      headers=auth).json()["taxpayer_id"] == "别人刚存"


def test_没有配置行却带着旧版本号保存也回409(client, auth, book):
    r = client.put(f"/api/books/{book.id}/invoices/config", headers=auth, json={
        "taxpayer_id": "旧快照", "expected_version": 1,
    })
    assert r.status_code == 409, r.text
    assert client.get(f"/api/books/{book.id}/invoices/config",
                      headers=auth).json()["version"] is None


def test_不带版本号的老调用维持整包覆盖(client, auth, book):
    client.put(f"/api/books/{book.id}/invoices/config", headers=auth, json={
        "taxpayer_id": "带版本", "expected_version": 0,
    })
    r = client.put(f"/api/books/{book.id}/invoices/config", headers=auth, json={
        "taxpayer_id": "脚本覆盖",
    })
    assert r.status_code == 200, r.text
    assert r.json()["taxpayer_id"] == "脚本覆盖"
    assert r.json()["version"] == 2
