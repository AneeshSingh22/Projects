"""Find every after-timeout possession for a team, draw it, and group look-alike plays.

    python scripts/decode_team.py --team GSW

Writes out/<TEAM>/: one diagram per possession, possessions.csv, and playbook.md
(diagrams grouped by cluster = candidate set plays for you to name).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
import py7zr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from playbook import after_timeout_possessions, load_game, load_pbp  # noqa: E402
from playbook.cluster import cluster, distance_matrix, resample  # noqa: E402
from playbook.plot import draw_possession  # noqa: E402


def game_id_of(seven: Path) -> str:
    with py7zr.SevenZipFile(seven) as z:
        return Path(next(n for n in z.getnames() if n.endswith(".json"))).stem


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--team", required=True)
    ap.add_argument("--data", type=Path, default=ROOT / "data" / "raw")
    ap.add_argument("--out", type=Path, default=ROOT / "out")
    ap.add_argument("--only-own-timeouts", action="store_true",
                    help="Keep only timeouts the team itself called (skip TV/opponent timeouts)")
    ap.add_argument("--frontcourt-only", action="store_true",
                    help="Keep only frontcourt inbounds (sideline/baseline out-of-bounds sets)")
    ap.add_argument("--max-feet", type=float, default=12.0, help="Cluster threshold (smaller = stricter)")
    args = ap.parse_args()
    team = args.team.upper()
    out = args.out / team
    (out / "plays").mkdir(parents=True, exist_ok=True)

    possessions = []
    for seven in sorted((args.data / "tracking").glob(f"*.{team}.*7z")):
        gid = game_id_of(seven)
        pbp_path = args.data / "pbp" / f"{gid}.csv"
        if not pbp_path.exists():
            print("missing play-by-play for", seven.name)
            continue
        print("loading", seven.name)
        game = load_game(seven)
        names = {pid: p["name"] for t in (game.home, game.visitor) for pid, p in t.players.items()}
        for pos in after_timeout_possessions(game, load_pbp(pbp_path), only_team=team):
            if args.only_own_timeouts and pos.caller != team:
                continue
            if args.frontcourt_only and not pos.frontcourt:
                continue
            possessions.append((pos, names))
    print(f"{len(possessions)} after-timeout possessions for {team}")
    if not possessions:
        return

    trajs = [resample(p) for p, _ in possessions]
    labels = cluster(distance_matrix(trajs), max_feet=args.max_feet)

    rows = []
    for i, ((pos, names), lab) in enumerate(zip(possessions, labels)):
        img = f"plays/{i:03d}_{pos.game_id}_Q{pos.period}_{int(pos.clock_s)}.png"
        draw_possession(pos, out / img, names=names, title=f"#{i}  cluster {lab}  |  {pos.label}")
        rows.append(dict(id=i, cluster=int(lab), game_id=pos.game_id, date=pos.date, opponent=pos.defense,
                         period=pos.period, clock_s=pos.clock_s, caller=pos.caller,
                         late_close=pos.late_close, frontcourt=pos.frontcourt, outcome=pos.outcome, image=img))
    df = pd.DataFrame(rows)
    df.to_csv(out / "possessions.csv", index=False)

    # Markdown "playbook": biggest clusters first (sets the team runs again and again).
    lines = [f"# {team} after-timeout playbook (candidate sets)\n",
             f"{len(df)} possessions, {df.cluster.nunique()} groups. Name the groups that look like real sets.\n"]
    for lab, grp in sorted(df.groupby("cluster"), key=lambda kv: -len(kv[1])):
        lines.append(f"\n## Group {lab} ({len(grp)} possessions)\n")
        for _, r in grp.iterrows():
            lines.append(f"![#{r.id}]({r.image})")
    (out / "playbook.md").write_text("\n".join(lines) + "\n")
    print("wrote", out / "playbook.md")


if __name__ == "__main__":
    main()
