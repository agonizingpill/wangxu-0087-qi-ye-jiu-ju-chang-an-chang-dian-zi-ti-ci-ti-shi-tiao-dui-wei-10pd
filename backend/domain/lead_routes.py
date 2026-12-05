"""Lead-time gear trials, per-screen recommendation and the shared lock 定稿."""

from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain import lead_plan

router = APIRouter(tags=["Lead-time gear plan"])


@router.get("/displays/{screen_code}/lead-plan")
def plan(screen_code: str, _actor=Depends(allow())):
    """Live trial table and recommendation for one screen.

    Unlocked plans recompute from every alignment record currently attached
    to the screen (late arrivals included); a locked screen returns its frozen
    定稿 so later reads never drift.
    """
    with transaction() as conn:
        return lead_plan.plan_view(conn, screen_code)


@router.post("/displays/{screen_code}/lead-plan/lock", status_code=201)
def lock(screen_code: str, actor=Depends(allow("admin"))):
    """Lock the recommended gear.

    Concurrent lock submissions (two stage managers at once) are serialized
    per screen and every caller receives the same frozen document.
    """
    with transaction() as conn:
        return lead_plan.lock_plan(conn, screen_code, actor["username"])


@router.get("/displays/{screen_code}/lead-plan/lock")
def locked(screen_code: str, _actor=Depends(allow())):
    """Fetch the frozen 定稿 (gear, both-side counts and adopted replay codes)."""
    with transaction() as conn:
        return lead_plan.read_lock(conn, screen_code)


@router.get("/stage-runs/{run_code}/lead-plans")
def run_plans(run_code: str, _actor=Depends(allow())):
    """All screens of a run with their own plan state; untested screens report pending."""
    with transaction() as conn:
        return {"run_code": run_code, "screens": lead_plan.list_for_run(conn, run_code)}
