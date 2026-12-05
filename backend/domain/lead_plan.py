"""Lead-time gear trials and the frozen lock document for one teleprompter screen.

The prompter grid starts at zero and advances one gear every ten milliseconds.
For every scene replay captured on a screen, the DTW alignment stores a median
lag ``median_lag_ms`` (observed bar mark time minus cue reference time;
positive means the prompt bar ran late).  A lead gear ``g`` shifts the strip
earlier by ``g``, so the residual offset of that scene is ``lag - g``:

* ``g < lag`` -> the lead is too small, the bar still arrives late and the
  actor faces an empty screen waiting for words (``wait_errors``);
* ``g > lag`` -> the lead is too large, the strip reveals words early
  (``early_errors``);
* ``g == lag`` -> that scene is exactly on its gear.

The screen recommendation is anchored on the median of the per-scene median
lags, snapped to the ten-millisecond grid.  The stage rule then inspects the
whole trial table: if another gear cuts one side's error count without
raising the other side, that better gear is chosen.  While the plan is
unlocked every aligned replay currently attached to the screen is counted,
including alignment records that arrive late; locking freezes the document
and the adopted replay codes.
"""

from __future__ import annotations

import math
import statistics
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain.rosters import run, screen

GRID_STEP_MS = 10
ORIGIN_GEAR_MS = 0
RULE_NAME = "median-lag-grid-with-pareto-improvement-v1"
PENDING_REASON = "该屏尚无已完成对位的复演记录，按待测上报"
LOCKED_REASON = "定稿已锁定，档位、两头场数与采用复演编号不再随晚到记录变化"


def grid_gears(max_lag_ms, step: int = GRID_STEP_MS) -> list[int]:
    """Return gears 0, step, 2*step, ... up to the grid gear covering max lag."""
    if max_lag_ms is None:
        return [ORIGIN_GEAR_MS]
    top = max(ORIGIN_GEAR_MS, math.ceil(float(max_lag_ms) / step) * step)
    return list(range(ORIGIN_GEAR_MS, int(top) + 1, step))


def trial_row(gear_ms: int, lags: list[float]) -> dict:
    """Count scenes erring on each side at one candidate gear."""
    early = wait = matched = 0
    for lag in lags:
        if lag < gear_ms:
            # Gear exceeds this scene's lag: the strip is pulled too early.
            early += 1
        elif lag > gear_ms:
            # Gear falls short of this scene's lag: the bar is still late.
            wait += 1
        else:
            matched += 1
    return {
        "gear_ms": gear_ms,
        "early_errors": early,
        "wait_errors": wait,
        "matched_scenes": matched,
    }


def nearest_grid_gear(value: float, gears: list[int]) -> int:
    """Nearest grid gear; an exact half-grid tie resolves to the lower gear."""
    return min(gears, key=lambda gear: (abs(gear - value), gear))


def choose_gear(trials: list[dict], median_lag_ms: float) -> tuple[int, int, str, str]:
    """Pick the recommended gear under the stated dominance rule.

    Returns ``(chosen_gear, anchor_gear, rule, reason)``.  The anchor is the
    median-lag recommendation snapped to the grid.  Any trial gear that
    weakly improves both error counts over the anchor with at least one strict
    improvement is a better gear; among those the smallest total error count
    wins (then closest to the median lag, then the lower gear).  Otherwise the
    median anchor stands.
    """
    gears = [row["gear_ms"] for row in trials]
    anchor = nearest_grid_gear(median_lag_ms, gears)
    base = next(row for row in trials if row["gear_ms"] == anchor)
    improvements = [
        row
        for row in trials
        if row["early_errors"] <= base["early_errors"]
        and row["wait_errors"] <= base["wait_errors"]
        and (
            row["early_errors"] < base["early_errors"]
            or row["wait_errors"] < base["wait_errors"]
        )
    ]
    if improvements:
        best = min(
            improvements,
            key=lambda row: (
                row["early_errors"] + row["wait_errors"],
                abs(row["gear_ms"] - median_lag_ms),
                row["gear_ms"],
            ),
        )
        reason = (
            f"档 {best['gear_ms']}ms 相对中位锚档 {anchor}ms 使一头误场减少"
            "且另一头不增，按规则选更好的档"
        )
        return best["gear_ms"], anchor, "pareto-improvement", reason
    reason = (
        f"没有档能在不增加另一头误场的前提下减少任一头，维持中位滞后锚档 {anchor}ms"
    )
    return anchor, anchor, "median-lag-grid", reason


