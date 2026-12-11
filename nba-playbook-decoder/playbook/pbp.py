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


def next_possession_end(df: pd.DataFrame, after_idx: int) -> pd.Series | None:
    """First shot / turnover after the given row in the same period."""
    period = df.loc[after_idx, "PERIOD"]
    later = df.loc[after_idx + 1:]
    later = later[later["PERIOD"] == period]
    hits = later[later["EVENTMSGTYPE"].isin(POSSESSION_ENDERS)]
    return None if hits.empty else hits.iloc[0]
