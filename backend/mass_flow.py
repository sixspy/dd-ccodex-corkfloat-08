"""corkfloat-08 量产批次服务：试检闭环回执与量产合格行唯一物化。

物化口径（方案 A，唯一，禁止与隔离意向表并存）：
- 量产合格行 mass_batches 只能在试检闭环回执 trial_closures 已存在的前提下写入；
- 回执缺失则合格行整笔不出现（服务直接拒绝，不写任何半成品状态）；
- 同一试检批的亮灯经 flow_locks 串行化，两人同时亮灯只允许一人成功；
- 库页只读本服务物化出的合格行，页面自行改徽标不产生合格行。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.aperture_flow import trial_closure_for_pick
from backend.policy import audit
from backend.rules import RuleError


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _lock_key(pick_id: int) -> str:
    return f"mass_promote:pick:{pick_id}"


def promote_mass(
    conn: sqlite3.Connection,
    *,
    pick_id: int,
    mass_code: str,
    operator: str,
) -> dict[str, Any]:
    """把已闭环试检批晋升为量产合格批。

    闸：
    1. 试检单必须存在且为试检；
    2. trial_closed=1 且 trial_closures 回执行存在（缺一即拒，合格行整笔不出现）；
    3. 同 pick 串行锁，并发亮灯只有一人成功；
    4. 每个试检批最多一笔量产合格行。
    """
    pick = conn.execute("SELECT * FROM aperture_picks WHERE id=?", (pick_id,)).fetchone()
    if not pick:
        raise RuleError("检选记录不存在")
    if not int(pick["is_trial"]):
        raise RuleError("非试检批，禁止走试检量产晋升")
    dup_code = conn.execute("SELECT id FROM mass_batches WHERE mass_code=?", (mass_code,)).fetchone()
    if dup_code:
        raise RuleError("量产批号重复")
    dup_row = conn.execute("SELECT id FROM mass_batches WHERE pick_id=?", (pick_id,)).fetchone()
    if dup_row:
        raise RuleError("该试检批已量产亮灯，禁止重复合格行")

    key = _lock_key(pick_id)
    holder_row = conn.execute("SELECT * FROM flow_locks WHERE lock_key=?", (key,)).fetchone()
    if holder_row and holder_row["holder"] != operator:
        raise RuleError(f"量产亮灯锁已被 {holder_row['holder']} 占用，本次亮灯拒绝")

    # 第一闸：跨连接互斥锁。普通 INSERT（不用 upsert 覆盖），
    # 靠 flow_locks.lock_key 的 UNIQUE 让并发双方恰有一人获锁。
    try:
        conn.execute(
            "INSERT INTO flow_locks(lock_key, holder, note, since) VALUES(?,?,?,?)",
            (key, operator, f"promote {mass_code}", _now()),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        raise RuleError(f"量产亮灯锁争用：{key} 已被他人持有，本次亮灯拒绝")
    except sqlite3.OperationalError as e:
        if "locked" in str(e).lower():
            raise RuleError(f"量产亮灯锁争用：数据库写锁繁忙，本次亮灯拒绝: {e}")
        raise

    try:
        # 持锁后再校验闭环：回执缺失则整笔不出现
        closure = trial_closure_for_pick(conn, pick_id)
        if not int(pick["trial_closed"]) or closure is None:
            raise RuleError("试检未闭环：闭环回执缺失，量产合格行整笔不得写入")
        if closure["verdict"] != "合格":
            raise RuleError("试检闭环结论非合格，禁止量产亮灯")

        # 回执与合格行共提交（同一事务）；唯一约束是锁被绕过的极端并发下的最后一道闸
        try:
            conn.execute(
                """
                INSERT INTO mass_batches(mass_code, pick_id, blank_id, closure_id, closure_code,
                  qualified, promoted_by, created_at)
                VALUES(?,?,?,?,?,1,?,?)
                """,
                (
                    mass_code,
                    pick_id,
                    pick["blank_id"],
                    closure["id"],
                    closure["closure_code"],
                    operator,
                    _now(),
                ),
            )
        except sqlite3.IntegrityError:
            raise RuleError("量产亮灯锁争用：该试检批已被他人亮灯，禁止第二笔合格行")
        conn.execute(
            "UPDATE cork_blanks SET status='量产合格' WHERE id=?",
            (pick["blank_id"],),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        # 无论成败都释放本次持有的锁（他人持有的锁不动）
        cur = conn.execute("SELECT holder FROM flow_locks WHERE lock_key=?", (key,)).fetchone()
        if cur and cur["holder"] == operator:
            conn.execute("DELETE FROM flow_locks WHERE lock_key=?", (key,))
            conn.commit()

    audit(conn, operator, "mass_promote", mass_code, closure["closure_code"])
    row = conn.execute("SELECT * FROM mass_batches WHERE mass_code=?", (mass_code,)).fetchone()
    out = dict(row)
    out["trial_closed"] = 1
    return out


def list_mass(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """量产合格台账：只含真正物化的合格行。"""
    rows = conn.execute(
        """
        SELECT m.*, ap.trial_closed, ap.pick_code, ap.trial_batch,
               tc.verdict AS closure_verdict
        FROM mass_batches m
        JOIN aperture_picks ap ON ap.id = m.pick_id
        JOIN trial_closures tc ON tc.id = m.closure_id
        ORDER BY m.id DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def yard_mass_view(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """库页/大屏口径：可售完全由物化合格行驱动。

    - 已闭环并晋升的试检批 → saleable=True, mass_qualified=True（绿灯）；
    - 仍在试检（未闭环或未晋升）→ 明确呈现但 saleable=False, mass_qualified=False；
    - 页面徽标不参与计算，因此库页自行涂绿不会改变本结果。
    """
    trial_rows = conn.execute(
        """
        SELECT ap.id AS pick_id, ap.pick_code, ap.trial_batch, ap.trial_closed,
               ap.blank_id, b.batch_code,
               tc.closure_code, tc.verdict AS closure_verdict
        FROM aperture_picks ap
        JOIN cork_blanks b ON b.id = ap.blank_id
        LEFT JOIN trial_closures tc ON tc.pick_id = ap.id
        WHERE ap.is_trial = 1
        """
    ).fetchall()
    mass_by_pick = {
        int(r["pick_id"]): dict(r)
        for r in conn.execute("SELECT * FROM mass_batches").fetchall()
    }
    view: list[dict[str, Any]] = []
    for r in trial_rows:
        mass = mass_by_pick.get(int(r["pick_id"]))
        qualified = mass is not None and int(mass["qualified"]) == 1
        view.append(
            {
                "pick_id": int(r["pick_id"]),
                "pick_code": r["pick_code"],
                "trial_batch": r["trial_batch"],
                "blank_id": int(r["blank_id"]),
                "batch_code": r["batch_code"],
                "trial_closed": int(r["trial_closed"]),
                "closure_code": r["closure_code"] or "",
                "mass_code": mass["mass_code"] if mass else "",
                "mass_qualified": qualified,
                # 唯一可售口径：存在物化合格行
                "saleable": qualified,
            }
        )
    return view
