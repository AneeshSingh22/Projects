"""Calibrate a frame with no clicks: a court-keypoint model finds the landmarks.

    model = load_court_model("models/court_kpts.pt")   # our own model (cv/autolabel.py + notebook)
    model = load_court_model("roboflow")               # Roboflow's ready-made NBA court model
    H = model.calibrate(frame)          # pixels -> court feet, or None if not confident

From the model's confident keypoints we fit a homography with RANSAC, then snap it onto
the painted lines, and only accept it if the court lines really fit.

Roboflow's model ("basketball-court-detection-2", 33 NBA landmarks, used in their
basketball AI notebooks) needs a free Roboflow account: put your API key in the
ROBOFLOW_API_KEY environment variable and `pip install inference supervision`.
The weights download once and then run on your machine.
"""
from __future__ import annotations

import os

import cv2
import numpy as np

from court import KEYPOINT_XY


class _Base:
    def candidates(self, frame):
        """List of (court_xy, pixel_xy) keypoint sets to try."""
        raise NotImplementedError

    def calibrate(self, frame, ignore_rects=(), min_points: int = 5):
        best, best_score = None, 0.0
        for court, px in self.candidates(frame):
            H = _fit(frame, court, px, ignore_rects, min_points)
            if H is not None and H[1] > best_score:
                best, best_score = H[0], H[1]
        return best


def _fit(frame, court, px, ignore_rects, min_points):
    """Homography from keypoints, snapped onto the painted lines. (H_img_to_court, score) or None.

    Accepted only if (1) most visible court-line points land on painted lines and
    (2) the snapped calibration still agrees with the model's keypoints. Both must hold:
    lines alone can be fooled by logos, keypoints alone are a few feet off."""
    if len(court) < min_points:
        return None
    w = frame.shape[1]
    court, px = np.float64(court), np.float64(px)
    Hc, inl = cv2.findHomography(court, px, cv2.RANSAC, max(8.0, w / 150))
    if Hc is None or inl.sum() < min_points:
        return None
    inl = inl.ravel().astype(bool)
    from camera import RELOCK_FIT, CourtTracker

    tr = CourtTracker(np.linalg.inv(Hc), search_px=max(14, int(w / 50)))   # coarse first
    tr.ignore_rects = tuple(ignore_rects)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    mask = tr._floor_mask(gray.shape, tr.Hc, (), ignore_rects)
    Hs, n = tr._snap(gray, tr.Hc, mask, iters=2)
    tr.search = max(6, int(14 * w / 1920))                                   # then fine
    Hs, n = tr._snap(gray, Hs, mask, iters=3)
    if not (n >= int(1.5 * tr.min_matches) and tr.last_ratio >= RELOCK_FIT and tr._sane(Hs, ref=Hc)):
        return None
    if not _left_end_on_left(Hs, frame.shape[1], frame.shape[0]):
        return None   # mirror image of the court: same lines, wrong end (see below)
    back = cv2.perspectiveTransform(court[inl].reshape(-1, 1, 2), Hs).reshape(-1, 2)
    if np.median(np.linalg.norm(back - px[inl], axis=1)) > max(15.0, w / 80):
        return None
    return np.linalg.inv(Hs), tr.last_ratio * n


def _left_end_on_left(Hc, w, h) -> bool:
    """A court is symmetric end to end, so a calibration and its mirror image fit the
    same painted lines. The broadcast camera sits at half court on the near sideline,
    so the left basket always appears to the left of the right basket in the picture."""
    from court import project_visible

    pts = np.array([[12.0, 25.0], [47.0, 25.0], [82.0, 25.0]])
    hom = np.c_[pts, np.ones(3)] @ Hc.T
    centre = np.linalg.inv(Hc) @ np.array([w / 2, h / 2, 1.0])
    front = np.sign((Hc @ centre)[2])
    x = np.where(np.sign(hom[:, 2]) == front, hom[:, 0] / hom[:, 2], np.nan)
    if np.isfinite(x[0]) and np.isfinite(x[2]):
        return x[0] < x[2]
    if np.isfinite(x[0]) and np.isfinite(x[1]):
        return x[0] < x[1]
    if np.isfinite(x[1]) and np.isfinite(x[2]):
        return x[1] < x[2]
    return True


