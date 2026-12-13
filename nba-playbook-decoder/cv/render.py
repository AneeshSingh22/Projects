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
    def __init__(self, colors, title: str = "", trail_s: float = 2.5, half: str | None = "left"):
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

        # --- live 2D court (top right) ----------------------------------------
        H, W = img.shape[:2]
        mm_w, mm_h = 520, 290
        x0, y0 = W - mm_w - 20, 20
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
        mm = minimap({k: np.array(v) for k, v in pts.items()}, size=(mm_w, mm_h), trails=trails,
                     ball=res.ball_court, labels=labels, colors=mcol, half=self.half)
        _panel(img, x0 - 8, y0 - 8, x0 + mm_w + 8, y0 + mm_h + 34)
        img[y0:y0 + mm_h, x0:x0 + mm_w] = mm
        n_team = {k: len(v) for k, v in pts.items()}
        cap = "  ".join(f"{k}: {n_team.get(k, 0)}" for k in (*self.colors.names, "REF"))
        cv2.putText(img, f"LIVE COURT   {cap}", (x0, y0 + mm_h + 22), FONT, 0.5, (235, 235, 235), 1, cv2.LINE_AA)

        # --- info panel (left of the court map) -------------------------------
        px1, py1 = x0 - 330, 20
        _panel(img, px1, py1, x0 - 18, py1 + 175)
        a, b = self.colors.names
        lines = [
            self.title or "Broadcast tracking",
            f"{a} ({self.colors.kinds[0]}) vs {b} ({self.colors.kinds[1]})",
            f"t = {t:5.2f} s" + (f"   {fps:4.1f} fps" if fps else ""),
            f"court lock: {'ON' if res.calibrated else 'LOST'}  ({res.n_line_matches} line pts)",
            f"players on court: {sum(1 for p in res.players if p.team in self.colors.names)}",
            "ball: " + ("seen" if res.ball_px is not None else "not detected"),
        ]
        if res.camera_cut:
            lines.append("CAMERA CUT - recalibrate")
        for k, s in enumerate(lines):
            col = (120, 220, 255) if k == 0 else ((80, 80, 255) if "LOST" in s or "CUT" in s else (230, 230, 230))
            cv2.putText(img, s, (px1 + 12, py1 + 26 + 24 * k), FONT, 0.55 if k == 0 else 0.5, col, 1, cv2.LINE_AA)
        if not res.calibrated:
            _text_box(img, "Court calibration lost (camera cut / replay). Press C to recalibrate.",
                      (W // 2 - 360, H // 2), bg=(40, 40, 160), scale=0.7, th=2)
        return img
