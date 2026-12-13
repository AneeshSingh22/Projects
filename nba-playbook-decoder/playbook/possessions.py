"""Cut out the possession that follows each timeout ("after timeout", ATO).

For every timeout we take the tracking from a short lead-in before the inbound
(the clock is stopped while the play is being set up) until the possession ends
(shot or turnover from play-by-play), capped at `max_seconds`. Coordinates are
flipped so the offense always attacks the basket on the right (x = 88.75, y = 25).
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from .pbp import next_possession_end, possession_result, timeouts
from .sportvu import COURT_LENGTH, COURT_WIDTH, Game

LATE_CLOSE_SECONDS = 120   # last 2 minutes of the 4th quarter or overtime...
LATE_CLOSE_MARGIN = 5      # ...with the score within 5
STOPPED_MOMENTS = 25       # clock frozen for 1 s (25 Hz) = dead ball
MAX_MISSED_START = 4.0     # tracking may start a few seconds after the inbound
SHOT_TAIL_SECONDS = 2.2    # replay keeps the ball flight after the release
END_TAIL_SECONDS = 1.0     # ...and a second after a turnover / foul


@dataclass
class Possession:
    game_id: str
    date: str
    period: int
    clock_s: float              # game clock when the timeout was called
    offense_id: int
    offense: str                # team abbreviation
    defense: str
    caller: str                 # who called the timeout ("" for official/TV timeouts)
    late_close: bool
    outcome: str                # play-by-play text of the possession's end
    t: np.ndarray               # (T,) seconds since the start of the clip
    off_ids: np.ndarray         # (5,) offensive player ids
    off_xy: np.ndarray          # (T, 5, 2) offense positions, normalized
    def_xy: np.ndarray          # (T, 5, 2) defense positions, normalized
    ball_xy: np.ndarray         # (T, 2) ball position, normalized
    ball_z: np.ndarray          # (T,) ball height in feet
    inbound_i: int = 0          # index into t where the game clock starts running
    set_i: int = 0              # index where the half-court set starts (ball crosses half court)
    end_i: int = 0              # analysis window is [:end_i]; frames after are the replay tail
    shot_i: int = -1            # index of the shot release (-1 when no shot)
    end_type: str = ""          # made / miss / turnover / free throws / fouled / unknown
    finisher: str = ""          # shooter, player who turned it over, or free-throw shooter
    finisher_id: int = 0
    assist: str = ""
    points: int = 0
    three: bool = False
    names: dict | None = None   # player_id -> name for everyone on the floor
    source: str = "sportvu"     # "sportvu" tracking data or "video" (broadcast tracking)

    @property
    def inbound_t(self) -> float:
        return float(self.t[self.inbound_i])

    @property
    def frontcourt(self) -> bool:
        """Ball inbounded in the frontcourt (sideline/baseline out of bounds play)."""
        return self.set_i - self.inbound_i < 5

    def analysis(self) -> "Possession":
        """The play itself, without the replay tail (ball flight, rebound...)."""
        e = self.end_i or len(self.t)
        return replace(self, t=self.t[:e], off_xy=self.off_xy[:e], def_xy=self.def_xy[:e],
                       ball_xy=self.ball_xy[:e], ball_z=self.ball_z[:e], end_i=e)

    @property
    def set_t(self) -> float:
        return float(self.t[self.set_i])

    @property
    def label(self) -> str:
        m, s = divmod(int(self.clock_s), 60)
        tag = " LATE+CLOSE" if self.late_close else ""
        return f"{self.date} {self.offense} vs {self.defense} Q{self.period} {m}:{s:02d}{tag}"


def _track(game: Game, idx: np.ndarray, pid: int) -> np.ndarray:
    """(T, 2) track for one player over the moment indices, gaps linearly filled."""
    out = np.full((len(idx), 2), np.nan)
    for k, i in enumerate(idx):
        hit = np.where(game.player_ids[i] == pid)[0]
        if len(hit):
            out[k] = game.xy[i, hit[0]]
    for d in range(2):
        col = out[:, d]
        ok = ~np.isnan(col)
        if ok.sum() >= 2:
            out[:, d] = np.interp(np.arange(len(col)), np.where(ok)[0], col[ok])
    return out


def _inbound_index(gc: np.ndarray, wall: np.ndarray, clock: float) -> int | None:
    """Index where the game clock restarts after the timeout.

    The logs usually drop the dead time entirely (a wall-clock gap of a minute or
    more) and sometimes keep a frozen-clock stretch instead. Play-by-play clocks
    are whole seconds and the first second or two after the restart can be
    missing, so we accept a restart a few seconds below the timeout time."""
    dead = False   # are we inside a dead-ball stretch (gap or frozen clock)?
    frozen_run = 0
    for k in range(1, len(gc) - 1):
        if wall[k] - wall[k - 1] > 2000:
            dead = True
        frozen_run = frozen_run + 1 if abs(gc[k] - gc[k - 1]) < 1e-3 else 0
        if frozen_run >= STOPPED_MOMENTS:
            dead = True
        running = gc[k + 1] < gc[k] - 1e-3
        if dead and running:
            if clock - MAX_MISSED_START <= gc[k] <= clock + 1.0:
                return k
            dead = False
        if gc[k] < clock - MAX_MISSED_START:
            break
    return None


def _ball_handler_team(game: Game, idx: np.ndarray) -> int | None:
    """Team of whoever is closest to the ball most often (ball near the floor)."""
    votes: dict[int, int] = {}
    for i in idx:
        b = game.ball[i]
        if np.isnan(b[0]) or b[2] > 9:
            continue
        d = np.linalg.norm(game.xy[i] - b[:2], axis=1)
        if np.all(np.isnan(d)):
            continue
        j = int(np.nanargmin(d))
        if d[j] < 4:
            votes[int(game.team_ids[i, j])] = votes.get(int(game.team_ids[i, j]), 0) + 1
    return max(votes, key=votes.get) if votes else None


def after_timeout_possessions(
    game: Game,
    pbp: pd.DataFrame,
    lead_in: float = 3.0,
    max_seconds: float = 20.0,
    only_team: str | None = None,
    max_backcourt_seconds: float = 12.0,
) -> list[Possession]:
    """The clip runs until the possession ends (shot release, turnover, foul), at most
    `max_seconds` after the set starts in the half court: the inbound
    for sideline/baseline plays, or the moment the ball crosses half court when it
    was inbounded in the backcourt (bringing it up can take up to
    `max_backcourt_seconds` and isn't part of the play)."""
    out: list[Possession] = []
    used_starts: set[int] = set()   # back-to-back timeouts lead to the same possession
    to = timeouts(pbp, game.home.team_id, game.visitor.team_id)
    abbr = {game.home.team_id: game.home.abbr, game.visitor.team_id: game.visitor.abbr}

    for row_idx, row in to.iterrows():
        period, clock = int(row["PERIOD"]), float(row["clock_s"])
        in_period = np.where(game.period == period)[0]
        if len(in_period) == 0:
            continue
        gc = game.game_clock[in_period]
        k = _inbound_index(gc, game.wall_ms[in_period], clock)
        if k is None:
            continue
        start_i = int(in_period[k])
        if start_i in used_starts:
            continue

        end = next_possession_end(pbp, row_idx)
        # Play-by-play clocks are whole seconds (rounded down), so the event happened
        # somewhere in [clock, clock + 1). Cut half a second after the latest it could be.
        end_clock = float(end["clock_s"]) - 0.5 if end is not None else -1.0
        result = possession_result(pbp, end, (game.home.team_id, game.visitor.team_id))
        is_shot = result["end_type"] in ("made", "miss")

        # Lead-in: the dead-ball seconds while the play is being set up.
        lead = in_period[:k]
        lead = lead[game.wall_ms[lead] >= game.wall_ms[start_i] - lead_in * 1000]
        lead = lead[np.abs(np.diff(game.game_clock[np.append(lead, start_i)])) < 1e-3]  # frozen clock only
        # Live part: until the play-by-play says the possession ended, the clock stops
        # (made basket / foul / out of bounds), or max_seconds pass.
        live = [start_i]
        still = 0
        for j in range(k + 1, len(in_period)):
            i = in_period[j]
            if gc[j] < end_clock or game.wall_ms[i] - game.wall_ms[start_i] > (max_seconds + max_backcourt_seconds) * 1000:
                break
            still = still + 1 if abs(gc[j] - gc[j - 1]) < 1e-3 else 0
            if still >= STOPPED_MOMENTS:
                live = live[:-STOPPED_MOMENTS + 1]
                break
            live.append(i)
        live = np.array(live, dtype=lead.dtype)
        release = -1
        if is_shot:
            # The play ends at the release: first time the ball goes up above ~9 ft
            # within ~3 s before the play-by-play shot time (it logs when the shot lands).
            near_shot = game.game_clock[live] <= float(end["clock_s"]) + 3.0
            up = np.where(near_shot & (game.ball[live, 2] > 9.0))[0]
            if len(up):
                release = int(up[0])
                live = live[: release + 13]  # + ~0.5 s
        # Tail: keep the ball flight / what happens next for the replay (not for analysis).
        tail_s = SHOT_TAIL_SECONDS if release >= 0 else END_TAIL_SECONDS
        ref = live[release] if release >= 0 else live[-1]
        tail = []
        prev = live[-1]
        for j in range(int(np.searchsorted(in_period, live[-1])) + 1, len(in_period)):
            i = in_period[j]
            if game.wall_ms[i] - game.wall_ms[prev] > 200 or game.wall_ms[i] - game.wall_ms[ref] > tail_s * 1000:
                break
            tail.append(i)
            prev = i
        n_lead, n_live = len(lead), len(live)
        live = np.concatenate([live, np.array(tail, dtype=lead.dtype)])
        sel = np.concatenate([lead, live])
        if n_live < 25:  # < 1 s of live ball
            continue

        # Who has the ball: trust play-by-play (shooter / player who turned it over / fouled team).
        off_id = result["offense_id"] if result["offense_id"] in abbr else None
        if off_id is None:
            off_id = _ball_handler_team(game, sel)
        if off_id is None:
            continue
        def_id = game.visitor.team_id if off_id == game.home.team_id else game.home.team_id
        if only_team and abbr[off_id] != only_team:
            continue

        first = sel[np.argmax(~np.isnan(game.xy[sel, :, 0]).sum(axis=1) == 10)]
        off_ids = game.player_ids[first][game.team_ids[first] == off_id][:5]
        def_ids = game.player_ids[first][game.team_ids[first] == def_id][:5]
        if len(off_ids) < 5 or len(def_ids) < 5:
            continue

        off_xy = np.stack([_track(game, sel, p) for p in off_ids], axis=1)
        def_xy = np.stack([_track(game, sel, p) for p in def_ids], axis=1)
        ball_xy = game.ball[sel, :2].copy()
        ball_z = game.ball[sel, 2].copy()

        # Attack direction: where the ball spends the back half of the clip.
        tail = ball_xy[len(ball_xy) // 2:, 0]
        attacking_right = np.nanmean(tail) > COURT_LENGTH / 2 if np.any(~np.isnan(tail)) else True
        if not attacking_right:
            for arr in (off_xy, def_xy, ball_xy):
                arr[..., 0] = COURT_LENGTH - arr[..., 0]
                arr[..., 1] = COURT_WIDTH - arr[..., 1]

        # Where the set starts: the inbound if it was in the frontcourt, otherwise the
        # first moment the ball is past half court. Trim everything after max_seconds.
        inbound_i = int(np.searchsorted(sel, start_i))
        past_half = np.where((ball_xy[inbound_i:, 0] > COURT_LENGTH / 2 + 1))[0]
        if len(past_half) == 0:
            continue
        set_i = inbound_i + int(past_half[0])
        if set_i - inbound_i > max_backcourt_seconds * 25:
            continue
        t_all = (game.wall_ms[sel] - game.wall_ms[sel][0]) / 1000.0
        end_i = n_lead + n_live   # analysis window ends here; the rest is replay tail
        if end_i <= set_i + 10:
            continue
        play_end_t = min(t_all[end_i - 1], t_all[set_i] + max_seconds)
        end_i = int(np.sum(t_all <= play_end_t))
        keep = t_all <= play_end_t + tail_s
        shot_i = n_lead + release if release >= 0 and n_lead + release < end_i else -1
        off_xy, def_xy, ball_xy, ball_z, t_all = off_xy[keep], def_xy[keep], ball_xy[keep], ball_z[keep], t_all[keep]

        home_margin = int(row["home_margin"])
        late_close = period >= 4 and clock <= LATE_CLOSE_SECONDS and abs(home_margin) <= LATE_CLOSE_MARGIN

        used_starts.add(start_i)
        out.append(Possession(
            game_id=game.game_id, date=game.date, period=period, clock_s=clock,
            offense_id=off_id, offense=abbr[off_id], defense=abbr[def_id],
            caller=abbr.get(int(row["caller_team_id"]), ""), late_close=late_close,
            outcome=end["desc"] if end is not None else "",
            t=t_all, off_ids=off_ids, off_xy=off_xy, def_xy=def_xy, ball_xy=ball_xy, ball_z=ball_z,
            inbound_i=inbound_i, set_i=set_i, end_i=end_i, shot_i=shot_i,
            end_type=result["end_type"], finisher=result["player"], finisher_id=result["player_id"],
            assist=result["assist"], points=result["points"], three=result["three"],
            names={pid: game.player_name(int(pid)) for pid in np.concatenate([off_ids, def_ids])},
        ))
    return out
