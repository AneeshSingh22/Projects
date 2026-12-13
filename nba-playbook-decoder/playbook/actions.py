"""Turn raw player paths into basketball actions.

From the tracking alone (25 frames a second, positions in feet) we detect:

  inbound type   SLOB (sideline), BLOB (baseline) or backcourt
  formation      Horns (two bigs at the elbows) or Box (4 players around the lane, for BLOBs)
  ball handler   whoever is within 3 ft of the ball while it's below ~8.5 ft
  pass/handoff   ball handler changes (handoff = the two are within 5 ft)
  ball screen    a slower teammate within 6 ft of the moving ball handler, with a
                 defender caught between them (the one getting screened) -> pick-and-roll / pick-and-pop
  off-ball screen same for a player without the ball -> down screen, back screen,
                 flare/cross screen, or stagger when two screens come back to back
  cut            off-ball player sprints from 14+ ft to inside 6 ft of the rim
  drive          ball handler goes from 18+ ft to inside 9 ft of the rim
  shot type      catch-and-shoot (held < 1.2 s) or off the dribble

Thresholds are first guesses; tune them by watching the replays in playbook.html.
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass

import numpy as np

from .possessions import Possession

FPS = 25
BASKET = np.array([88.75, 25.0])

# Screen thresholds (feet, feet/second). Real screeners often slip or move a bit,
# so "still" is loose; the user must be moving faster than the screener.
SCREEN_DIST = 6.0
SCREENER_MAX_SPEED = 8.0
USER_MIN_SPEED = 6.0


@dataclass
class Action:
    t: float          # seconds into the clip
    kind: str         # pass, handoff, inbound pass, pick-and-roll, pick-and-pop, ball screen,
                      # down screen, back screen, flare screen, stagger screen, cut, drive
    a: int = -1       # main player index (0-4): passer / screener / cutter / driver
    b: int = -1       # other player index: receiver / player using the screen

    def text(self, names: list[str]) -> str:
        A = names[self.a] if self.a >= 0 else "?"
        B = names[self.b] if self.b >= 0 else "?"
        if self.kind in ("pass", "handoff", "inbound pass"):
            return f"{self.kind}: {A} → {B}"
        if self.kind in ("cut", "drive"):
            return f"{A} {self.kind}"
        return f"{self.kind}: {A} for {B}"


def _speed(xy: np.ndarray) -> np.ndarray:
    """(T, N) speed in ft/s, smoothed over ~0.25 s."""
    v = np.zeros(xy.shape[:2])
    v[1:] = np.linalg.norm(np.diff(xy, axis=0), axis=-1) * FPS
    k = np.ones(7) / 7
    return np.stack([np.convolve(np.nan_to_num(v[:, n]), k, mode="same") for n in range(xy.shape[1])], axis=1)


def _segments(labels: np.ndarray, min_len: int = 4) -> list[tuple[int, int, int]]:
    """Runs of the same non-negative label: (label, start, end_exclusive)."""
    out, start = [], 0
    for i in range(1, len(labels) + 1):
        if i == len(labels) or labels[i] != labels[start]:
            if labels[start] >= 0 and i - start >= min_len:
                out.append((int(labels[start]), start, i))
            start = i
    return out


def ball_handler(pos: Possession) -> np.ndarray:
    """(T,) index of the offensive player holding the ball, -1 when nobody / in the air."""
    d = np.linalg.norm(pos.off_xy - pos.ball_xy[:, None, :], axis=-1)
    d = np.where(np.isnan(d), 99, d)
    k = d.argmin(axis=1)
    ok = (d[np.arange(len(k)), k] < 3.0) & (np.nan_to_num(pos.ball_z, nan=99) < 8.5)
    return np.where(ok, k, -1)


def inbound_type(pos: Possession) -> str:
    if pos.source == "video":
        return "half court"
    if not pos.frontcourt:
        return "backcourt"
    # Where was the ball just before / at the inbound? (held out of bounds by the inbounder)
    b = pos.ball_xy[: pos.inbound_i + 8]
    b = b[~np.isnan(b[:, 0])]
    if len(b) == 0:
        return "frontcourt"
    if b[:, 0].max() > 92.0:
        return "BLOB"
    if b[:, 1].min() < 2.5 or b[:, 1].max() > 47.5:
        return "SLOB"
    return "frontcourt"


def formation(pos: Possession, holder: np.ndarray) -> str:
    """Look at the alignment for the first second of the set."""
    a = pos.set_i
    win = slice(a, min(a + FPS, len(pos.t)))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        xy = np.nanmean(pos.off_xy[win], axis=0)  # (5, 2) average spot
    if np.isnan(xy).any():
        return ""
    h = holder[win]
    h = int(np.bincount(h[h >= 0]).argmax()) if np.any(h >= 0) else -1
    others = [k for k in range(5) if k != h]
    elbows = [np.array([74.0, 17.0]), np.array([74.0, 33.0])]
    if h >= 0 and 52 <= xy[h, 0] <= 72 and 15 <= xy[h, 1] <= 35:
        if all(any(np.linalg.norm(xy[k] - e) < 5 for k in others) for e in elbows):
            return "Horns"
    if inbound_type(pos) == "BLOB":
        near_lane = [k for k in others if 70 <= xy[k, 0] <= 93 and 13 <= xy[k, 1] <= 37]
        if len(near_lane) >= 4:
            return "Box"
    return ""


def detect_actions(pos: Possession) -> tuple[list[Action], np.ndarray]:
    xy = pos.off_xy
    T = len(pos.t)
    holder = ball_handler(pos)
    spd = _speed(xy)
    r = np.linalg.norm(xy - BASKET, axis=-1)  # (T, 5) distance to the rim
    start = max(pos.inbound_i - 2, 0)   # passes count from the inbound
    set_start = pos.set_i               # screens/cuts only once the half-court set is on
    acts: list[Action] = []

    # Passes / handoffs from changes of ball handler.
    segs = [s for s in _segments(holder) if s[2] > start]
    for (k1, s1, e1), (k2, s2, e2) in zip(segs, segs[1:]):
        if k1 == k2 or (s2 - e1) > 2.5 * FPS:
            continue
        gap_d = np.linalg.norm(xy[s2, k1] - xy[s2, k2])
        oob = xy[e1 - 1, k1, 0] > 93.5 or xy[e1 - 1, k1, 1] < 0.5 or xy[e1 - 1, k1, 1] > 49.5
        kind = "inbound pass" if oob else ("handoff" if gap_d < 5 and s2 - e1 < 0.5 * FPS else "pass")
        acts.append(Action(pos.t[s2], kind, k1, k2))

    # Screens: screener S nearly still, user U moving, close together, a defender on S.
    dd = np.linalg.norm(xy[:, :, None, :] - pos.def_xy[:, None, :, :], axis=-1)  # (T, 5off, 5def)
    near_def = np.nanmin(np.where(np.isnan(dd), 99, dd), axis=2)                 # (T, 5)
    screens = []
    for S in range(5):
        for U in range(5):
            if S == U:
                continue
            d = np.linalg.norm(xy[:, S] - xy[:, U], axis=-1)
            # a defender caught between them = the one being screened
            sandwich = np.min(np.where(np.isnan(dd[:, S]) | np.isnan(dd[:, U]), 99, np.maximum(dd[:, S], dd[:, U])), axis=1)
            hit = (d < SCREEN_DIST) & (spd[:, S] < SCREENER_MAX_SPEED) & (spd[:, U] > USER_MIN_SPEED) \
                & (spd[:, U] > spd[:, S]) & (near_def[:, S] < 5) & (sandwich < 6) \
                & (xy[:, S, 0] > 58) & (holder != S)
            hit[:set_start] = False
            for _, s, e in _segments(np.where(hit, 0, -1), min_len=3):
                screens.append((s, S, U))
    screens.sort()
    last: dict[tuple[int, int], int] = {}
    for s, S, U in screens:
        if (S, U) in last and s - last[(S, U)] < 1.5 * FPS:
            continue  # same screen re-detected
        last[(S, U)] = s
        t0, t1 = max(s - 15, 0), min(s + 15, T - 1)
        if holder[s] == U or holder[max(s - 5, 0)] == U:
            # After the screen: does the screener dive to the rim or pop out?
            later = slice(s, min(s + int(1.5 * FPS), T))
            kind = "ball screen"
            if np.nanmin(r[later, S]) < r[s, S] - 5:
                kind = "pick-and-roll"
            elif np.nanmax(r[later, S]) > 20 and np.nanmax(r[later, S]) > r[s, S] + 3:
                kind = "pick-and-pop"
        else:
            dr = r[t1, U] - r[t0, U]
            kind = "down screen" if dr > 4 else ("back screen" if dr < -4 else "flare screen")
        acts.append(Action(pos.t[s], kind, S, U))

    # Stagger: same user gets two off-ball screens from different teammates within 1.5 s.
    off_ball = [a for a in acts if a.kind in ("down screen", "back screen", "flare screen")]
    for a1, a2 in zip(off_ball, off_ball[1:]):
        if a1.b == a2.b and a1.a != a2.a and a2.t - a1.t < 1.5:
            a1.kind = "stagger screen"
            acts.remove(a2)

    # Cuts and drives.
    for k in range(5):
        for i in range(set_start, T - 1):
            j = min(i + 2 * FPS, T - 1)
            if xy[i, k, 0] > 60 and r[i, k] > 14 and np.nanmin(r[i:j, k]) < 6 and np.nanmax(spd[i:j, k]) > 10:
                hit = i + int(np.nanargmin(r[i:j, k]))
                kind = "drive" if np.mean(holder[i:hit + 1] == k) > 0.6 else "cut"
                if kind == "drive" or not np.any(holder[i:hit] == k):
                    acts.append(Action(pos.t[i], kind, k, -1))
                break  # one per player is enough

    acts.sort(key=lambda a: a.t)
    return acts, holder


def shot_style(pos: Possession, holder: np.ndarray) -> str:
    """catch & shoot vs off the dribble, from how long the shooter held the ball."""
    if pos.end_type not in ("made", "miss") or not pos.finisher_id:
        return ""
    k = np.where(pos.off_ids == pos.finisher_id)[0]
    if len(k) == 0:
        return ""
    text = pos.outcome.upper()
    if any(w in text for w in ("PULLUP", "PULL-UP", "STEP BACK", "DRIVING", "FADEAWAY", "TURNAROUND")):
        return "off the dribble"
    segs = [s for s in _segments(holder, min_len=2) if s[0] == k[0]]
    if not segs:
        return ""
    # Dribbles break contact with the ball for a moment: glue the shooter's last
    # touches together when the gaps are short.
    _, s, e = segs[-1]
    for _, s2, e2 in reversed(segs[:-1]):
        if s - e2 > 0.6 * FPS:
            break
        s = s2
    return "catch & shoot" if (e - s) / FPS < 1.2 else "off the dribble"


INBOUND_LABEL = {"SLOB": "Sideline OB", "BLOB": "Baseline OB", "frontcourt": "Frontcourt inbound",
                 "backcourt": "Brought up", "half court": "Half court"}
FAMILY_ACTION = {"ball screen": "pick-and-roll", "pick-and-roll": "pick-and-roll", "pick-and-pop": "pick-and-pop",
                 "down screen": "down screen", "back screen": "back screen", "flare screen": "flare screen",
                 "stagger screen": "stagger screen", "handoff": "handoff", "drive": "drive / isolation"}


def play_family(inbound: str, form: str, acts: list[Action]) -> str:
    """A readable play type: how it starts + the first real action.
    e.g. "Sideline OB · down screen" or "Brought up · Horns · pick-and-roll"."""
    first = next((FAMILY_ACTION[a.kind] for a in acts if a.kind in FAMILY_ACTION), "no set action")
    return " · ".join([INBOUND_LABEL.get(inbound, inbound)] + ([form] if form else []) + [first])


def describe(pos: Possession) -> dict:
    """Everything the viewer and the scouting report need about one possession."""
    pos = pos.analysis()
    acts, holder = detect_actions(pos)
    names = [(pos.names or {}).get(int(p), str(p)) for p in pos.off_ids]
    short = [n.split(" ")[-1] for n in names]
    finish = {
        "made": f"{pos.finisher} {'3PT' if pos.three else '2PT'} ✓",
        "miss": f"{pos.finisher} {'3PT' if pos.three else '2PT'} ✗",
        "turnover": f"turnover ({pos.finisher})",
        "free throws": f"fouled, {pos.finisher} {pos.points} FT",
        "fouled": "fouled (no free throws)",
    }.get(pos.end_type, "")
    style = shot_style(pos, holder)
    key = [a for a in acts if a.kind not in ("pass", "inbound pass")]
    parts = [inbound_type(pos)]
    form = formation(pos, holder)
    if form:
        parts.append(form)
    parts += [a.text(short) for a in key[:4]]
    return dict(
        inbound=inbound_type(pos), formation=form, actions=acts, holder=holder,
        family=play_family(inbound_type(pos), form, acts),
        names=names, finish=finish, style=style,
        summary=" → ".join(parts + ([finish + (f" ({style})" if style else "")] if finish else [])),
    )