def gather_evidence(conn, screen_code: str) -> list[dict]:
    """All completed alignment records attached to this screen, in stable order."""
    rows = conn.execute(
        """
        SELECT cr.code AS replay_code, cr.cue_code, cr.revision, cr.captured_at,
               ar.result AS alignment
        FROM cue_replays cr
        JOIN alignment_results ar ON ar.replay_code = cr.code
        WHERE cr.screen_code = %s
        ORDER BY cr.captured_at, cr.code
        """,
        (screen_code,),
    ).fetchall()
    evidence = []
    for row in rows:
        result = row["alignment"] or {}
        evidence.append(
            {
                "replay_code": row["replay_code"],
                "cue_code": row["cue_code"],
                "revision": row["revision"],
                "captured_at": row["captured_at"].isoformat()
                if row["captured_at"]
                else None,
                "median_lag_ms": float(result["median_lag_ms"]),
                "maximum_jitter_ms": result.get("maximum_jitter_ms"),
                "average_cost": result.get("average_cost"),
            }
        )
    return evidence


def build_plan(screen_row, evidence: list[dict], step: int = GRID_STEP_MS) -> dict:
    """Compute the unlocked trial plan for a screen from its evidence."""
    plan = {
        "screen_code": screen_row["code"],
        "run_code": screen_row["run_code"],
        "character_code": screen_row["character_code"],
        "position_ref": screen_row["position_ref"],
        "closed_at": screen_row["closed_at"].isoformat()
        if screen_row["closed_at"]
        else None,
        "grid_step_ms": step,
        "origin_gear_ms": ORIGIN_GEAR_MS,
        "scene_count": len(evidence),
        "replay_codes": [item["replay_code"] for item in evidence],
    }
    if not evidence:
        return {
            **plan,
            "status": "pending",
            "median_lag_ms": None,
            "gear_ms": None,
            "recommended_gear_ms": None,
            "anchor_gear_ms": None,
            "early_errors": None,
            "wait_errors": None,
            "matched_scenes": None,
            "selection": {
                "rule": "untested",
                "anchor_gear_ms": None,
                "reason": PENDING_REASON,
            },
            "trials": [],
            "scenes": [],
        }

    lags = [item["median_lag_ms"] for item in evidence]
    gears = grid_gears(max(lags), step)
    trials = [trial_row(gear, lags) for gear in gears]
    median_lag = statistics.median(lags)
    chosen, anchor, rule, reason = choose_gear(trials, median_lag)
    chosen_row = next(row for row in trials if row["gear_ms"] == chosen)

    scenes = []
    for item, lag in zip(evidence, lags):
        if lag == chosen:
            side = "matched"
        elif lag < chosen:
            side = "early_reveal"
        else:
            side = "empty_screen_wait"
        scenes.append(
            {
                "replay_code": item["replay_code"],
                "cue_code": item["cue_code"],
                "revision": item["revision"],
                "median_lag_ms": item["median_lag_ms"],
                "captured_at": item["captured_at"],
                "error_side_at_gear": side,
                "residual_ms": round(lag - chosen, 3),
            }
        )

    return {
        **plan,
        "status": "ready",
        "median_lag_ms": median_lag,
        "gear_ms": chosen,
        "recommended_gear_ms": chosen,
        "anchor_gear_ms": anchor,
        "early_errors": chosen_row["early_errors"],
        "wait_errors": chosen_row["wait_errors"],
        "matched_scenes": chosen_row["matched_scenes"],
        "selection": {"rule": rule, "anchor_gear_ms": anchor, "reason": reason},
        "trials": trials,
        "scenes": scenes,
    }


def lock_document(plan: dict, actor: str, locked_at: datetime) -> dict:
    """Assemble the deterministic 定稿 body stored and returned to every manager."""
    return {
        "document_version": 1,
        "rule_name": RULE_NAME,
        "screen_code": plan["screen_code"],
        "run_code": plan["run_code"],
        "character_code": plan["character_code"],
        "position_ref": plan["position_ref"],
        "grid_step_ms": plan["grid_step_ms"],
        "origin_gear_ms": plan["origin_gear_ms"],
        "gear_ms": plan["gear_ms"],
        "recommended_gear_ms": plan["gear_ms"],
        "anchor_gear_ms": plan["anchor_gear_ms"],
        "early_errors": plan["early_errors"],
        "wait_errors": plan["wait_errors"],
        "matched_scenes": plan["matched_scenes"],
        "scene_count": plan["scene_count"],
        "median_lag_ms": plan["median_lag_ms"],
        "replay_codes": list(plan["replay_codes"]),
        "scenes": plan["scenes"],
        "trials": plan["trials"],
        "selection": plan["selection"],
        "locked_by": actor,
        "locked_at": locked_at.isoformat(),
    }


