"""Print the per-screen lead gear trial report (两头误场计数) from the database.

Examples (run from the backend/ directory with the same environment as the API):

    python -m scripts.lead_report --screen SCREEN-PINE
    python -m scripts.lead_report --run PINE-DARK
    python -m scripts.lead_report --screen SCREEN-PINE --json
"""

import argparse
import json
import sys

from core.db import transaction
from domain import lead_plan


def render_text(view: dict) -> str:
    lines = []
    identity = f"屏 {view['screen_code']}｜台次 {view['run_code']}｜角色 {view.get('character_code')}｜位 {view.get('position_ref')}"
    if view.get("closed_at"):
        identity += f"｜已于 {view['closed_at']} 撤屏"
    lines.append(identity)
    status = {
        "pending": "待测（无对位复演记录）",
        "ready": "已测·未锁定",
        "locked": "已锁定定稿",
    }.get(view["status"], view["status"])
    lines.append(
        f"状态：{status}｜档位步长 {view['grid_step_ms']} ms，自 {view['origin_gear_ms']} ms 起"
    )

    if view["status"] == "pending":
        lines.append(f"说明：{view['selection']['reason']}")
        return "\n".join(lines)

    codes = "、".join(view["replay_codes"])
    lines.append(f"采用复演编号（{view['scene_count']} 场）：{codes}")
    lag_text = "、".join(
        f"{scene['replay_code']}={scene['median_lag_ms']:g}ms"
        for scene in view["scenes"]
    )
    lines.append(f"每场中位滞后：{lag_text}")
    lines.append(
        f"中位滞后合计锚档：{view['anchor_gear_ms']} ms｜推荐提前量：{view['gear_ms']} ms"
    )
    lines.append(
        f"选档规则：{view['selection']['rule']} —— {view['selection']['reason']}"
    )
    lines.append("")
    lines.append("试档结果（每档两头各误几场）：")
    lines.append(
        f"  {'档位ms':>8} | {'提前露词场':>10} | {'空屏等词场':>10} | {'正对场':>6}"
    )
    for row in view["trials"]:
        marker = " *" if row["gear_ms"] == view["gear_ms"] else ""
        lines.append(
            f"  {row['gear_ms']:>8} | {row['early_errors']:>10} | "
            f"{row['wait_errors']:>10} | {row['matched_scenes']:>6}{marker}"
        )
    lines.append("  (* 为采用档)")
    lines.append(
        f"采用档 {view['gear_ms']}ms 两头误场：提前露词 {view['early_errors']} 场，"
        f"空屏等词 {view['wait_errors']} 场，正对 {view['matched_scenes']} 场。"
    )
    if view["status"] == "locked":
        lines.append(
            f"定稿锁定人：{view.get('locked_by')}｜锁定时间：{view.get('locked_at')}｜"
            "此后晚到对位记录不改定稿。"
        )
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Lead-time gear trial report")
    parser.add_argument("--screen", help="screen code, e.g. SCREEN-PINE")
    parser.add_argument("--run", help="stage run code; lists every screen of the run")
    parser.add_argument(
        "--json", action="store_true", help="print raw JSON instead of the table"
    )
    args = parser.parse_args(argv)
    if not args.screen and not args.run:
        parser.error("provide --screen CODE or --run CODE")

    with transaction() as conn:
        if args.screen:
            views = [lead_plan.plan_view(conn, args.screen)]
        else:
            views = lead_plan.list_for_run(conn, args.run)
            # list summaries lack the full trial table; reload each screen view.
            views = [lead_plan.plan_view(conn, item["screen_code"]) for item in views]

    if args.json:
        print(
            json.dumps(
                views if len(views) != 1 else views[0],
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        )
        return 0
    for index, view in enumerate(views):
        if index:
            print("\n" + "=" * 72)
        print(render_text(view))
    return 0


if __name__ == "__main__":
    sys.exit(main())
