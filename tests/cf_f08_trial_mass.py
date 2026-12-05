"""corkfloat-08 闸一：试检未闭环，量产合格行不得物化（回执与合格行共提交）。

断言一：闭环空缺时，量产合格行整笔不出现（合格假灯，文件 cf_f08_trial_mass）。
"""
from __future__ import annotations

import os
import tempfile

import pytest
from fastapi.testclient import TestClient

_tmp = tempfile.NamedTemporaryFile(prefix="cf08_trial_", suffix=".db", delete=False)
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
    """登记冲坯 → 开浮选 → 正式封存，返回 blank_id。"""
    r = client.post(
        "/api/blanks",
        headers=h,
        json={
            "batch_code": code,
            "forest_lot": "cf08-试检林",
            "grain_count": 2000,
            "nominal_mm": 24.0,
            "note": "试检未闭环现场",
        },
    )
    assert r.status_code == 200, r.text
    blank_id = r.json()["item"]["id"]
    r = client.post(
        "/api/float/runs",
        headers=h,
        json={"run_code": f"FR-{code}", "blank_id": blank_id, "tank_id": 1},
    )
    assert r.status_code == 200, r.text
    run_id = r.json()["item"]["id"]
    r = client.post(
        "/api/float/seals",
        headers=h,
        json={
            "seal_code": f"FS-{code}",
            "run_id": run_id,
            "measured_rd": 220.0,
            "density_grade": "中档",
        },
    )
    assert r.status_code == 200, r.text
    seal_id = r.json()["item"]["id"]
    r = client.post(f"/api/float/seals/{seal_id}/finalize", headers=h)
    assert r.status_code == 200, r.text
    return blank_id


def _open_trial(client: TestClient, h: dict, blank_id: int, code: str) -> int:
    """开试检（草稿态、未闭环），返回 pick_id。"""
    r = client.post(
        "/api/aperture/trial",
        headers=h,
        json={
            "pick_code": code,
            "blank_id": blank_id,
            "target_mm": 24.0,
            "measured_mm": 24.03,
            "ovality_pct": 0.4,
            "trial_batch": f"TR-{code}",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["item"]["id"]


def test_trial_open_is_not_closed(client):
    """试检单开出后默认未闭环。"""
    h = _login(client)
    blank_id = _sealed_blank(client, h, "BLK-CF08-T1")
    pick_id = _open_trial(client, h, blank_id, "AP-CF08-T1")
    r = client.get("/api/aperture/picks", headers=h)
    rows = [p for p in r.json()["items"] if p["id"] == pick_id]
    assert rows and int(rows[0].get("trial_closed", 0)) == 0


def test_mass_promote_rejected_without_trial_closure(client):
    """断言一：闭环空缺仍写入量产合格行必须被拒，合格行整笔不出现。"""
    h = _login(client)
    blank_id = _sealed_blank(client, h, "BLK-CF08-T2")
    pick_id = _open_trial(client, h, blank_id, "AP-CF08-T2")

    r = client.post(
        "/api/mass/promote",
        headers=h,
        json={"pick_id": pick_id, "mass_code": "MB-CF08-T2"},
    )
    # 未闭环 → 业务拒绝，而不是静默亮灯
    assert r.status_code == 400, r.text
    assert "闭环" in r.json()["error"]

    # 合格行整笔不出现：量产台账无该批
    r = client.get("/api/mass/batches", headers=h)
    items = r.json()["items"]
    assert all(it["mass_code"] != "MB-CF08-T2" for it in items)

    # 库页也不得把它当可售
    r = client.get("/api/yard/mass", headers=h)
    saleable = [m for m in r.json()["items"] if m.get("saleable")]
    assert all(m.get("pick_id") != pick_id for m in saleable)


def test_mass_row_only_materializes_after_closure_atomic(client):
    """闭环完成后，回执与量产合格行在同一事务一起出现。"""
    h = _login(client)
    blank_id = _sealed_blank(client, h, "BLK-CF08-T3")
    pick_id = _open_trial(client, h, blank_id, "AP-CF08-T3")

    # 闭环
    r = client.post(
        "/api/aperture/trial/close",
        headers=h,
        json={"pick_id": pick_id, "verdict": "合格"},
    )
    assert r.status_code == 200, r.text
    closure = r.json()["item"]
    assert int(closure["trial_closed"]) == 1 and closure["closure_code"]

    # 再晋升量产：合格行与回执共提交
    r = client.post(
        "/api/mass/promote",
        headers=h,
        json={"pick_id": pick_id, "mass_code": "MB-CF08-T3"},
    )
    assert r.status_code == 200, r.text
    mass = r.json()["item"]
    assert int(mass["trial_closed"]) == 1
    assert mass["closure_code"] == closure["closure_code"]

    # 台账与库页都能查到该合格行
    r = client.get("/api/mass/batches", headers=h)
    assert any(it["mass_code"] == "MB-CF08-T3" for it in r.json()["items"])
    r = client.get("/api/yard/mass", headers=h)
    hit = [m for m in r.json()["items"] if m["mass_code"] == "MB-CF08-T3"]
    assert hit and hit[0]["saleable"] is True
