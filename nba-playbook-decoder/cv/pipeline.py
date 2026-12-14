"""One broadcast frame in -> players and ball on the court out.

    pipe = Pipeline(H_img_to_court)           # from a calibration (calibrate.py)
    for frame in frames:
        res = pipe.process(frame)              # FrameResult
        out = render(frame, res, ...)          # see render.py

Steps per frame:
  1. YOLO detects people (and the ball, COCO class 'sports ball'); ByteTrack keeps IDs.
  2. CourtTracker keeps the pixel -> court homography locked as the camera moves.
  3. Each person's feet (bottom-middle of the box) are mapped to court feet; people
     off the court (bench, crowd, photographers) are dropped.
  4. Jersey colour decides the team (or referee); each track keeps a running vote.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

import cv2
import numpy as np

from camera import CourtTracker
from court import to_court


@dataclass
class TeamColors:
    """How to tell the teams apart. Defaults fit Pelicans (red) at Nets (black)."""
    names: tuple[str, str] = ("NO", "BKN")
    draw_bgr: tuple = ((60, 60, 225), (40, 40, 40))  # colours used in the overlay
    # Each team: a function of HSV torso pixels -> score (higher = more like this team)
    kinds: tuple[str, str] = ("red", "black")


def _color_scores(hsv: np.ndarray) -> dict[str, float]:
    h, s, v = hsv[..., 0].astype(int), hsv[..., 1].astype(int), hsv[..., 2].astype(int)
    n = max(h.size, 1)
    red = (((h < 10) | (h > 168)) & (s > 90) & (v > 60)).sum() / n
    blue = ((h > 95) & (h < 130) & (s > 80) & (v > 50)).sum() / n
    green = ((h > 40) & (h < 85) & (s > 70) & (v > 50)).sum() / n
    yellow = ((h > 18) & (h < 35) & (s > 90) & (v > 90)).sum() / n
    black = (v < 60).sum() / n
    white = ((s < 40) & (v > 185)).sum() / n
    grey = ((s < 45) & (v >= 80) & (v <= 185)).sum() / n
    return dict(red=red, blue=blue, green=green, yellow=yellow, black=black, white=white, grey=grey)


def classify_torso(frame, box, colors: TeamColors) -> str:
    x1, y1, x2, y2 = map(int, box)
    w, h = x2 - x1, y2 - y1
    if w < 8 or h < 20:
        return "?"
    crop = frame[y1 + int(0.18 * h): y1 + int(0.5 * h), x1 + int(0.25 * w): x2 - int(0.25 * w)]
    if crop.size == 0:
        return "?"
    sc = _color_scores(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV))
    a, b = (sc[k] for k in colors.kinds)
    # Referees wear long dark trousers; players wear shorts, so their knees/shins
    # (skin, socks, sleeves) show up in the lower part of the box.
    legs = frame[y1 + int(0.62 * h): y1 + int(0.85 * h), x1 + int(0.25 * w): x2 - int(0.25 * w)]
    if legs.size:
        lv = cv2.cvtColor(legs, cv2.COLOR_BGR2HSV)[..., 2]
        if (lv < 60).mean() > 0.72 and sc["red"] < 0.15:
            return "REF"
    if max(a, b) < 0.12:
        return "?"
    return colors.names[0] if a >= b else colors.names[1]


@dataclass
class Player:
    track_id: int
    team: str
    box: tuple
    court: tuple          # (x, y) feet, NaN if no calibration


def drop_partial_people(players: list) -> list:
    """Fans' heads and half-hidden people near the camera end up as small boxes.
    Real players are full-body: keep boxes at least ~55% as tall as the typical player."""
    full = [p.box[3] - p.box[1] for p in players if (p.box[3] - p.box[1]) > 1.9 * (p.box[2] - p.box[0])]
    if len(full) < 3:
        return players
    ref = float(np.median(full))
    return [p for p in players if (p.box[3] - p.box[1]) >= 0.55 * ref]


@dataclass
class FrameResult:
    index: int
    players: list[Player]
    ball_px: tuple | None
    ball_court: tuple | None
    H_img_to_court: np.ndarray
    calibrated: bool
    camera_cut: bool
    n_line_matches: int


@dataclass
class Pipeline:
    H_img_to_court: np.ndarray
    model_path: str = "yolo11m.pt"
    imgsz: int = 1280
    conf: float = 0.15
    colors: TeamColors = field(default_factory=TeamColors)
    ignore_rects: tuple = ()          # screen areas to ignore (scoreboard, video player controls)
    court_margin_ft: float = 1.5
    calib_frame: object = None        # the frame H_img_to_court was made on (if known)
    court_model: str | None = None    # court-keypoint model (.pt or "roboflow"): calibrates itself
    extra_views: tuple = ()           # more (H_img_to_court, frame) calibrations, e.g. the other basket

    def __post_init__(self):
        from ultralytics import YOLO

        self.model = YOLO(self.model_path)
        self.camera = None  # created on the first frame (search window scales with frame size)
        self.votes: dict[int, Counter] = defaultdict(Counter)
        self.i = 0
        self.prev_boxes: list = []
        self._auto = None
        if self.court_model:
            from auto_calib import load_court_model

            self._auto = load_court_model(self.court_model)
        try:
            import torch
            self.device = "GPU (" + torch.cuda.get_device_name(0) + ")" if torch.cuda.is_available() else "CPU"
        except Exception:
            self.device = "CPU"
        print("detector running on", self.device)

    def team_of(self, tid: int) -> str:
        c = self.votes[tid]
        if not c:
            return "?"
        team, n = c.most_common(1)[0]
        return team if team != "?" else (c.most_common(2)[1][0] if len(c) > 1 else "?")

    def process(self, frame) -> FrameResult:
        # Court lock first (masking last frame's players): when the camera is on a
        # replay / close-up there's nothing to track, so we skip the expensive detector.
        if self.camera is None:
            H0 = self.H_img_to_court
            if H0 is None:
                H0 = self._auto.calibrate(frame, self.ignore_rects) if self._auto else None
                if H0 is None:      # no court found yet (close-up, replay...): try again next frame
                    res = FrameResult(self.i, [], None, None, np.eye(3), False, False, 0)
                    self.i += 1
                    return res
                self.calib_frame = frame
            self.camera = CourtTracker(H0, search_px=max(6, int(14 * frame.shape[1] / 1920)))
            self.camera.ignore_rects = self.ignore_rects
            self.camera.court_model = self._auto
            if self.calib_frame is not None:
                g = cv2.cvtColor(self.calib_frame, cv2.COLOR_BGR2GRAY)
                self.camera.keyframes[0] = self.camera._make_keyframe(g, self.camera.Hc)
            for Hx, fx in self.extra_views:
                self.camera.add_keyframe(Hx, fx, make_current=False)
        st = self.camera.update(frame, player_boxes=self.prev_boxes, ignore_rects=self.ignore_rects)
        if not st.ok:
            self.prev_boxes = []
            res = FrameResult(self.i, [], None, None, self.camera.H_img_to_court, False, st.cut, st.n_matches)
            self.i += 1
            return res

        r = self.model.track(frame, persist=True, tracker="bytetrack.yaml", classes=[0, 32],
                             imgsz=self.imgsz, conf=self.conf, verbose=False)[0]
        boxes = r.boxes
        people, ball_px, best_ball = [], None, 0.0
        for k in range(len(boxes)):
            cls = int(boxes.cls[k])
            xyxy = tuple(float(v) for v in boxes.xyxy[k])
            if any(rx1 <= (xyxy[0] + xyxy[2]) / 2 <= rx2 and ry1 <= xyxy[3] <= ry2
                   for rx1, ry1, rx2, ry2 in self.ignore_rects):
                continue
            if cls == 32:
                c = float(boxes.conf[k])
                if c > best_ball:
                    best_ball, ball_px = c, ((xyxy[0] + xyxy[2]) / 2, (xyxy[1] + xyxy[3]) / 2)
                continue
            tid = int(boxes.id[k]) if boxes.id is not None else -1
            people.append((tid, xyxy))
        self.prev_boxes = [b for _, b in people]

        H = self.camera.H_img_to_court
        players = []
        if st.ok:
            feet = np.array([[(b[0] + b[2]) / 2, b[3] - 0.02 * (b[3] - b[1])] for _, b in people]) if people else np.zeros((0, 2))
            court = to_court(H, feet)
            m = self.court_margin_ft
            for (tid, b), xy in zip(people, court):
                if not (-m <= xy[0] <= 94 + m and -m <= xy[1] <= 50 + m):
                    continue  # bench, crowd, photographers
                bw, bh = b[2] - b[0], b[3] - b[1]
                if xy[1] < 1.5 and bh < 1.8 * bw:
                    continue  # heads of fans in the front row poking into the near sideline
                self.votes[tid][classify_torso(frame, b, self.colors)] += 1
                players.append(Player(tid, self.team_of(tid), b, (float(xy[0]), float(xy[1]))))
        players = drop_partial_people(players)
        ball_court = None
        if st.ok and ball_px is not None:
            # The ball is usually in the air or in a hand, so its "court spot" is only a
            # rough guide: we use the nearest player's feet when it's close to someone.
            near = [p for p in players if p.box[0] - 10 <= ball_px[0] <= p.box[2] + 10 and p.box[1] <= ball_px[1] <= p.box[3]]
            ball_court = near[0].court if near else tuple(to_court(H, np.array([ball_px]))[0])
        res = FrameResult(self.i, players, ball_px, ball_court, H, st.ok, st.cut, st.n_matches)
        self.i += 1
        return res
