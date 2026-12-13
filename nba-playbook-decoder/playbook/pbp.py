"""Play-by-play helpers: find timeouts and the score situation around them.

Uses the stats.nba.com play-by-play columns (the same ones `nba_api` returns and the
public `nba-movement-data` repo stores as data/events/<game_id>.csv).

EVENTMSGTYPE codes: 1 made shot, 2 missed shot, 3 free throw, 4 rebound,
5 turnover, 6 foul, 7 violation, 8 substitution, 9 timeout, 10 jump ball,
12 period start, 13 period end.
"""
from __future__ import annotations

import pandas as pd

MADE, MISS, FREE_THROW, REBOUND, TURNOVER, FOUL, VIOLATION, SUB, TIMEOUT = 1, 2, 3, 4, 5, 6, 7, 8, 9
POSSESSION_ENDERS = {MADE, MISS, TURNOVER}


def clock_to_seconds(s: str) -> float:
    m, sec = str(s).split(":")
    return int(m) * 60 + float(sec)


def load_pbp(path) -> pd.DataFrame:
    df = pd.read_csv(path)
    df = df.sort_values(["PERIOD", "EVENTNUM"]).reset_index(drop=True)
    df["clock_s"] = df["PCTIMESTRING"].map(clock_to_seconds)
    # Running score margin from the home team's view ("TIE" -> 0), carried forward.
    margin = df["SCOREMARGIN"].replace("TIE", 0)
    df["home_margin"] = pd.to_numeric(margin, errors="coerce").ffill().fillna(0).astype(int)
    desc = (
        df["HOMEDESCRIPTION"].fillna("") + " | " + df["NEUTRALDESCRIPTION"].fillna("")
        + " | " + df["VISITORDESCRIPTION"].fillna("")
    )
    df["desc"] = desc.str.strip(" |")
    return df


def timeouts(df: pd.DataFrame, home_id: int, visitor_id: int) -> pd.DataFrame:
    """One row per timeout with who called it (team id, or 0 for official/TV timeouts)."""
    t = df[df["EVENTMSGTYPE"] == TIMEOUT].copy()

    def caller(row) -> int:
        if isinstance(row["HOMEDESCRIPTION"], str) and "Timeout" in row["HOMEDESCRIPTION"]:
            return home_id
        if isinstance(row["VISITORDESCRIPTION"], str) and "Timeout" in row["VISITORDESCRIPTION"]:
            return visitor_id
        return 0

    t["caller_team_id"] = t.apply(caller, axis=1)
    return t


def _is_live_foul(desc: str) -> bool:
    """Personal / shooting / loose-ball / offensive fouls stop the play. Technicals and
    defensive 3 seconds don't change who has the ball."""
    d = desc.upper()
    return "FOUL" in d and "T.FOUL" not in d and "TECHNICAL" not in d and "DEF. 3 SEC" not in d


def next_possession_end(df: pd.DataFrame, after_idx: int) -> pd.Series | None:
    """First shot, turnover or foul after the given row in the same period."""
    period = df.loc[after_idx, "PERIOD"]
    later = df.loc[after_idx + 1:]
    later = later[later["PERIOD"] == period]
    for _, row in later.iterrows():
        if row["EVENTMSGTYPE"] in POSSESSION_ENDERS:
            return row
        if row["EVENTMSGTYPE"] == FOUL and _is_live_foul(row["desc"]):
            return row
    return None


def possession_result(df: pd.DataFrame, end: pd.Series | None, team_ids: tuple[int, int]) -> dict:
    """How the possession ended, who finished it, points scored, which team had the ball."""
    out = dict(end_type="unknown", player_id=0, player="", assist="", points=0,
               three=False, offense_id=None)
    if end is None:
        return out
    etype, desc = int(end["EVENTMSGTYPE"]), str(end["desc"])
    p1_team = int(end["PLAYER1_TEAM_ID"]) if pd.notna(end["PLAYER1_TEAM_ID"]) else None
    out["player_id"] = int(end["PLAYER1_ID"]) if pd.notna(end["PLAYER1_ID"]) else 0
    out["player"] = str(end["PLAYER1_NAME"]) if pd.notna(end["PLAYER1_NAME"]) else ""
    out["three"] = "3PT" in desc

    if etype in (MADE, MISS):
        out.update(end_type="made" if etype == MADE else "miss", offense_id=p1_team,
                   points=(3 if out["three"] else 2) if etype == MADE else 0)
        if etype == MADE and pd.notna(end["PLAYER2_NAME"]):
            out["assist"] = str(end["PLAYER2_NAME"])
    elif etype == TURNOVER:
        out.update(end_type="turnover", offense_id=p1_team)
    elif etype == FOUL:
        d = desc.upper()
        if "OFF.FOUL" in d or "OFFENSIVE CHARGE" in d:
            out.update(end_type="turnover", offense_id=p1_team)
        else:
            # Defensive foul: the other team had the ball. Count the free throws that follow.
            other = [t for t in team_ids if t != p1_team]
            out.update(end_type="fouled", offense_id=other[0] if other else None, player="", player_id=0)
            later = df.loc[end.name + 1:]
            for _, row in later.iterrows():
                if row["EVENTMSGTYPE"] in (SUB, TIMEOUT):
                    continue
                if row["EVENTMSGTYPE"] != FREE_THROW:
                    break
                if not out["player"]:
                    out["player"] = str(row["PLAYER1_NAME"])
                    out["player_id"] = int(row["PLAYER1_ID"])
                if "MISS" not in str(row["desc"]).upper():
                    out["points"] += 1
            if out["player"]:
                out["end_type"] = "free throws"
    return out