def locked_row(conn, screen_code: str):
    return conn.execute(
        "SELECT * FROM lead_locks WHERE screen_code=%s", (screen_code,)
    ).fetchone()


def plan_view(conn, screen_code: str) -> dict:
    """Return the authoritative view: frozen document when locked, live trial otherwise."""
    existing = locked_row(conn, screen_code)
    if existing is not None:
        document = existing["document"]
        return {
            **document,
            "status": "locked",
            "locked_by": existing["locked_by"],
            "locked_at": existing["locked_at"].isoformat()
            if existing["locked_at"]
            else document.get("locked_at"),
            "lock_reason": LOCKED_REASON,
        }
    screen_row = screen(conn, screen_code)
    return build_plan(screen_row, gather_evidence(conn, screen_code))


def read_lock(conn, screen_code: str) -> dict:
    existing = locked_row(conn, screen_code)
    if existing is None:
        raise DomainError(404, "该屏还没有锁定的提前量定稿")
    return existing["document"]


def lock_plan(conn, screen_code: str, actor: str) -> dict:
    """Lock the live plan once; concurrent or repeated callers receive the same document."""
    screen_row = screen(conn, screen_code)  # 404 for unknown screens
    # Serialize all lock submissions for this screen so two stage managers
    # racing the lock cannot produce two different 定稿.
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s))", (f"lead-lock:{screen_code}",)
    )
    existing = locked_row(conn, screen_code)
    if existing is not None:
        return existing["document"]

    plan = build_plan(screen_row, gather_evidence(conn, screen_code))
    if plan["status"] == "pending":
        raise DomainError(409, "该屏尚无对位复演记录，方案为待测，不能锁定")

    locked_at = datetime.now(timezone.utc)
    document = lock_document(plan, actor, locked_at)
    conn.execute(
        """
        INSERT INTO lead_locks(
            screen_code, run_code, gear_step_ms, gear_ms, early_errors, wait_errors,
            scene_count, replay_codes, trials, selection, document, locked_by, locked_at
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
        (
            screen_code,
            plan["run_code"],
            plan["grid_step_ms"],
            plan["gear_ms"],
            plan["early_errors"],
            plan["wait_errors"],
            plan["scene_count"],
            Jsonb(plan["replay_codes"]),
            Jsonb(plan["trials"]),
            Jsonb(plan["selection"]),
            Jsonb(document),
            actor,
            locked_at,
        ),
    )
    return document


def list_for_run(conn, run_code: str) -> list[dict]:
    """Summarize every physical screen of a run, including untested new screens."""
    run(conn, run_code)  # 404 for unknown runs
    screens = conn.execute(
        "SELECT * FROM role_displays WHERE run_code=%s ORDER BY code", (run_code,)
    ).fetchall()
    summaries = []
    for screen_row in screens:
        existing = locked_row(conn, screen_row["code"])
        if existing is not None:
            doc = existing["document"]
            summaries.append(
                {
                    "screen_code": screen_row["code"],
                    "character_code": screen_row["character_code"],
                    "position_ref": screen_row["position_ref"],
                    "closed_at": screen_row["closed_at"].isoformat()
                    if screen_row["closed_at"]
                    else None,
                    "status": "locked",
                    "gear_ms": doc["gear_ms"],
                    "recommended_gear_ms": doc["gear_ms"],
                    "early_errors": doc["early_errors"],
                    "wait_errors": doc["wait_errors"],
                    "scene_count": doc["scene_count"],
                    "replay_codes": doc["replay_codes"],
                    "locked_by": existing["locked_by"],
                    "locked_at": existing["locked_at"].isoformat()
                    if existing["locked_at"]
                    else None,
                }
            )
            continue
        plan = build_plan(screen_row, gather_evidence(conn, screen_row["code"]))
        summaries.append(
            {
                "screen_code": plan["screen_code"],
                "character_code": plan["character_code"],
                "position_ref": plan["position_ref"],
                "closed_at": plan["closed_at"],
                "status": plan["status"],
                "gear_ms": plan["gear_ms"],
                "recommended_gear_ms": plan["recommended_gear_ms"],
                "early_errors": plan["early_errors"],
                "wait_errors": plan["wait_errors"],
                "scene_count": plan["scene_count"],
                "replay_codes": plan["replay_codes"],
            }
        )
    return summaries
