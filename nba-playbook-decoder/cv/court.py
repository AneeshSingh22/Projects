"""NBA court geometry in feet and helpers to map it to/from broadcast pixels.

Court coordinates: x along the length (0..94), y across (0..50), origin at a corner.
The left basket is at (5.25, 25), the right one at (88.75, 25).
"""
from __future__ import annotations

import cv2
import numpy as np

L, W = 94.0, 50.0
BASKETS = [(5.25, 25.0), (88.75, 25.0)]

# Named landmarks you can click on to calibrate a frame (left half; mirror for the right).
LANDMARKS = {
    "baseline / far sideline corner": (0.0, 50.0),
    "baseline / near sideline corner": (0.0, 0.0),
    "baseline / far lane line": (0.0, 33.0),
    "baseline / near lane line": (0.0, 17.0),
    "free-throw line / far lane line": (19.0, 33.0),
    "free-throw line / near lane line": (19.0, 17.0),
    "half court / far sideline": (47.0, 50.0),
    "half court / near sideline": (47.0, 0.0),
    "top of the 3-point arc": (29.0, 25.0),
    "top of the free-throw circle": (25.0, 25.0),
}


def _arc(cx, cy, r, a0, a1, n=60):
    a = np.linspace(np.radians(a0), np.radians(a1), n)
    return np.stack([cx + r * np.cos(a), cy + r * np.sin(a)], axis=1)


def court_polylines() -> list[np.ndarray]:
    """Every painted line as a polyline in feet."""
    lines = [np.array([[0, 0], [L, 0], [L, W], [0, W], [0, 0]], float),
             np.array([[47, 0], [47, W]], float), _arc(47, 25, 6, 0, 360)]
    for side in (0, 1):
        f = (lambda p: p) if side == 0 else (lambda p: np.stack([L - p[:, 0], p[:, 1]], axis=1))
        bx = 5.25
        lane = np.array([[0, 17], [19, 17], [19, 33], [0, 33]], float)
        ft_circle = _arc(19, 25, 6, -90, 90)
        a = np.degrees(np.arccos(22.0 / 23.75))           # where the arc meets the corner lines
        three = np.concatenate([[[0, 3], [14, 3]], _arc(bx, 25, 23.75, -90 + a, 90 - a), [[14, 47], [0, 47]]])
        ra = _arc(bx, 25, 4, -90, 90, 30)
        for pl in (lane, ft_circle, three, ra):
            lines.append(f(np.asarray(pl, float)))
    return lines


def to_pixels(H_court_to_img: np.ndarray, pts: np.ndarray) -> np.ndarray:
    p = cv2.perspectiveTransform(pts.reshape(-1, 1, 2).astype(np.float64), H_court_to_img)
    return p.reshape(-1, 2)


def to_court(H_img_to_court: np.ndarray, pts: np.ndarray) -> np.ndarray:
    if len(pts) == 0:
        return np.zeros((0, 2))
    p = cv2.perspectiveTransform(np.asarray(pts, np.float64).reshape(-1, 1, 2), H_img_to_court)
    return p.reshape(-1, 2)


def draw_court_overlay(img, H_img_to_court, color=(255, 0, 255), thickness=2, alpha=0.55):
    """Project the court lines onto the broadcast frame (shows how good the calibration is)."""
    Hc = np.linalg.inv(H_img_to_court)
    over = img.copy()
    h, w = img.shape[:2]
    for pl in court_polylines():
        # densify so straight lines bend correctly near the edges of the frame
        dense = np.concatenate([np.linspace(pl[i], pl[i + 1], 20) for i in range(len(pl) - 1)])
        px = to_pixels(Hc, dense)
        ok = np.all(np.isfinite(px), axis=1) & (np.abs(px[:, 0]) < 4 * w) & (np.abs(px[:, 1]) < 4 * h)
        if ok.sum() >= 2:
            cv2.polylines(over, [px[ok].astype(np.int32)], False, color, thickness, cv2.LINE_AA)
    return cv2.addWeighted(over, alpha, img, 1 - alpha, 0)


