"""corkfloat-08 闸二：库页不得把仍在试检的孔径批涂成量产合格/可售（mirage 假灯）。

断言二：库页把试检批涂成可售必须打红；库页只认真实物化的量产合格行，页面徽标不算数。
"""
from __future__ import annotations

import os
import tempfile

import pytest
from fastapi.testclient import TestClient

_tmp = tempfile.NamedTemporaryFile(prefix="cf08_mirage_", suffix=".db", delete=False)
_tmp.close()
os.environ["CORKFLOAT_DB"] = _tmp.name

from app import app  # noqa: E402
from backend.db import bootstrap  # noqa: E402


@pytest.fixture(scope="module")
def client():
    # 显式钉回本模块专属库，杜绝全量收集时 import 顺序覆盖环境变量
    from pathlib import Path

    os.environ["CORKFLOAT_DB"] = _tmp.name
    import app as app_module

    app_module._conn = None
    bootstrap(Path(_tmp.name))
    with TestClient(app) as c:
        yield c


def _login(client: TestClient, user: str = "corker", password: str = "float-demo") -> dict:
    r = client.post("/api/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"X-Token": r.json()["token"]}


def _sealed_blank(client: TestClient, h: dict, code: str) -> int:
    r = client.post(
        "/api/blanks",
        headers=h,
        json={
            "batch_code": code,
            "forest_lot": "cf08-幻影林",
            "grain_count": 1800,
            "nominal_mm": 22.0,
            "note": "库页假灯现场",
        },
    )
    assert r.status_code == 200, r.text
    blank_id = r.json()["item"]["id"]
    r = client.post(
        "/api/float/runs",
        headers=h,
        json={"run_code": f"FR-{code}", "blank_id": blank_id, "tank_id": 2},
    )
    assert r.status_code == 200, r.text
    r = client.post(
        "/api/float/seals",
        headers=h,
        json={
            "seal_code": f"FS-{code}",
            "run_id": r.json()["item"]["id"],
            "measured_rd": 262.0,
            "density_grade": "中档",
        },
    )
    assert r.status_code == 200, r.text
    r = client.post(f"/api/float/seals/{r.json()['item']['id']}/finalize", headers=h)
    assert r.status_code == 200, r.text
    return blank_id


def _open_trial(client: TestClient, h: dict, blank_id: int, code: str) -> int:
    r = client.post(
        "/api/aperture/trial",
        headers=h,
        json={
            "pick_code": code,
            "blank_id": blank_id,
            "target_mm": 22.0,
            "measured_mm": 22.04,
            "ovality_pct": 0.5,
            "trial_batch": f"TR-{code}",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["item"]["id"]


def test_yard_does_not_paint_trial_batch_saleable(client):
    """断言二：试检批即使被页面徽标冒充，库页也不得亮量产绿灯。"""
    h = _login(client)
    blank_id = _sealed_blank(client, h, "BLK-CF08-M1")
    pick_id = _open_trial(client, h, blank_id, "AP-CF08-M1")

    r = client.get("/api/yard/mass", headers=h)
    assert r.status_code == 200, r.text
    rows = r.json()["items"]

    # 试检批可以出现在库页，但必须显式标记为不可售、未量产
    trial_rows = [m for m in rows if m.get("pick_id") == pick_id]
    assert trial_rows, "库页应呈现试检批的真实（隔离）状态，而不是藏起来"
    for m in trial_rows:
        assert m["saleable"] is False
        assert m["mass_qualified"] is False
        assert int(m["trial_closed"]) == 0


def test_saleable_flag_comes_from_materialized_row_not_badge(client):
    """可售口径只由物化的量产合格行驱动；伪造徽标字段不影响判定。"""
    h = _login(client)
    blank_id = _sealed_blank(client, h, "BLK-CF08-M2")
    pick_id = _open_trial(client, h, blank_id, "AP-CF08-M2")

    # 未闭环直接尝试晋升（模拟页面自行把徽标改成量产合格）
    r = client.post(
        "/api/mass/promote",
        headers=h,
        json={"pick_id": pick_id, "mass_code": "MB-CF08-M2"},
    )
    assert r.status_code == 400

    # 库页口径不被页面徽标影响
    r = client.get("/api/yard/mass", headers=h)
    saleable = [m for m in r.json()["items"] if m["saleable"]]
    assert all(m.get("pick_id") != pick_id for m in saleable)

    # 闭环后再晋升，才出现唯一的可售合格行
    r = client.post(
        "/api/aperture/trial/close",
        headers=h,
        json={"pick_id": pick_id, "verdict": "合格"},
    )
    assert r.status_code == 200, r.text
    r = client.post(
        "/api/mass/promote",
        headers=h,
        json={"pick_id": pick_id, "mass_code": "MB-CF08-M2"},
    )
    assert r.status_code == 200, r.text

    r = client.get("/api/yard/mass", headers=h)
    hit = [m for m in r.json()["items"] if m["pick_id"] == pick_id]
    assert len(hit) == 1 and hit[0]["saleable"] is True and hit[0]["mass_qualified"] is True
