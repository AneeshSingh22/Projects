"""Turn per-frame video detections into the same tracking format as the SportVU data,
so the Phase 1 code (actions, play types, replay page) runs on broadcast video.

Video tracks break all the time (occlusion, players leaving the frame), so instead of
trusting track IDs we keep 5 "slots" per team and match detections to slots frame by
frame (Hungarian algorithm on court distance). Then positions are resampled to 25 fps
and lightly smoothed.
"""
from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
from collections import Counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playbook.possessions import Possession  # noqa: E402

FPS = 25
BASKETS = np.array([[5.25, 25.0], [88.75, 25.0]])


def team_slots(results, times, team: str, n: int = 5, max_speed_fts: float = 22.0, min_len: int = 6):
    """(T, n, 2) positions per frame for one team, NaN where nobody is known.

    The tracker gives short "tracklets" (one per track ID) that break whenever players
    cross or get hidden. We stitch tracklets end-to-start into at most n identities:
    a tracklet continues an identity if it starts after that identity's last tracklet
    ended, close enough that the player could have run there (max_speed_fts)."""
    T = len(results)
    times = np.asarray(times, float)
    pieces: dict[int, list[tuple[int, float, float]]] = {}
    team_votes: dict[int, Counter] = {}
    for i, r in enumerate(results):
        for p in r.players:
            team_votes.setdefault(p.track_id, Counter())[p.team] += 1
            pieces.setdefault(p.track_id, []).append((i, *p.court))
    tracklets = []
    for tid, rows in pieces.items():
        if team_votes[tid].most_common(1)[0][0] != team or len(rows) < min_len:
            continue
        arr = np.array(rows)
        tracklets.append(dict(frames=arr[:, 0].astype(int), xy=arr[:, 1:3]))
    tracklets.sort(key=lambda tk: tk["frames"][0])

    ids: list[list[dict]] = []
    for tk in tracklets:
        s0, p0 = tk["frames"][0], tk["xy"][:3].mean(axis=0)
        best, best_cost = None, 1e9
        for k, chain in enumerate(ids):
            last = chain[-1]
            e = last["frames"][-1]
            if e >= s0 + 2:          # overlaps in time: can't be the same player
                continue
            dt = max(times[s0] - times[e], 1 / 30)
            d = np.linalg.norm(p0 - last["xy"][-3:].mean(axis=0))
            if d > max_speed_fts * dt + 3.0:
                continue
            cost = d + 2.0 * dt
            if cost < best_cost:
                best, best_cost = k, cost
        if best is None and len(ids) < n:
            ids.append([tk])
        elif best is not None:
            ids[best].append(tk)
        # else: a 6th simultaneous "player" (usually a mis-coloured ref or fan): dropped

    out = np.full((T, n, 2), np.nan)
    for k, chain in enumerate(ids):
        for tk in chain:
            out[tk["frames"], k] = tk["xy"]
    return out


def _resample(times, arr, grid, max_gap=0.6):
    """Interpolate (T, ..., 2) onto the grid, leaving NaN across gaps longer than max_gap."""
    shp = arr.shape[1:]
    flat = arr.reshape(len(times), -1)
    res = np.full((len(grid), flat.shape[1]), np.nan)
    for c in range(flat.shape[1]):
        ok = np.isfinite(flat[:, c])
        if ok.sum() < 2:
            continue
        tt, vv = times[ok], flat[ok, c]
        v = np.interp(grid, tt, vv)
        # blank out grid points far from any real sample
        idx = np.searchsorted(tt, grid)
        lo = np.abs(grid - tt[np.clip(idx - 1, 0, len(tt) - 1)])
        hi = np.abs(tt[np.clip(idx, 0, len(tt) - 1)] - grid)
        v[np.minimum(lo, hi) > max_gap] = np.nan
        v[(grid < tt[0] - 0.05) | (grid > tt[-1] + 0.05)] = np.nan
        res[:, c] = v
    return res.reshape((len(grid),) + shp)


