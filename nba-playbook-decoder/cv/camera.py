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
     too few lines are found for a few frames, the tracker is lost.
  4. while it's locked it remembers camera positions (keyframes) as the camera pans
     from one end to the other; when lost, it tries those to re-lock by itself.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from court import court_polylines

H_COURT_SIZE = (94.0, 50.0)
# Share of the visible court-line points that must land on painted lines.
TRACK_FIT = 0.22    # to keep the lock from frame to frame
RELOCK_FIT = 0.30   # to re-lock after a cut (stricter: no history to lean on)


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
        self.orb_kf = cv2.ORB_create(4000)
        self.lost = False
        self.lost_frames = 0
        self.fails = 0
        self.frame_i = 0
        self.frame_w = 1920
        self.ignore_rects = ()
        self.court_model = None   # optional CourtKeypointModel: finds the court with no calibration
        self._last_bgr = None
        self.keyframes = [dict(Hc=self.Hc.copy(), kp=None, des=None)]   # image added on frame 1
        self.last_ratio = 0.0
        self._P = np.array([p for p, _ in self.samples], np.float64)
        self._D = np.array([d for _, d in self.samples], np.float64)

    def _sane(self, Hc, ref=None) -> bool:
        """Reject homographies that would mean the camera teleported or flipped."""
        corners = np.array([[0, 0], [94, 0], [94, 50], [0, 50]], np.float64).reshape(-1, 1, 2)
        a = cv2.perspectiveTransform(corners, Hc).reshape(-1, 2)
        b = cv2.perspectiveTransform(corners, self.Hc if ref is None else ref).reshape(-1, 2)
        if not np.all(np.isfinite(a)):
            return False
        area = lambda q: 0.5 * abs(np.dot(q[:, 0], np.roll(q[:, 1], 1)) - np.dot(q[:, 1], np.roll(q[:, 0], 1)))
        r = area(a) / max(area(b), 1e-6)
        return 0.6 < r < 1.6

    def recalibrate(self, H_img_to_court: np.ndarray) -> None:
        self.Hc = np.linalg.inv(H_img_to_court)
        self.prev_gray = None
        self.lost = False
        self.fails = 0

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
        """Snap the projected court lines onto the painted lines in this frame (vectorised)."""
        h, w = gray.shape
        g = cv2.GaussianBlur(gray, (3, 3), 0).astype(np.float32)
        q = cv2.perspectiveTransform(self._P.reshape(-1, 1, 2), Hc).reshape(-1, 2)
        q2 = cv2.perspectiveTransform((self._P + self._D * 0.5).reshape(-1, 1, 2), Hc).reshape(-1, 2)
        m = self.search + 8
        ok = np.all(np.isfinite(q), axis=1) & (q[:, 0] > m) & (q[:, 0] < w - m) & (q[:, 1] > m) & (q[:, 1] < h - m)
        if ok.sum() < self.min_matches:
            return None, int(ok.sum())
        idx = np.where(ok)[0]
        idx = idx[mask[q[idx, 1].astype(int), q[idx, 0].astype(int)] > 0]
        t = q2[idx] - q[idx]
        nt = np.linalg.norm(t, axis=1)
        keep = nt > 1e-3
        idx, t, nt = idx[keep], t[keep], nt[keep]
        n = np.stack([-t[:, 1], t[:, 0]], axis=1) / nt[:, None]
        offs = np.arange(-self.search, self.search + 1)
        xs = (q[idx, 0:1] + n[:, 0:1] * offs).astype(int)
        ys = (q[idx, 1:2] + n[:, 1:2] * offs).astype(int)
        prof = g[ys, xs]                                    # (N, 2S+1) brightness across each line
        dev = prof - np.median(prof, axis=1, keepdims=True)
        k = np.argmax(np.abs(dev), axis=1)
        peak = dev[np.arange(len(k)), k]
        good = np.abs(peak) >= 30
        if good.sum() < self.min_matches:
            return None, int(good.sum())
        # sub-pixel centre of the line around the peak
        win = np.clip(k[:, None] + np.arange(-3, 4), 0, len(offs) - 1)
        wts = np.clip(np.sign(peak)[:, None] * np.take_along_axis(dev, win, axis=1), 0, None)
        o = (offs[win] * wts).sum(axis=1) / np.maximum(wts.sum(axis=1), 1e-6)
        sel = good & (wts.sum(axis=1) > 0)
        court_pts = self._P[idx[sel]]
        img_pts = q[idx[sel]] + n[sel] * o[sel, None]
        if len(court_pts) < self.min_matches:
            return None, len(court_pts)
        H, inl = cv2.findHomography(court_pts, img_pts, cv2.RANSAC, 2.5)
        self.last_ratio = float(inl.sum()) / max(len(idx), 1) if H is not None else 0.0
        if H is None:
            return None, len(court_pts)
        return H, int(inl.sum())

    def _snap(self, gray, Hc, mask, iters=3):
        n = 0
        for _ in range(iters):
            H2, n = self._refine(gray, Hc, mask)
            if H2 is None:
                return Hc, n
            Hc = H2
        return Hc / Hc[2, 2], n

    # ---- keyframes: remembered camera views -----------------------------------
    # Each keyframe = a calibration + the floor features (ORB) of that frame. To re-lock,
    # we match the current frame's features against a keyframe: that gives the camera
    # motion between the two views even if the camera has panned a long way, then the
    # line snapping finishes the job.
    def _view_mask(self, shape):
        """Whole frame minus the scoreboard etc. The broadcast camera only rotates and
        zooms, so the stands move with the floor and their features count too."""
        m = np.full(shape, 255, np.uint8)
        for x1, y1, x2, y2 in self.ignore_rects:
            cv2.rectangle(m, (int(x1), int(y1)), (int(x2), int(y2)), 0, -1)
        return m

    def _make_keyframe(self, gray, Hc):
        kp, des = self.orb_kf.detectAndCompute(gray, self._view_mask(gray.shape))
        return dict(Hc=Hc.copy(), kp=kp, des=des)

    def _remember(self, gray):
        centre = cv2.perspectiveTransform(np.array([[[47.0, 25.0]]]), self.Hc)[0, 0]
        for k in self.keyframes:
            c = cv2.perspectiveTransform(np.array([[[47.0, 25.0]]]), k["Hc"])[0, 0]
            if np.linalg.norm(c - centre) < 0.12 * self.frame_w:
                return
        self.keyframes.append(self._make_keyframe(gray, self.Hc))
        self.keyframes = self.keyframes[:2] + self.keyframes[2:][-30:]   # keep the hand-made ones

    def _motion_from(self, kf, gray, mask):
        """Homography keyframe image -> current image from ORB matches, or None."""
        if kf.get("des") is None:
            return None
        kp, des = self.orb_kf.detectAndCompute(gray, mask)
        if des is None or len(kp) < 30:
            return None
        matches = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(kf["des"], des, k=2)
        good = [m[0] for m in matches if len(m) == 2 and m[0].distance < 0.8 * m[1].distance]
        if len(good) < 25:
            return None
        p1 = np.float32([kf["kp"][m.queryIdx].pt for m in good])
        p2 = np.float32([kp[m.trainIdx].pt for m in good])
        M, inl = cv2.findHomography(p1, p2, cv2.RANSAC, 4.0)
        if M is None or inl.sum() < 20:
            return None
        return M

    def _try_relock(self, gray, ignore_rects):
        """Try the last good calibration and the remembered camera views."""
        full = self._view_mask(gray.shape)
        cands = [self.Hc]
        # rotate through the keyframes a few at a time to keep each frame cheap
        kfs = self.keyframes[::-1]
        start = (self.lost_frames // 2) * 3
        for i in range(min(3, len(kfs))):
            kf = kfs[(start + i) % len(kfs)]
            cands.append(kf["Hc"])
            M = self._motion_from(kf, gray, full)
            if M is not None:
                cands.append(M @ kf["Hc"])
        if self.court_model is not None and self.lost_frames % 4 == 1:
            Hm = self.court_model.calibrate(self._last_bgr, ignore_rects)
            if Hm is not None:
                cands.append(np.linalg.inv(Hm))
        best, best_n = None, 0
        for H0 in cands:
            if not self._sane(H0, ref=H0) or not np.all(np.isfinite(H0)):
                continue
            mask = self._floor_mask(gray.shape, H0, (), ignore_rects)
            Hc, n = self._snap(gray, H0, mask)
            # Most of the lines that should be visible must really be there: logos and
            # ads have strong edges too, and a half-fitting court is a false lock.
            if n > best_n and self.last_ratio >= RELOCK_FIT and self._sane(Hc, ref=H0):
                best, best_n = Hc, n
        if best is not None and best_n >= int(1.5 * self.min_matches):
            return best, best_n
        return None, best_n

    # ---- main entry ----------------------------------------------------------
    def update(self, frame_bgr, player_boxes=(), ignore_rects=()) -> TrackState:
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        self._last_bgr = frame_bgr
        self.frame_w = gray.shape[1]
        self.frame_i += 1
        self.ignore_rects = ignore_rects
        if self.frame_i == 1 and self.keyframes[0]["des"] is None:
            self.keyframes[0] = self._make_keyframe(gray, self.keyframes[0]["Hc"])
        hist = self._hist(gray)
        cut = self.prev_hist is not None and cv2.compareHist(self.prev_hist, hist, cv2.HISTCMP_CORREL) < 0.6
        self.prev_hist = hist
        if cut and not self.lost:
            self.prev_gray = None
            self.lost = True
            self.lost_frames = 0
        if self.lost:
            # Broadcasts come back to the main camera after replays and close-ups, often
            # pointed at the other basket. Try the remembered positions every other frame.
            self.lost_frames += 1
            if self.lost_frames % 2 == 1:
                Hc, n = self._try_relock(gray, ignore_rects)
                if Hc is not None:
                    self.Hc, self.lost, self.fails = Hc, False, 0
                    self.prev_gray = gray
                    self.prev_mask = self._floor_mask(gray.shape, self.Hc, player_boxes, ignore_rects)
                    return TrackState(self.Hc, True, n)
            return TrackState(self.Hc, False, 0, cut=cut)

        mask = self._floor_mask(gray.shape, self.Hc, player_boxes, ignore_rects)
        M = self._predict_motion(gray, mask)
        Hc, n = self._snap(gray, M @ self.Hc, mask)
        ok = n >= self.min_matches and self.last_ratio >= TRACK_FIT and self._sane(Hc)
        if ok:
            self.Hc, self.fails = Hc, 0
            if self.frame_i % 10 == 0:
                self._remember(gray)
        else:
            self.fails += 1
            if self.fails >= 3:          # a fast pan or a cut the histogram didn't catch
                self.lost, self.lost_frames = True, 0
        self.prev_gray = gray
        self.prev_mask = self._floor_mask(gray.shape, self.Hc, player_boxes, ignore_rects)
        return TrackState(self.Hc, ok, n)

    def add_keyframe(self, H_img_to_court: np.ndarray, frame_bgr=None, make_current: bool = True) -> None:
        """Add a calibration for another camera view (e.g. the other basket). Pass the
        frame it was made on so the view can be recognised again later."""
        Hc = np.linalg.inv(H_img_to_court)
        if frame_bgr is not None:
            self.keyframes.insert(1, self._make_keyframe(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY), Hc))
        else:
            self.keyframes.insert(1, dict(Hc=Hc, kp=None, des=None))
        if make_current:
            self.recalibrate(H_img_to_court)

    @property
    def H_img_to_court(self) -> np.ndarray:
        return np.linalg.inv(self.Hc)
