"""孔径与外观检选（正式升正须浮选封存）。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.policy import audit, latest_float_seal, require_formal_aperture_path
from backend.rules import RuleError, assert_blank_exists, assert_float_sealed, grade_aperture


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def list_picks(conn: sqlite3.Connection, blank_id: int | None = None) -> list[dict[str, Any]]:
    if blank_id:
        rows = conn.execute(
            "SELECT * FROM aperture_picks WHERE blank_id=? ORDER BY id DESC", (blank_id,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM aperture_picks ORDER BY id DESC LIMIT 80").fetchall()
    return [dict(r) for r in rows]


def create_pick_draft(
    conn: sqlite3.Connection,
    *,
    pick_code: str,
    blank_id: int,
    target_mm: float,
    measured_mm: float,
    ovality_pct: float,
    operator: str,
) -> dict[str, Any]:
    blank = conn.execute("SELECT * FROM cork_blanks WHERE id=?", (blank_id,)).fetchone()
    assert_blank_exists(dict(blank) if blank else None)
    dup = conn.execute("SELECT id FROM aperture_picks WHERE pick_code=?", (pick_code,)).fetchone()
    if dup:
        raise RuleError("检选单号重复")
    delta = abs(measured_mm - target_mm)
    grade = grade_aperture(delta, ovality_pct)
    seal = latest_float_seal(conn, blank_id)
    density = float(seal["measured_rd"]) if seal else 0.0
    conn.execute(
        """
        INSERT INTO aperture_picks(pick_code, blank_id, mode, target_mm, measured_mm, ovality_pct,
          grade, sealed_density, operator, created_at)
        VALUES(?,?,'草稿',?,?,?,?,?,?,?)
        """,
        (pick_code, blank_id, target_mm, measured_mm, ovality_pct, grade, density, operator, _now()),
    )
    conn.commit()
    audit(conn, operator, "aperture_draft", pick_code, grade)
    return dict(conn.execute("SELECT * FROM aperture_picks WHERE pick_code=?", (pick_code,)).fetchone())


def promote_pick_formal(conn: sqlite3.Connection, pick_id: int, operator: str) -> dict[str, Any]:
    pick = conn.execute("SELECT * FROM aperture_picks WHERE id=?", (pick_id,)).fetchone()
    if not pick:
        raise RuleError("检选记录不存在")
    if pick["mode"] == "正式":
        raise RuleError("已是正式检选")
    blank = conn.execute("SELECT * FROM cork_blanks WHERE id=?", (pick["blank_id"],)).fetchone()
    assert_blank_exists(dict(blank) if blank else None)
    assert_float_sealed(dict(blank))
    require_formal_aperture_path(conn, int(pick["blank_id"]))
    if pick["grade"] in ("报废", "待返工"):
        raise RuleError("等级不足，禁止升正式")
    conn.execute("UPDATE aperture_picks SET mode='正式' WHERE id=?", (pick_id,))
    conn.execute("UPDATE cork_blanks SET status='已检选' WHERE id=?", (pick["blank_id"],))
    conn.commit()
    audit(conn, operator, "aperture_formal", pick["pick_code"], pick["grade"])
    return dict(conn.execute("SELECT * FROM aperture_picks WHERE id=?", (pick_id,)).fetchone())


# ---------------------------------------------------------------------------
# corkfloat-08：试检（孔径试验批）与试检闭环
# 物化口径（方案 A，唯一）：试检闭环回执 trial_closures 与量产合格行 mass_batches
# 必须共提交；闭环缺失时合格行整笔不出现。库页徽标不得作为合格依据。
# ---------------------------------------------------------------------------

def create_trial_pick(
    conn: sqlite3.Connection,
    *,
    pick_code: str,
    blank_id: int,
    target_mm: float,
    measured_mm: float,
    ovality_pct: float,
    operator: str,
    trial_batch: str,
) -> dict[str, Any]:
    """开试检单：仍属试验性质，trial_closed=0，绝不等于量产合格。"""
    blank = conn.execute("SELECT * FROM cork_blanks WHERE id=?", (blank_id,)).fetchone()
    assert_blank_exists(dict(blank) if blank else None)
    dup = conn.execute("SELECT id FROM aperture_picks WHERE pick_code=?", (pick_code,)).fetchone()
    if dup:
        raise RuleError("检选单号重复")
    if not trial_batch:
        raise RuleError("试检批号必填")
    delta = abs(measured_mm - target_mm)
    grade = grade_aperture(delta, ovality_pct)
    seal = latest_float_seal(conn, blank_id)
    density = float(seal["measured_rd"]) if seal else 0.0
    conn.execute(
        """
        INSERT INTO aperture_picks(pick_code, blank_id, mode, target_mm, measured_mm, ovality_pct,
          grade, sealed_density, operator, created_at, is_trial, trial_batch, trial_closed)
        VALUES(?,?,'试检',?,?,?,?,?,?,?,1,?,0)
        """,
        (pick_code, blank_id, target_mm, measured_mm, ovality_pct, grade,
         density, operator, _now(), trial_batch),
    )
    conn.commit()
    audit(conn, operator, "aperture_trial_open", pick_code, trial_batch)
    return dict(conn.execute("SELECT * FROM aperture_picks WHERE pick_code=?", (pick_code,)).fetchone())


def close_trial(
    conn: sqlite3.Connection,
    pick_id: int,
    operator: str,
    verdict: str = "合格",
) -> dict[str, Any]:
    """试检闭环：写回执并把 trial_closed 置 1（同一事务）。

    闭环本身不产生任何量产合格行；合格行只能由 mass_flow.promote_mass 与本回执共提交。
    """
    pick = conn.execute("SELECT * FROM aperture_picks WHERE id=?", (pick_id,)).fetchone()
    if not pick:
        raise RuleError("检选记录不存在")
    if not int(pick["is_trial"]):
        raise RuleError("非试检单，禁止试检闭环")
    if int(pick["trial_closed"]):
        raise RuleError("试检已闭环，禁止重复回执")
    if verdict not in ("合格", "不合格"):
        raise RuleError("闭环结论须为 合格/不合格")
    if pick["grade"] in ("报废", "待返工") and verdict == "合格":
        raise RuleError("孔径等级不足，禁止合格闭环")
    closure_code = f"TC-{pick['pick_code']}"
    existed = conn.execute(
        "SELECT id FROM trial_closures WHERE pick_id=?", (pick_id,)
    ).fetchone()
    if existed:
        raise RuleError("试检回执已存在")
    try:
        conn.execute(
            """
            INSERT INTO trial_closures(closure_code, pick_id, blank_id, verdict, closed_by, closed_at)
            VALUES(?,?,?,?,?,?)
            """,
            (closure_code, pick_id, pick["blank_id"], verdict, operator, _now()),
        )
        conn.execute(
            "UPDATE aperture_picks SET trial_closed=1 WHERE id=?", (pick_id,)
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    audit(conn, operator, "aperture_trial_close", closure_code, verdict)
    row = conn.execute("SELECT * FROM aperture_picks WHERE id=?", (pick_id,)).fetchone()
    out = dict(row)
    out["closure_code"] = closure_code
    return out


def trial_closure_for_pick(conn: sqlite3.Connection, pick_id: int) -> dict[str, Any] | None:
    r = conn.execute(
        "SELECT * FROM trial_closures WHERE pick_id=? ORDER BY id DESC LIMIT 1",
        (pick_id,),
    ).fetchone()
    return dict(r) if r else None