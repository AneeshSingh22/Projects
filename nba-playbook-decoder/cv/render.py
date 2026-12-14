"""Draw the tracking on top of the broadcast: player tags, court lines, live 2D court."""
from __future__ import annotations

from collections import defaultdict, deque

import cv2
import numpy as np

from court import draw_court_overlay, minimap

FONT = cv2.FONT_HERSHEY_SIMPLEX
REF_BGR = (150, 150, 150)
UNKNOWN_BGR = (200, 0, 200)


def _text_box(img, text, org, fg=(255, 255, 255), bg=(20, 20, 20), scale=0.5, th=1, stripe=None, alpha=0.75):
    (w, h), base = cv2.getTextSize(text, FONT, scale, th)
    x, y = int(org[0]), int(org[1])
    x1, y1, x2, y2 = x, y - h - 6, x + w + 10 + (4 if stripe else 0), y + base
    x1, x2 = max(x1, 0), min(x2, img.shape[1] - 1)
    y1, y2 = max(y1, 0), min(y2, img.shape[0] - 1)
    roi = img[y1:y2, x1:x2]
    if roi.size:
        roi[:] = cv2.addWeighted(roi, 1 - alpha, np.full_like(roi, bg), alpha, 0)
        if stripe:
            img[y1:y2, x1:x1 + 4] = stripe
        cv2.putText(img, text, (x1 + 5 + (4 if stripe else 0), y - 2), FONT, scale, fg, th, cv2.LINE_AA)
    return x2


def _panel(img, x1, y1, x2, y2, alpha=0.72):
    roi = img[y1:y2, x1:x2]
    roi[:] = cv2.addWeighted(roi, 1 - alpha, np.full_like(roi, (18, 18, 22)), alpha, 0)
    cv2.rectangle(img, (x1, y1), (x2, y2), (90, 90, 100), 1)


class SlotLabels:
    """Stable 1-5 numbers per team even though tracker IDs change when players overlap.
    A new track takes over the free number whose last position is closest."""

    def __init__(self, n: int = 5):
        self.n = n
        self.of_track: dict[int, int] = {}
        self.last: dict[int, tuple[float, tuple]] = {}   # slot -> (time, court xy)

    def assign(self, tracks: list[tuple[int, tuple]], t: float) -> dict[int, int]:
        out, taken = {}, set()
        for tid, xy in tracks:                      # tracks that already have a number
            s = self.of_track.get(tid)
            if s is not None and s not in taken:
                out[tid] = s
                taken.add(s)
        for tid, xy in tracks:                      # new tracks take the nearest free number
            if tid in out:
                continue
            free = [s for s in range(1, self.n + 1) if s not in taken]
            if not free:
                out[tid] = 0
                continue
            def score(s):
                if s not in self.last:
                    return 1e6
                tt, p = self.last[s]
                return np.hypot(xy[0] - p[0], xy[1] - p[1]) + 2.0 * max(0.0, 1.0 - (t - tt))
            s = min(free, key=score)
            out[tid] = s
            taken.add(s)
            self.of_track[tid] = s
        for tid, xy in tracks:
            if out.get(tid):
                self.last[out[tid]] = (t, xy)
        return out