def _break_jumps(arr, max_step_ft=2.5):
    """A slot handed from one player to another 'teleports'. Nobody moves 2.5 ft in
    1/25 s (that's ~43 mph), so blank those samples: the replay then shows a gap."""
    out = arr.copy()
    step = np.linalg.norm(np.diff(arr, axis=0), axis=-1)       # (T-1, n)
    bad = np.zeros(arr.shape[:2], bool)
    bad[1:] |= step > max_step_ft
    for k in range(1, 4):                                       # widen the gap a little
        bad[:-k] |= bad[k:]
    out[bad] = np.nan
    return out


def _smooth(arr, k=7):
    """Centered moving average along time that skips NaNs."""
    out = np.full_like(arr, np.nan)
    T = len(arr)
    for i in range(T):
        win = arr[max(0, i - k // 2): i + k // 2 + 1]
        with np.errstate(all="ignore"), warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            m = np.nanmean(win, axis=0)
        out[i] = np.where(np.isfinite(arr[i]), m, np.nan)
    return out


def to_possession(results, times, colors, label: str, date: str = "", outcome: str = "") -> Possession:
    """Build a Possession (offense attacking the right basket, like the SportVU clips)."""
    calibrated = [i for i, r in enumerate(results) if r.calibrated]
    if not calibrated:
        raise ValueError("no calibrated frames")
    results = [results[i] for i in calibrated]
    times = np.asarray([times[i] for i in calibrated], float)
    a, b = colors.names
    A, B = team_slots(results, times, a), team_slots(results, times, b)

    grid = np.arange(times[0], times[-1], 1 / FPS)
    A, B = _break_jumps(_resample(times, A, grid)), _break_jumps(_resample(times, B, grid))
    A, B = _smooth(A), _smooth(B)
    inside = lambda arr: np.where(((arr[..., 0:1] < -2) | (arr[..., 0:1] > 96) | (arr[..., 1:2] < -2) | (arr[..., 1:2] > 52)), np.nan, arr)
    A, B = inside(A), inside(B)
    ball = np.full((len(times), 2), np.nan)
    for i, r in enumerate(results):
        if r.ball_court is not None:
            ball[i] = r.ball_court
    ball = _resample(times, ball[:, None, :], grid)[:, 0]

    # Which basket is being attacked: the one the players crowd around.
    allp = np.concatenate([A.reshape(-1, 2), B.reshape(-1, 2)])
    allp = allp[np.isfinite(allp[:, 0])]
    basket = BASKETS[int(np.argmin([np.linalg.norm(allp - bk, axis=1).mean() for bk in BASKETS]))]
    # Defense stands between the ball and the rim: the closer team on average defends.
    dA = np.nanmean(np.linalg.norm(A - basket, axis=-1))
    dB = np.nanmean(np.linalg.norm(B - basket, axis=-1))
    off, dfn, off_name, def_name = (A, B, a, b) if dA > dB else (B, A, b, a)
    if basket[0] < 47:  # flip so the offense attacks the right basket
        for arr in (off, dfn, ball):
            arr[..., 0] = 94 - arr[..., 0]
            arr[..., 1] = 50 - arr[..., 1]

    t = grid - grid[0]
    ids = np.arange(1, 6)
    names = {int(i): f"{off_name} {i}" for i in ids} | {int(100 + i): f"{def_name} {i}" for i in ids}
    return Possession(
        game_id="video", date=date, period=0, clock_s=0.0, offense_id=0, offense=off_name, defense=def_name,
        caller="", late_close=False, outcome=outcome or label, t=t, off_ids=ids, off_xy=off, def_xy=dfn,
        ball_xy=ball, ball_z=np.full(len(t), np.nan), inbound_i=0, set_i=0, end_i=len(t), shot_i=-1,
        end_type="unknown", names=names, source="video",
    )
