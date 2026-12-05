"""Database-backed verification of late-record inclusion and concurrent locking.

Runs only when DATABASE_URL is reachable (the local verification uses the
user-space PostgreSQL on 127.0.0.1:18166).  All scenario rows use a TLEAD-
prefix and are removed on teardown.
"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

if not os.environ.get("DATABASE_URL"):
    pytest.skip("DATABASE_URL not configured", allow_module_level=True)

os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("PROJECT_ID", "wangxu-0087")
os.environ.setdefault("JWT_SECRET", "test-jwt-secret-test-jwt-secret-test-0123456789")

from psycopg.types.json import Jsonb  # noqa: E402

from core.bootstrap import migrate  # noqa: E402
from core.db import transaction  # noqa: E402
from domain import lead_plan  # noqa: E402

PREFIX = "TLEAD"
RUN = f"{PREFIX}-RUN"
SCREEN = f"{PREFIX}-SCREEN-A"
NEW_SCREEN = f"{PREFIX}-SCREEN-NEW"
CUE = f"{PREFIX}-CUE"
WINDOW = f"{PREFIX}-WIN"
ADMIN = f"{PREFIX}-ADMIN"
OPERATOR = f"{PREFIX}-OP"
LAGS_BATCH1 = [100, 140, 180]
LAG_LATE = 120
LAG_AFTER_LOCK = 50


def _cleanup(conn):
    for table, column in (
        ("lead_locks", "screen_code"),
        ("alignment_results", "replay_code"),
        ("cue_replays", "code"),
        ("scene_cues", "run_code"),
        ("crew_windows", "code"),
        ("role_displays", "code"),
        ("stage_runs", "code"),
        ("users", "username"),
    ):
        if table == "lead_locks":
            conn.execute(
                "DELETE FROM lead_locks WHERE screen_code LIKE %s", (f"{PREFIX}-%",)
            )
        elif table == "alignment_results":
            conn.execute(
                "DELETE FROM alignment_results WHERE replay_code IN "
                "(SELECT code FROM cue_replays WHERE code LIKE %s)",
                (f"{PREFIX}-RP-%",),
            )
        elif table == "cue_replays":
            conn.execute(
                "DELETE FROM cue_replays WHERE code LIKE %s", (f"{PREFIX}-RP-%",)
            )
        elif table == "scene_cues":
            conn.execute("DELETE FROM scene_cues WHERE run_code=%s", (RUN,))
        elif table == "crew_windows":
            conn.execute("DELETE FROM crew_windows WHERE code=%s", (WINDOW,))
        elif table == "role_displays":
            conn.execute(
                "DELETE FROM role_displays WHERE code LIKE %s", (f"{PREFIX}-SCREEN%",)
            )
        elif table == "stage_runs":
            conn.execute("DELETE FROM stage_runs WHERE code=%s", (RUN,))
        elif table == "users":
            conn.execute(
                "DELETE FROM users WHERE username IN (%s,%s)", (ADMIN, OPERATOR)
            )


def _insert_replay(conn, code, lag_ms, *, captured_at=None):
    marks = [{"ms": i * 100, "intensity": 0.5} for i in range(6)]
    conn.execute(
        "INSERT INTO cue_replays(code,run_code,cue_code,revision,screen_code,window_code,"
        "replay_ref,observed_marks,captured_by,captured_at) "
        "VALUES (%s,%s,%s,1,%s,%s,%s,%s,%s,COALESCE(%s, now()))",
        (
            code,
            RUN,
            CUE,
            SCREEN,
            WINDOW,
            f"ref-{code}",
            Jsonb(marks),
            OPERATOR,
            captured_at,
        ),
    )
    result = {
        "average_cost": 0.1,
        "median_lag_ms": lag_ms,
        "maximum_jitter_ms": 10.0,
        "mapping": [[0, 0, lag_ms]],
    }
    conn.execute(
        "INSERT INTO alignment_results(replay_code,result,cue_digest) VALUES (%s,%s,%s)",
        (code, Jsonb(result), "a" * 64),
    )


@pytest.fixture(scope="module")
def db():
    migrate()
    with transaction() as conn:
        _cleanup(conn)
        conn.execute(
            "INSERT INTO users(username,password,role) VALUES (%s,'x',%s),(%s,'x','operator') "
            "ON CONFLICT (username) DO NOTHING",
            (ADMIN, "admin", OPERATOR),
        )
        conn.execute(
            "INSERT INTO stage_runs(code,title,max_lag_ms) VALUES (%s,'TLEAD 验证台次',500)",
            (RUN,),
        )
        conn.execute(
            "INSERT INTO role_displays(code,run_code,character_code,position_ref) "
            "VALUES (%s,%s,'CHAR-SENTRY','LEFT-WING'),( %s,%s,'CHAR-NEW','RIGHT-WING')",
            (SCREEN, RUN, NEW_SCREEN, RUN),
        )
        now = datetime.now(timezone.utc)
        conn.execute(
            "INSERT INTO crew_windows(code,run_code,assigned_to,opens_at,closes_at) "
            "VALUES (%s,%s,%s,%s,%s)",
            (WINDOW, RUN, OPERATOR, now - timedelta(days=1), now + timedelta(days=1)),
        )
        conn.execute(
            "INSERT INTO scene_cues(run_code,cue_code,revision,character_code,reference_marks,edited_by) "
            "VALUES (%s,%s,1,'CHAR-SENTRY',%s,%s)",
            (
                RUN,
                CUE,
                Jsonb([{"ms": i * 135, "intensity": 0.5} for i in range(6)]),
                ADMIN,
            ),
        )
        for index, lag in enumerate(LAGS_BATCH1, start=1):
            _insert_replay(conn, f"{PREFIX}-RP-{index}", lag)
    yield
    with transaction() as conn:
        _cleanup(conn)


def test_new_untested_screen_reports_pending(db):
    with transaction() as conn:
        view = lead_plan.plan_view(conn, NEW_SCREEN)
    assert view["status"] == "pending"
    assert view["gear_ms"] is None
    assert view["scene_count"] == 0


def test_unlocked_plan_uses_all_current_records_and_trial_counts(db):
    with transaction() as conn:
        view = lead_plan.plan_view(conn, SCREEN)
    assert view["status"] == "ready"
    assert view["scene_count"] == 3
    assert view["replay_codes"] == [
        f"{PREFIX}-RP-1",
        f"{PREFIX}-RP-2",
        f"{PREFIX}-RP-3",
    ]
    # Lags [100,140,180] -> median 140 -> gear 140: one early (100), one wait (180).
    assert view["gear_ms"] == 140
    assert (view["early_errors"], view["wait_errors"]) == (1, 1)
    gear140 = next(row for row in view["trials"] if row["gear_ms"] == 140)
    assert gear140 == {
        "gear_ms": 140,
        "early_errors": 1,
        "wait_errors": 1,
        "matched_scenes": 1,
    }


def test_late_alignment_counts_in_unlocked_plan(db):
    with transaction() as conn:
        _insert_replay(conn, f"{PREFIX}-RP-LATE", LAG_LATE)
    try:
        with transaction() as conn:
            view = lead_plan.plan_view(conn, SCREEN)
        assert view["scene_count"] == 4
        assert f"{PREFIX}-RP-LATE" in view["replay_codes"]
        # [100,120,140,180]: median 130 anchor; dominance rule settles on gear 120.
        assert view["gear_ms"] == 120
        assert view["early_errors"] == 1 and view["wait_errors"] == 2
    finally:
        with transaction() as conn:
            conn.execute(
                "DELETE FROM alignment_results WHERE replay_code=%s",
                (f"{PREFIX}-RP-LATE",),
            )
            conn.execute(
                "DELETE FROM cue_replays WHERE code=%s", (f"{PREFIX}-RP-LATE",)
            )


def test_concurrent_locks_return_identical_final_document(db):
    barrier = threading.Barrier(8)
    results: list[dict] = []
    errors: list[BaseException] = []

    def submit(_index):
        try:
            barrier.wait(timeout=10)
            with transaction() as conn:
                doc = lead_plan.lock_plan(conn, SCREEN, ADMIN)
            results.append(doc)
        except BaseException as exc:  # noqa: BLE001 - collect every racer outcome
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(submit, range(8)))

    assert errors == [], errors
    assert len(results) == 8
    first = results[0]
    for doc in results[1:]:
        assert doc == first, "both stage managers must receive the same 定稿"

    with transaction() as conn:
        rows = conn.execute(
            "SELECT count(*) AS n FROM lead_locks WHERE screen_code=%s", (SCREEN,)
        ).fetchone()
        stored = lead_plan.read_lock(conn, SCREEN)
        view = lead_plan.plan_view(conn, SCREEN)
    assert rows["n"] == 1
    assert stored == first
    assert view["status"] == "locked"
    assert view["gear_ms"] == first["gear_ms"]
    assert view["early_errors"] == first["early_errors"]
    assert view["wait_errors"] == first["wait_errors"]
    assert view["replay_codes"] == first["replay_codes"]
    assert (
        len(first["replay_codes"]) == 3
    )  # the late record test cleaned up after itself


def test_records_arriving_after_lock_do_not_change_document(db):
    # The previous test locked SCREEN with the original three replays.
    with transaction() as conn:
        before = lead_plan.read_lock(conn, SCREEN)
        _insert_replay(conn, f"{PREFIX}-RP-AFTER", LAG_AFTER_LOCK)
        after_view = lead_plan.plan_view(conn, SCREEN)
        after_lock = lead_plan.read_lock(conn, SCREEN)
    assert after_view["status"] == "locked"
    assert after_lock == before
    assert after_view["gear_ms"] == before["gear_ms"]
    assert after_view["early_errors"] == before["early_errors"]
    assert after_view["wait_errors"] == before["wait_errors"]
    assert after_view["replay_codes"] == before["replay_codes"]
    assert f"{PREFIX}-RP-AFTER" not in after_view["replay_codes"]


def test_lock_unknown_screen_404_and_pending_screen_409(db):
    from core.errors import DomainError

    with transaction() as conn:
        with pytest.raises(DomainError) as missing:
            lead_plan.lock_plan(conn, f"{PREFIX}-GHOST", ADMIN)
        assert missing.value.status == 404
        with pytest.raises(DomainError) as pending:
            lead_plan.lock_plan(conn, NEW_SCREEN, ADMIN)
        assert pending.value.status == 409
