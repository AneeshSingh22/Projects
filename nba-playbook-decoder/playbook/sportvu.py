"""Load 2015-16 NBA SportVU tracking logs into a clean, game-wide timeline.

Raw format (one JSON per game, usually shipped as .7z):
    {"gameid", "gamedate", "events": [{"eventId", "home", "visitor", "moments": [...]}]}
Each moment is:
    [period, wall_clock_ms, game_clock_s, shot_clock_s, None,
     [[team_id, player_id, x, y, z], ...]]   # first entity is the ball (team_id == -1)

Court is 94 x 50 feet, origin at a corner. Moments are sampled at 25 Hz and the
same moment often appears in several consecutive events, so we de-duplicate by
wall clock.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

COURT_LENGTH = 94.0
COURT_WIDTH = 50.0


@dataclass
class Team:
    team_id: int
    abbr: str
    name: str
    players: dict[int, dict] = field(default_factory=dict)  # player_id -> {name, jersey, position}


@dataclass
class Game:
    game_id: str
    date: str
    home: Team
    visitor: Team
    # One row per moment (sorted by wall clock):
    period: np.ndarray       # (T,) int
    wall_ms: np.ndarray      # (T,) int64
    game_clock: np.ndarray   # (T,) float, seconds left in period
    shot_clock: np.ndarray   # (T,) float (nan when off)
    ball: np.ndarray         # (T, 3) x, y, z
    player_ids: np.ndarray   # (T, 10) int, 0 when missing
    team_ids: np.ndarray     # (T, 10) int
    xy: np.ndarray           # (T, 10, 2) float, nan when missing

    def team(self, team_id: int) -> Team:
        return self.home if team_id == self.home.team_id else self.visitor

    def player_name(self, player_id: int) -> str:
        for t in (self.home, self.visitor):
            if player_id in t.players:
                return t.players[player_id]["name"]
        return str(player_id)

    def __len__(self) -> int:
        return len(self.wall_ms)


def _read_raw(path: Path) -> dict:
    path = Path(path)
    if path.suffix == ".7z":
        import tempfile

        import py7zr  # only needed for the compressed logs

        with tempfile.TemporaryDirectory() as tmp, py7zr.SevenZipFile(path) as z:
            z.extractall(tmp)
            json_path = next(Path(tmp).rglob("*.json"))
            with open(json_path) as f:
                return json.load(f)
    with open(path) as f:
        return json.load(f)


def _team(raw: dict) -> Team:
    players = {
        p["playerid"]: {
            "name": f'{p["firstname"]} {p["lastname"]}',
            "jersey": p.get("jersey"),
            "position": p.get("position"),
        }
        for p in raw["players"]
    }
    return Team(raw["teamid"], raw["abbreviation"], raw["name"], players)


def load_game(path: str | Path) -> Game:
    """Load a SportVU game (.json or .7z) into a de-duplicated timeline."""
    raw = _read_raw(Path(path))
    events = [e for e in raw["events"] if e.get("moments")]
    first = events[0]
    home, visitor = _team(first["home"]), _team(first["visitor"])

    seen: dict[int, list] = {}
    for ev in events:
        for m in ev["moments"]:
            seen.setdefault(m[1], m)  # wall clock ms is unique per moment
    moments = [seen[k] for k in sorted(seen)]

    T = len(moments)
    period = np.zeros(T, dtype=np.int16)
    wall = np.zeros(T, dtype=np.int64)
    gclock = np.full(T, np.nan)
    sclock = np.full(T, np.nan)
    ball = np.full((T, 3), np.nan)
    pids = np.zeros((T, 10), dtype=np.int64)
    tids = np.zeros((T, 10), dtype=np.int64)
    xy = np.full((T, 10, 2), np.nan)

    for i, m in enumerate(moments):
        period[i], wall[i] = m[0], m[1]
        gclock[i] = m[2] if m[2] is not None else np.nan
        sclock[i] = m[3] if m[3] is not None else np.nan
        ents = m[5]
        j = 0
        for ent in ents:
            if ent[0] == -1:
                ball[i] = ent[2:5]
            elif j < 10:
                tids[i, j], pids[i, j] = ent[0], ent[1]
                xy[i, j] = ent[2:4]
                j += 1

    return Game(
        game_id=raw["gameid"], date=raw["gamedate"], home=home, visitor=visitor,
        period=period, wall_ms=wall, game_clock=gclock, shot_clock=sclock,
        ball=ball, player_ids=pids, team_ids=tids, xy=xy,
    )
