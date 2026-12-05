"""Pure rule tests for the 10 ms gear grid and the two-side error trial."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domain.lead_plan import (  # noqa: E402
    GRID_STEP_MS,
    build_plan,
    choose_gear,
    grid_gears,
    trial_row,
)


def test_grid_starts_at_zero_and_steps_ten_ms():
    assert grid_gears(None) == [0]
    assert grid_gears(0) == [0]
    assert grid_gears(-25) == [0]
    gears = grid_gears(135)
    assert gears[0] == 0
    assert gears == list(range(0, 141, GRID_STEP_MS))
    assert all(g % 10 == 0 for g in gears)
    assert grid_gears(140) == list(range(0, 141, 10))


def test_trial_classifies_both_sides_and_exact_matches():
    # lags: two scenes below gear (early reveal), two above (empty screen), one exact.
    row = trial_row(140, [100, 120, 140, 160, 180])
    assert row == {
        "gear_ms": 140,
        "early_errors": 2,
        "wait_errors": 2,
        "matched_scenes": 1,
    }

    zero = trial_row(0, [100, 120, 140])
    assert zero["early_errors"] == 0
    assert zero["wait_errors"] == 3
    assert zero["matched_scenes"] == 0


def test_clean_median_on_grid_is_selected_without_dominator():
    lags = [100, 120, 140, 160, 180]
    trials = [trial_row(g, lags) for g in grid_gears(max(lags))]
    chosen, anchor, rule, _reason = choose_gear(trials, 140.0)
    assert anchor == 140
    assert chosen == 140
    assert rule == "median-lag-grid"
    chosen_row = next(t for t in trials if t["gear_ms"] == chosen)
    assert (chosen_row["early_errors"], chosen_row["wait_errors"]) == (2, 2)


def test_dominance_rule_picks_better_gear_at_half_grid_median():
    # Median lag 135 sits halfway between gears 130 and 140; the lower anchor
    # 130 has (early=1, wait=2). Gear 120 removes the early error while the
    # wait count stays 2 -> one side improves, the other does not suffer.
    lags = [120, 135, 150]
    trials = [trial_row(g, lags) for g in grid_gears(max(lags))]
    chosen, anchor, rule, reason = choose_gear(trials, 135.0)
    assert anchor == 130  # half-grid tie resolves to the lower gear
    assert chosen == 120
    assert rule == "pareto-improvement"
    assert "120" in reason
    chosen_row = next(t for t in trials if t["gear_ms"] == chosen)
    assert (chosen_row["early_errors"], chosen_row["wait_errors"]) == (0, 2)
    anchor_row = next(t for t in trials if t["gear_ms"] == anchor)
    assert anchor_row["early_errors"] == 1 and anchor_row["wait_errors"] == 2


def test_no_trade_free_improvement_keeps_median():
    lags = [80, 110, 140]
    trials = [trial_row(g, lags) for g in grid_gears(max(lags))]
    chosen, anchor, rule, _ = choose_gear(trials, 110.0)
    assert (chosen, anchor, rule) == (110, 110, "median-lag-grid")


def test_build_plan_reports_pending_for_untested_screen():
    plan = build_plan(
        {
            "code": "S-NEW",
            "run_code": "R1",
            "character_code": "C1",
            "position_ref": "LEFT-WING",
            "closed_at": None,
        },
        [],
    )
    assert plan["status"] == "pending"
    assert plan["gear_ms"] is None
    assert plan["recommended_gear_ms"] is None
    assert plan["replay_codes"] == []
    assert "待测" in plan["selection"]["reason"]


def test_build_plan_wires_replay_ids_and_scene_sides():
    evidence = [
        {
            "replay_code": "RP-1",
            "cue_code": "CUE-1",
            "revision": 1,
            "captured_at": None,
            "median_lag_ms": 100.0,
        },
        {
            "replay_code": "RP-2",
            "cue_code": "CUE-1",
            "revision": 1,
            "captured_at": None,
            "median_lag_ms": 140.0,
        },
        {
            "replay_code": "RP-3",
            "cue_code": "CUE-1",
            "revision": 1,
            "captured_at": None,
            "median_lag_ms": 180.0,
        },
    ]
    plan = build_plan(
        {
            "code": "S1",
            "run_code": "R1",
            "character_code": "C1",
            "position_ref": "LEFT-WING",
            "closed_at": None,
        },
        evidence,
    )
    assert plan["status"] == "ready"
    assert plan["replay_codes"] == ["RP-1", "RP-2", "RP-3"]
    assert plan["gear_ms"] == 140
    assert plan["early_errors"] == 1 and plan["wait_errors"] == 1
    sides = {
        scene["replay_code"]: scene["error_side_at_gear"] for scene in plan["scenes"]
    }
    assert sides == {
        "RP-1": "early_reveal",
        "RP-2": "matched",
        "RP-3": "empty_screen_wait",
    }
