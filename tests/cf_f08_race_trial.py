"""corkfloat-08 闸三：试检→量产亮灯锁争用单独验收。

断言三：两人同时把同一试检批亮成量产合格灯，只允许一人成功，禁止两笔合格行并存。
"""
from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path

import pytest

_tmp = tempfile.NamedTemporaryFile(prefix="cf08_race_", suffix=".db", delete=False)
_tmp.close()
os.environ["CORKFLOAT_DB"] = _tmp.name

from backend import aperture_flow, float_seal_flow, mass_flow  # noqa: E402
from backend.db import bootstrap, connect  # noqa: E402
from backend.rules import RuleError  # noqa: E402

pytestmark = pytest.mark.race_cf_f08_trial


@pytest.fixture(scope="module")
def db_path() -> Path:
    # 显式钉回本模块专属库，杜绝全量收集时 import 顺序覆盖环境变量
    os.environ["CORKFLOAT_DB"] = _tmp.name
    p = Path(_tmp.name)
    bootstrap(p)
    return p


def _make_closed_trial(path: Path, code: str) -> tuple[int, int]:
    """在独立连接里自包含造一个 已封存冲坯 + 已闭环试检批，返回 (blank_id, pick_id)。"""
    conn = connect(path)
    blank = conn.execute(
        "INSERT INTO cork_blanks(batch_code, forest_lot, grain_count, nominal_mm, status, "
        "float_sealed, note, created_at, operator, origin_year) "
        "VALUES(?,?,?,?, '已封存', 1, '', '2026-01-01T00:00:00Z', 'setup', 2024)",
        (f"BLK-{code}", "race-lot", 1000, 24.0),
    )
    blank_id = int(blank.lastrowid)
    run = conn.execute(
        "INSERT INTO float_runs(run_code, blank_id, tank_id, status, started_at, ended_at) "
        "VALUES(?,?,?, '已封存', '2026-01-01T01:00:00Z', '2026-01-01T02:00:00Z')",
        (f"FR-{code}", blank_id, 1),
    )
    conn.execute(
        "INSERT INTO float_seals(seal_code, run_id, blank_id, measured_rd, density_grade, "
        "sealed, sealed_at, operator, note) VALUES(?,?,?, 220.0, '中档', 1, "
        "'2026-01-01T02:00:00Z', 'setup', '')",
        (f"FS-{code}", int(run.lastrowid), blank_id),
    )
    conn.commit()
    pick = aperture_flow.create_trial_pick(
        conn,
        pick_code=f"AP-{code}",
        blank_id=blank_id,
        target_mm=24.0,
        measured_mm=24.02,
        ovality_pct=0.4,
        operator="setup",
        trial_batch=f"TR-{code}",
    )
    pick_id = int(pick["id"])
    aperture_flow.close_trial(conn, pick_id, "setup", verdict="合格")
    conn.close()
    return blank_id, pick_id


def test_concurrent_mass_promote_only_one_wins(db_path):
    _, pick_id = _make_closed_trial(db_path, "RACE-1")

    outcomes: list[dict] = []
    barrier = threading.Barrier(2)

    def worker(holder: str, mass_code: str) -> None:
        conn = connect(db_path)
        try:
            barrier.wait()
            row = mass_flow.promote_mass(
                conn,
                pick_id=pick_id,
                mass_code=mass_code,
                operator=holder,
            )
            outcomes.append({"holder": holder, "ok": True, "row": row})
        except RuleError as e:
            outcomes.append({"holder": holder, "ok": False, "error": str(e)})
        except Exception as e:  # pragma: no cover - 锁实现不应抛别的异常
            outcomes.append({"holder": holder, "ok": False, "error": f"{type(e).__name__}: {e}"})
        finally:
            conn.close()

    t1 = threading.Thread(target=worker, args=("corker", "MB-RACE-1A"))
    t2 = threading.Thread(target=worker, args=("viewer-write", "MB-RACE-1B"))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert len(outcomes) == 2
    winners = [o for o in outcomes if o["ok"]]
    losers = [o for o in outcomes if not o["ok"]]
    assert len(winners) == 1, f"必须恰好一人亮灯成功，实际: {outcomes}"
    assert len(losers) == 1
    assert "锁" in losers[0]["error"]

    # 落库只有一笔量产合格行
    check = connect(db_path)
    rows = check.execute(
        "SELECT * FROM mass_batches WHERE pick_id=?", (pick_id,)
    ).fetchall()
    check.close()
    assert len(rows) == 1
    assert dict(rows[0])["mass_code"] == winners[0]["row"]["mass_code"]


def test_lock_released_after_promotion_allows_recheck(db_path):
    """亮灯结束后锁须释放（幂等再晋升同一批应被业务规则挡，而不是永久占锁）。"""
    _, pick_id = _make_closed_trial(db_path, "RACE-2")
    conn = connect(db_path)
    mass_flow.promote_mass(conn, pick_id=pick_id, mass_code="MB-RACE-2", operator="corker")
    # 锁已释放
    locks = [d["lock_key"] for d in conn.execute("SELECT lock_key FROM flow_locks").fetchall()]
    assert not any(str(pick_id) in k for k in locks)
    # 重复晋升走业务规则，不产生第二行
    with pytest.raises(RuleError):
        mass_flow.promote_mass(conn, pick_id=pick_id, mass_code="MB-RACE-2-DUP", operator="corker")
    n = conn.execute("SELECT COUNT(*) AS c FROM mass_batches WHERE pick_id=?", (pick_id,)).fetchone()["c"]
    assert n == 1
    conn.close()