class CourtKeypointModel(_Base):
    def __init__(self, path: str, conf: float = 0.5, imgsz: int = 640):
        from ultralytics import YOLO

        self.model = YOLO(path)
        self.conf = conf
        self.imgsz = imgsz

    def _raw(self, frame):
        r = self.model.predict(frame, imgsz=self.imgsz, conf=0.25, verbose=False)[0]
        if r.keypoints is None or len(r.keypoints) == 0:
            return None, None
        k = int(np.argmax(r.boxes.conf.cpu().numpy()))
        xy = r.keypoints.xy[k].cpu().numpy()
        cf = r.keypoints.conf[k].cpu().numpy() if r.keypoints.conf is not None else np.ones(len(xy))
        h, w = frame.shape[:2]
        cf = np.where((xy[:, 0] > 1) & (xy[:, 1] > 1) & (xy[:, 0] < w - 1) & (xy[:, 1] < h - 1), cf, 0)
        return xy, cf

    def keypoints(self, frame):
        """(court_xy, pixel_xy) of the confident keypoints, as the model labelled them."""
        xy, cf = self._raw(frame)
        if xy is None:
            return np.zeros((0, 2)), np.zeros((0, 2))
        ok = cf >= self.conf
        return KEYPOINT_XY[ok], xy[ok]

    def candidates(self, frame):
        """The model can mix up which end of the court it's looking at (a mirrored left
        end looks like the right end). So we also fold its points onto one end: landmark
        j of either end -> 'landmark j', placed at the left end and at the right end.
        The line-fit check then keeps the hypothesis that matches the painted lines."""
        xy, cf = self._raw(frame)
        if xy is None:
            return []
        ok = cf >= self.conf
        cands = [(KEYPOINT_XY[ok], xy[ok])]
        fold_px, fold_j = [], []
        for j in range(12):
            a, b = j, j + 12
            best = a if cf[a] >= cf[b] else b
            if cf[best] >= self.conf:
                fold_px.append(xy[best])
                fold_j.append(j)
        mid = [i for i in range(24, len(KEYPOINT_XY)) if cf[i] >= self.conf]
        if fold_j:
            px = np.array(fold_px + [xy[i] for i in mid])
            for end in (0, 12):
                court = np.array([KEYPOINT_XY[j + end] for j in fold_j] + [KEYPOINT_XY[i] for i in mid])
                cands.append((court, px))
        return cands


# Roboflow's 33 NBA landmarks (sports repo, feat/basketball, CourtConfiguration NBA), in feet.
# x along the court from one baseline, y across from one sideline. Indices 6 and 26 are the
# rims (in the air, not on the floor), so they're left out of the fit.
_CM = 30.48
_RF_CM = [(0, 0), (0, 91), (0, 518), (0, 1006), (0, 1433), (0, 1524), None, (424, 91), (424, 1433),
          (579, 518), (579, 762), (579, 1006), (835, 0), (884, 762), (835, 1524), (1432, 0), (1432, 762),
          (1432, 1524), (2030, 0), (1981, 762), (2030, 1524), (2286, 518), (2286, 762), (2286, 1006),
          (2441, 91), (2441, 1433), None, (2865, 0), (2865, 91), (2865, 518), (2865, 1006), (2865, 1433),
          (2865, 1524)]
RF_XY = np.array([(np.nan, np.nan) if v is None else (v[0] / _CM, v[1] / _CM) for v in _RF_CM])


class RoboflowCourtModel(_Base):
    def __init__(self, model_id: str = "basketball-court-detection-2/14", conf: float = 0.5):
        from inference import get_model  # pip install inference supervision

        key = os.environ.get("ROBOFLOW_API_KEY")
        if not key:
            raise SystemExit("set ROBOFLOW_API_KEY (free account at roboflow.com) to use --court-model roboflow")
        self.model = get_model(model_id=model_id, api_key=key)
        self.conf = conf

    def candidates(self, frame):
        import supervision as sv

        res = self.model.infer(frame, confidence=0.3)[0]
        kp = sv.KeyPoints.from_inference(res)
        if len(kp.xy) == 0:
            return []
        xy, cf = kp.xy[0], kp.confidence[0]
        ok = (cf >= self.conf) & np.all(np.isfinite(RF_XY), axis=1)
        court, px = RF_XY[ok], xy[ok]
        # Their y may run from the far or the near sideline: try both, keep the better fit.
        flipped = np.stack([court[:, 0], 50.0 - court[:, 1]], axis=1)
        return [(court, px), (flipped, px)]


def load_court_model(spec: str):
    return RoboflowCourtModel() if spec == "roboflow" else CourtKeypointModel(spec)
