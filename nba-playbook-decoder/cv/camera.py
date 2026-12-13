"""Keep the court calibration locked on while the broadcast camera pans and zooms.

You calibrate one frame by hand (a few court landmarks -> homography). After that,
every frame:
  1. predict: estimate the camera motion since the last frame from floor features
     (ORB + RANSAC), ignoring players, the scoreboard and the crowd;
  2. refine: project the painted court lines with the predicted homography, look a
     few pixels to each side of every line point for the actual painted line, and
     re-fit the homography to those matches. This snaps back onto the real lines
     every frame, so errors don't pile up.
  3. watch for camera cuts (replays, close-ups): if the frame changes completely or
     too few lines are found, the tracker reports it's lost.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from court import court_polylines

H_COURT_SIZE = (94.0, 50.0)


def _sample_court_points(step_ft: float = 1.0) -> list[tuple[np.ndarray, np.ndarray]]:
    """Points along the painted lines + the line direction at each point (both in feet).
    Skips the half-court line and center circle (they run through big logos on most floors)."""
    out = []
    for pl in court_polylines():
        is_half_line = len(pl) == 2 and np.allclose(pl[:, 0], 47)
        is_center_circle = len(pl) > 2 and np.allclose(np.mean(pl, axis=0), (47, 25), atol=0.5)
        if is_half_line or is_center_circle:
            continue
        for a, b in zip(pl[:-1], pl[1:]):
            seg = b - a
            n = max(int(np.linalg.norm(seg) / step_ft), 1)
            for t in np.linspace(0, 1, n, endpoint=False):
                out.append((a + seg * t, seg / (np.linalg.norm(seg) + 1e-9)))
    return out


@dataclass
class TrackState:
    H_court_to_img: np.ndarray
    ok: bool
    n_matches: int
    cut: bool = False


class CourtTracker:
    def __init__(self, H_img_to_court: np.ndarray, search_px: int = 14, min_matches: int = 40):
        self.Hc = np.linalg.inv(H_img_to_court)   # court -> image
        self.search = search_px
        self.min_matches = min_matches
        self.samples = _sample_court_points(0.75)
        self.prev_gray = None
        self.prev_hist = None
        self.orb = cv2.ORB_create(1500)
        self.lost = False
        self.lost_frames = 0
        self.H_start = self.Hc.copy()

    def _sane(self, Hc) -> bool:
        """Reject homographies that would mean the camera teleported or flipped."""
        corners = np.array([[0, 0], [94, 0], [94, 50], [0, 50]], np.float64).reshape(-1, 1, 2)
        a = cv2.perspectiveTransform(corners, Hc).reshape(-1, 2)
        b = cv2.perspectiveTransform(corners, self.Hc).reshape(-1, 2)
        if not np.all(np.isfinite(a)):
            return False
        area = lambda q: 0.5 * abs(np.dot(q[:, 0], np.roll(q[:, 1], 1)) - np.dot(q[:, 1], np.roll(q[:, 0], 1)))
        r = area(a) / max(area(b), 1e-6)
        return 0.6 < r < 1.6

    def recalibrate(self, H_img_to_court: np.ndarray) -> None:
        self.Hc = np.linalg.inv(H_img_to_court)
        self.prev_gray = None
        self.lost = False

    # ---- helpers -------------------------------------------------------------
    @staticmethod
    def _hist(gray):
        h = cv2.calcHist([cv2.resize(gray, (160, 90))], [0], None, [32], [0, 256])
        return cv2.normalize(h, h).flatten()

    def _floor_mask(self, shape, Hc, ignore_boxes, ignore_rects):
        h, w = shape
        mask = np.zeros((h, w), np.uint8)
        corners = np.array([[0, 0], [94, 0], [94, 50], [0, 50]], np.float64).reshape(-1, 1, 2)
        poly = cv2.perspectiveTransform(corners, Hc).reshape(-1, 2)
        if np.all(np.isfinite(poly)):
            cv2.fillPoly(mask, [np.clip(poly, -5 * w, 5 * w).astype(np.int32)], 255)
        for x1, y1, x2, y2 in ignore_boxes:
            cv2.rectangle(mask, (int(x1) - 6, int(y1) - 6), (int(x2) + 6, int(y2) + 6), 0, -1)
        for x1, y1, x2, y2 in ignore_rects:
            cv2.rectangle(mask, (int(x1), int(y1)), (int(x2), int(y2)), 0, -1)
        return mask

    def _predict_motion(self, gray, mask):
        """Frame-to-frame homography from floor features (image -> image)."""
        if self.prev_gray is None:
            return np.eye(3)
        k1, d1 = self.orb.detectAndCompute(self.prev_gray, self.prev_mask)
        k2, d2 = self.orb.detectAndCompute(gray, mask)
        if d1 is None or d2 is None or len(k1) < 20 or len(k2) < 20:
            return np.eye(3)
        m = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(d1, d2)
        if len(m) < 20:
            return np.eye(3)
        p1 = np.float32([k1[x.queryIdx].pt for x in m])
        p2 = np.float32([k2[x.trainIdx].pt for x in m])
        M, inl = cv2.findHomography(p1, p2, cv2.RANSAC, 3.0)
        if M is None or inl.sum() < 15:
            return np.eye(3)
        return M

    def _refine(self, gray, Hc, mask):
        """Snap the projected court lines onto the painted lines in this frame."""
        h, w = gray.shape
        g = cv2.GaussianBlur(gray, (3, 3), 0).astype(np.float32)
        court_pts, img_pts = [], []
        offs = np.arange(-self.search, self.search + 1)
        for p, d in self.samples:
            q = cv2.perspectiveTransform(np.array([[p]], np.float64), Hc)[0, 0]
            q2 = cv2.perspectiveTransform(np.array([[p + d * 0.5]], np.float64), Hc)[0, 0]
            if not (8 + self.search < q[0] < w - 8 - self.search and 8 + self.search < q[1] < h - 8 - self.search):
                continue
            if mask[int(q[1]), int(q[0])] == 0:
                continue
            t = q2 - q
            nt = np.linalg.norm(t)
            if nt < 1e-3:
                continue
            n = np.array([-t[1], t[0]]) / nt
            xs = (q[0] + n[0] * offs).astype(int)
            ys = (q[1] + n[1] * offs).astype(int)
            prof = g[ys, xs]
            dev = prof - np.median(prof)
            k = int(np.argmax(np.abs(dev)))
            if abs(dev[k]) < 30:
                continue
            # sub-pixel: weighted centre of the line pixels around the peak
            sign = np.sign(dev[k])
            sel = np.arange(max(k - 3, 0), min(k + 4, len(offs)))
            wts = np.clip(sign * dev[sel], 0, None)
            if wts.sum() <= 0:
                continue
            o = float((offs[sel] * wts).sum() / wts.sum())
            court_pts.append(p)
            img_pts.append(q + n * o)
        if len(court_pts) < self.min_matches:
            return None, len(court_pts)
        H, inl = cv2.findHomography(np.float64(court_pts), np.float64(img_pts), cv2.RANSAC, 2.5)
        if H is None:
            return None, len(court_pts)
        return H, int(inl.sum())

    # ---- main entry ----------------------------------------------------------
    def update(self, frame_bgr, player_boxes=(), ignore_rects=()) -> TrackState:
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        hist = self._hist(gray)
        cut = self.prev_hist is not None and cv2.compareHist(self.prev_hist, hist, cv2.HISTCMP_CORREL) < 0.6
        self.prev_hist = hist
        if cut:
            # New camera angle (replay, close-up, next play in a highlight reel): the old
            # calibration means nothing now. Stay lost until recalibrated.
            self.prev_gray = None
            self.lost = True
            self.lost_frames = 0
            return TrackState(self.Hc, False, 0, cut=True)
        if self.lost:
            # Broadcasts usually come back to the same main camera after a replay or
            # close-up. Every few frames, try snapping the last good calibration onto
            # the court lines again; resume when it clearly fits.
            self.lost_frames += 1
            if self.lost_frames % 5 == 0:
                # no player masking here: RANSAC copes with them, and we need every line point
                mask = self._floor_mask(gray.shape, self.Hc, (), ignore_rects)
                Hc, n = self.Hc, 0
                for _ in range(3):
                    H2, n = self._refine(gray, Hc, mask)
                    if H2 is None:
                        break
                    Hc = H2
                if n >= int(1.5 * self.min_matches) and self._sane(Hc):
                    self.Hc = Hc / Hc[2, 2]
                    self.lost = False
                    self.prev_gray = gray
                    self.prev_mask = mask
                    return TrackState(self.Hc, True, n)
            return TrackState(self.Hc, False, 0)

        mask = self._floor_mask(gray.shape, self.Hc, player_boxes, ignore_rects)
        M = self._predict_motion(gray, mask)
        Hc = M @ self.Hc
        n = 0
        for _ in range(3):  # a few snap iterations
            H2, n = self._refine(gray, Hc, mask)
            if H2 is None:
                break
            Hc = H2
        ok = n >= self.min_matches and self._sane(Hc)
        if ok:
            self.Hc = Hc / Hc[2, 2]
        self.prev_gray = gray
        self.prev_mask = self._floor_mask(gray.shape, self.Hc, player_boxes, ignore_rects)
        return TrackState(self.Hc, ok, n)

    @property
    def H_img_to_court(self) -> np.ndarray:
        return np.linalg.inv(self.Hc)
