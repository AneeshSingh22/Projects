"""Download 2015-16 SportVU tracking logs + play-by-play for one team.

    python scripts/download_data.py --team GSW --max-games 10

Sources (both public GitHub repos):
  tracking:     github.com/linouk23/NBA-Player-Movements  (~6 MB per game, .7z)
  play-by-play: github.com/sealneaward/nba-movement-data   (data/events/<game_id>.csv)
The dataset covers roughly Oct 27 2015 - Jan 23 2016 (636 games).
"""
from __future__ import annotations

import argparse
import urllib.request
from pathlib import Path

import py7zr

ROOT = Path(__file__).resolve().parents[1]
TRACKING_URL = "https://raw.githubusercontent.com/linouk23/NBA-Player-Movements/master/data/2016.NBA.Raw.SportVU.Game.Logs/{name}"
PBP_URL = "https://raw.githubusercontent.com/sealneaward/nba-movement-data/master/data/events/{game_id}.csv"


def fetch(url: str, dest: Path) -> None:
    if dest.exists() and dest.stat().st_size > 0:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    tmp.rename(dest)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--team", required=True, help="Team abbreviation, e.g. GSW, SAS, CLE")
    ap.add_argument("--max-games", type=int, default=10)
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "raw")
    args = ap.parse_args()

    names = (ROOT / "data" / "games_index.txt").read_text().split()
    team = args.team.upper()
    games = [n for n in names if f".{team}." in n][: args.max_games]
    print(f"{len(games)} {team} games")

    for name in games:
        seven = args.out / "tracking" / name
        print("tracking", name)
        fetch(TRACKING_URL.format(name=name), seven)
        with py7zr.SevenZipFile(seven) as z:
            game_id = Path(next(n for n in z.getnames() if n.endswith(".json"))).stem
        print("  pbp", game_id)
        fetch(PBP_URL.format(game_id=game_id), args.out / "pbp" / f"{game_id}.csv")


if __name__ == "__main__":
    main()