class Renderer:
    def __init__(self, colors, title: str = "", trail_s: float = 2.5, half: str | None = "auto"):
        self.colors = colors
        self.team_bgr = {colors.names[0]: colors.draw_bgr[0], colors.names[1]: colors.draw_bgr[1], "REF": REF_BGR}
        self.hist: dict[int, deque] = defaultdict(lambda: deque(maxlen=120))
        self.slots = {name: SlotLabels() for name in colors.names}
        self.smooth: dict[int, np.ndarray] = {}
        self.ball_hist: deque = deque(maxlen=40)
        self.title = title
        self.trail_s = trail_s
        self.half = half

    def speed_mph(self, tid: int, t: float) -> float | None:
        h = [p for p in self.hist[tid] if t - p[0] <= 0.6]
        if len(h) < 4 or h[-1][0] - h[0][0] < 0.3:
            return None
        d = np.linalg.norm(np.array(h[-1][1]) - np.array(h[0][1]))
        return d / (h[-1][0] - h[0][0]) * 0.6818

    def draw(self, frame, res, t: float, fps: float | None = None):
        img = frame.copy()
        tc = self.team_bgr
        if res.calibrated:
            img = draw_court_overlay(img, res.H_img_to_court, (255, 80, 255), 2, 0.35)
        # --- stable numbers + smoothed court spots ---------------------------
        num = {}
        for team in self.colors.names:
            num.update(self.slots[team].assign([(p.track_id, p.court) for p in res.players if p.team == team], t))
        court = {}
        for p in res.players:
            xy = np.array(p.court, float)
            prev = self.smooth.get(p.track_id)
            court[p.track_id] = xy if prev is None or np.linalg.norm(xy - prev) > 6 else 0.6 * prev + 0.4 * xy
            self.smooth[p.track_id] = court[p.track_id]
        # --- players on the broadcast ---------------------------------------
        for p in res.players:
            col = tc.get(p.team, UNKNOWN_BGR)
            ring = (255, 255, 255) if p.team == self.colors.names[1] else col  # black team: white ring reads better
            x1, y1, x2, y2 = map(int, p.box)
            cx, fy = (x1 + x2) // 2, y2
            w = x2 - x1
            cv2.ellipse(img, (cx, fy), (max(w // 2, 14), max(w // 6, 6)), 0, 0, 360, ring, 2, cv2.LINE_AA)
            # corner brackets
            L = max(8, w // 5)
            for (ax, ay, dx, dy) in ((x1, y1, 1, 1), (x2, y1, -1, 1), (x1, y2, 1, -1), (x2, y2, -1, -1)):
                cv2.line(img, (ax, ay), (ax + dx * L, ay), ring, 1, cv2.LINE_AA)
                cv2.line(img, (ax, ay), (ax, ay + dy * L), ring, 1, cv2.LINE_AA)
            self.hist[p.track_id].append((t, tuple(court[p.track_id])))
            sp = self.speed_mph(p.track_id, t)
            tag = f"{p.team} {num[p.track_id]}" if num.get(p.track_id) else ("REF" if p.team == "REF" else p.team)
            xy = court[p.track_id]
            label = tag + (f" | {sp:4.1f} mph" if sp is not None and p.team != "REF" else "") + \
                (f" | ({xy[0]:.0f},{xy[1]:.0f}) ft" if p.team != "REF" else "")
            _text_box(img, label, (x1, y1 - 6), stripe=ring if p.team != "REF" else (150, 150, 150), scale=0.45)
        if res.ball_px is not None:
            bx, by = map(int, res.ball_px)
            cv2.circle(img, (bx, by), 14, (0, 140, 255), 2, cv2.LINE_AA)
            _text_box(img, "BALL", (bx + 16, by - 8), bg=(0, 90, 200), scale=0.4)
            if res.ball_court is not None:
                self.ball_hist.append((t, res.ball_court))

        # --- side column: live 2D court + status + player list -----------------
        # Drawn next to the video (not on top of it) so nothing covers the game.
        H, W = img.shape[:2]
        col_w = max(int(W * 0.4), 380)
        sc = col_w / 560.0                      # text scale relative to a 560 px column
        col = np.full((H, col_w, 3), (24, 22, 20), np.uint8)
        pad = int(14 * sc)
        mm_w = col_w - 2 * pad
        mm_h = int(mm_w * 0.56)
        pts, labels, trails = defaultdict(list), defaultdict(list), defaultdict(list)
        for p in res.players:
            if p.team in ("?",):
                continue
            pts[p.team].append(court[p.track_id])
            labels[p.team].append(str(num.get(p.track_id) or ""))
            tr = [xy for (tt, xy) in self.hist[p.track_id] if t - tt <= self.trail_s]
            if len(tr) > 1:
                trails[p.team].append(tr)
        mcol = dict(tc)
        mcol[self.colors.names[1]] = (30, 30, 30)
        a, b = self.colors.names
        y = pad + int(22 * sc)
        cv2.putText(col, self.title or "Broadcast tracking", (pad, y), FONT, 0.62 * sc, (120, 220, 255), 1, cv2.LINE_AA)
        y += int(10 * sc)
        half = self.half
        if half == "auto":   # zoom the map on the end where the players are
            xs = [xy[0] for v in pts.values() for xy in v]
            if xs:
                self._half_x = 0.9 * getattr(self, "_half_x", float(np.mean(xs))) + 0.1 * float(np.mean(xs))
            half = None if not hasattr(self, "_half_x") else ("left" if self._half_x < 47 else "right")
        mm = minimap({k: np.array(v) for k, v in pts.items()}, size=(mm_w, mm_h), trails=trails,
                     ball=res.ball_court, labels=labels, colors=mcol, half=half)
        if y + mm_h < H:
            col[y:y + mm_h, pad:pad + mm_w] = mm
        y += mm_h + int(26 * sc)
        lock = "ON" if res.calibrated else "LOST - press C on this view"
        status = [
            (f"{a} ({self.colors.kinds[0]})  vs  {b} ({self.colors.kinds[1]})", (230, 230, 230)),
            (f"court lock: {lock}", (120, 230, 120) if res.calibrated else (80, 80, 255)),
            (f"{fps:4.1f} fps   t = {t:6.1f} s" if fps else f"t = {t:6.1f} s", (200, 200, 200)),
            ("ball: " + ("seen" if res.ball_px is not None else "not detected"), (200, 200, 200)),
        ]
        for text, c in status:
            if y < H - 4:
                cv2.putText(col, text, (pad, y), FONT, 0.52 * sc, c, 1, cv2.LINE_AA)
            y += int(24 * sc)
        y += int(6 * sc)
        for team in self.colors.names:            # player list with speed and position
            rows = sorted(((num.get(p.track_id) or 9, p) for p in res.players if p.team == team), key=lambda r: r[0])
            if y < H - 4:
                cv2.putText(col, f"{team}: {len(rows)} on screen", (pad, y), FONT, 0.5 * sc,
                            tc.get(team, (200, 200, 200)) if team != self.colors.names[1] else (235, 235, 235),
                            1, cv2.LINE_AA)
            y += int(22 * sc)
            for k, p in rows:
                sp = self.speed_mph(p.track_id, t)
                xy = court[p.track_id]
                line = f"  {team} {k if k != 9 else '?'}   ({xy[0]:4.0f},{xy[1]:4.0f}) ft" + (f"   {sp:4.1f} mph" if sp is not None else "")
                if y < H - 4:
                    cv2.putText(col, line, (pad, y), FONT, 0.45 * sc, (210, 210, 210), 1, cv2.LINE_AA)
                y += int(19 * sc)
            y += int(6 * sc)
        if not res.calibrated:
            _text_box(img, "Court lock lost (replay / other camera). Waiting for the main camera,",
                      (int(W * 0.08), H // 2 - int(18 * sc)), bg=(40, 40, 160), scale=0.6 * sc, th=1)
            _text_box(img, "or press C to calibrate this view.",
                      (int(W * 0.08), H // 2 + int(14 * sc)), bg=(40, 40, 160), scale=0.6 * sc, th=1)
        return np.hstack([img, col])