def minimap(points_by_team: dict, size=(470, 250), trails: dict | None = None, ball=None, labels=None,
            colors=None, half: str | None = None) -> np.ndarray:
    """Top-down court image (BGR). points_by_team: name -> (N, 2) feet.
    half='left' shows only the left half (bigger players)."""
    x0, x1 = (0, 47 + 2) if half == "left" else ((47 - 2, L) if half == "right" else (0, L))
    Wpx, Hpx = size
    pad = 12
    sx = lambda x: pad + (x - x0) / (x1 - x0) * (Wpx - 2 * pad)
    sy = lambda y: pad + (W - y) / W * (Hpx - 2 * pad)   # far sideline at the top, like the broadcast
    img = np.full((Hpx, Wpx, 3), (200, 222, 238), np.uint8)  # light wood
    for pl in court_polylines():
        pts = np.stack([sx(pl[:, 0]), sy(pl[:, 1])], axis=1)
        cv2.polylines(img, [pts.astype(np.int32)], False, (70, 90, 120), 1, cv2.LINE_AA)
    for b in BASKETS:
        cv2.circle(img, (int(sx(b[0])), int(sy(b[1]))), 4, (40, 90, 220), 1, cv2.LINE_AA)
    colors = colors or {}
    if trails:
        for team, tr in trails.items():
            for path in tr:
                path = np.asarray(path)
                if len(path) > 1:
                    pts = np.stack([sx(path[:, 0]), sy(path[:, 1])], axis=1).astype(np.int32)
                    cv2.polylines(img, [pts], False, colors.get(team, (0, 0, 0)), 1, cv2.LINE_AA)
    for team, pts in points_by_team.items():
        for k, p in enumerate(np.asarray(pts)):
            if not np.all(np.isfinite(p)):
                continue
            c = (int(sx(p[0])), int(sy(p[1])))
            cv2.circle(img, c, 8, colors.get(team, (0, 0, 0)), -1, cv2.LINE_AA)
            cv2.circle(img, c, 8, (255, 255, 255), 1, cv2.LINE_AA)
            if labels and team in labels and k < len(labels[team]):
                t = str(labels[team][k])
                cv2.putText(img, t, (c[0] - 4 * len(t), c[1] + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.35,
                            (255, 255, 255), 1, cv2.LINE_AA)
    if ball is not None and np.all(np.isfinite(ball)):
        cv2.circle(img, (int(sx(ball[0])), int(sy(ball[1]))), 5, (0, 110, 230), -1, cv2.LINE_AA)
    return img


# ---- keypoints for the court-keypoint model -------------------------------------------
# 12 per end (left end listed, right end mirrored) + 4 on the half-court line.
_END = [
    ("baseline near corner", 0.0, 0.0), ("baseline far corner", 0.0, 50.0),
    ("baseline near lane", 0.0, 17.0), ("baseline far lane", 0.0, 33.0),
    ("free-throw near lane", 19.0, 17.0), ("free-throw far lane", 19.0, 33.0),
    ("baseline near corner-3", 0.0, 3.0), ("baseline far corner-3", 0.0, 47.0),
    ("near corner-3 bend", 14.0, 3.0), ("far corner-3 bend", 14.0, 47.0),
    ("top of 3-point arc", 29.0, 25.0), ("top of free-throw circle", 25.0, 25.0),
]
COURT_KEYPOINTS = (
    [(f"L {n}", x, y) for n, x, y in _END]
    + [(f"R {n}", L - x, y) for n, x, y in _END]
    + [("half near sideline", 47.0, 0.0), ("half far sideline", 47.0, 50.0),
       ("center circle near", 47.0, 19.0), ("center circle far", 47.0, 31.0)]
)
KEYPOINT_XY = np.array([(x, y) for _, x, y in COURT_KEYPOINTS], float)
# A left-right flipped frame shows the court mirrored end to end: left points <-> right points.
FLIP_IDX = list(range(12, 24)) + list(range(0, 12)) + [24, 25, 26, 27]


def project_visible(H_court_to_img: np.ndarray, pts: np.ndarray, w: int, h: int):
    """Project court points into the frame. Returns (pixels, visible mask).

    A homography also maps points *behind* the camera (past the horizon) to finite
    pixels, sometimes inside the frame. Those are rejected by checking that the point
    is on the same side of the camera as the middle of the picture."""
    pts = np.asarray(pts, float).reshape(-1, 2)
    hom = np.c_[pts, np.ones(len(pts))] @ H_court_to_img.T
    centre_court = np.linalg.inv(H_court_to_img) @ np.array([w / 2, h / 2, 1.0])
    front = np.sign((H_court_to_img @ centre_court)[2])
    with np.errstate(divide="ignore", invalid="ignore"):
        px = hom[:, :2] / hom[:, 2:3]
    vis = (np.sign(hom[:, 2]) == front) & np.all(np.isfinite(px), axis=1) \
        & (px[:, 0] >= 0) & (px[:, 0] < w) & (px[:, 1] >= 0) & (px[:, 1] < h)
    return px, vis
