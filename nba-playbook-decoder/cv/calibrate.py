"""Calibrate a broadcast frame: click court landmarks -> pixel-to-court homography.

    python cv/calibrate.py --video clips/play.mp4 --time 0 --out clips/left.json
    python cv/calibrate.py --video clips/play.mp4 --time 18 --out clips/right.json   # other basket
    python cv/calibrate.py --image screenshot.png --out calib.json

In the window:
  * the top bar names a court landmark: click exactly on it, or press N to skip it
    if it isn't visible. 4 landmarks minimum, 5-6 spread across the court is better
    (lane corners + a baseline/sideline corner work well).
  * M switches between the left and the right basket.
  * B undoes the last click.   ENTER finishes.   Q quits without saving.
Then the court lines are drawn on top of the frame (snapped to the painted lines):
  ENTER saves, R starts over.
Last, drag boxes over the scoreboard / channel logos / video controls so they're
ignored (ENTER after each box, ESC when done).

Non-interactive (for scripts): --points "x,y,px,py;x,y,px,py;..." with court feet and pixels.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from camera import CourtTracker  # noqa: E402
from court import LANDMARKS, draw_court_overlay  # noqa: E402

WIN = "calibrate"


def homography(court_pts, px_pts) -> np.ndarray:
    H, _ = cv2.findHomography(np.float64(px_pts), np.float64(court_pts), 0)
    return H


def snap(frame, H_img_to_court, ignore_rects=(), clicked_px=None, max_move_px=None) -> np.ndarray:
    """Refine a rough calibration by fitting the projected lines to the painted ones.
    Safety: if snapping would move the clicked landmarks by more than a few pixels it
    probably latched onto the wrong lines, so the clicked calibration is kept."""
    w = frame.shape[1]
    tr = CourtTracker(H_img_to_court, search_px=max(6, int(14 * w / 1920)))
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    mask = tr._floor_mask(gray.shape, tr.Hc, (), ignore_rects)
    Hc = tr.Hc
    for _ in range(4):
        H2, n = tr._refine(gray, Hc, mask)
        if H2 is None or not tr._sane(H2):
            break
        Hc = H2
    H_new = np.linalg.inv(Hc / Hc[2, 2])
    if clicked_px is not None and len(clicked_px):
        max_move_px = max_move_px or max(4.0, 6.0 * w / 1920)
        P = np.float64(clicked_px).reshape(-1, 1, 2)
        court = cv2.perspectiveTransform(P, H_img_to_court)
        back = cv2.perspectiveTransform(court, np.linalg.inv(H_new)).reshape(-1, 2)
        if np.mean(np.linalg.norm(back - P.reshape(-1, 2), axis=1)) > max_move_px:
            return H_img_to_court
    return H_new


def interactive(frame) -> tuple[np.ndarray, list] | None:
    """Returns (H_img_to_court, ignore_rects) or None if cancelled."""
    h, w = frame.shape[:2]
    scale = min(1.0, 1600 / w)
    names = list(LANDMARKS)
    while True:
        side, k, clicks = "left", 0, []   # clicks: (court_xy, pixel_xy)
        state = {"click": None}

        def on_mouse(ev, x, y, *_):
            if ev == cv2.EVENT_LBUTTONDOWN:
                state["click"] = (x / scale, y / scale)

        cv2.namedWindow(WIN, cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO)
        cv2.setMouseCallback(WIN, on_mouse)
        while True:
            view = cv2.resize(frame, None, fx=scale, fy=scale)
            for c, p in clicks:
                cv2.circle(view, (int(p[0] * scale), int(p[1] * scale)), 6, (0, 255, 255), 2)
            name = names[k % len(names)]
            cx, cy = LANDMARKS[name]
            if side == "right":
                cx = 94 - cx
            bar = f"[{side} basket] click: {name}   (N skip, M other basket, B undo, ENTER done: {len(clicks)}/4+)"
            cv2.rectangle(view, (0, 0), (view.shape[1], 34), (20, 20, 20), -1)
            cv2.putText(view, bar, (10, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.imshow(WIN, view)
            key = cv2.waitKey(20) & 0xFF
            if state["click"] is not None:
                clicks.append(((cx, cy), state["click"]))
                state["click"] = None
                k += 1
            elif key in (ord("n"), ord("N")):
                k += 1
            elif key in (ord("m"), ord("M")):
                side = "right" if side == "left" else "left"
            elif key in (ord("b"), ord("B")) and clicks:
                clicks.pop()
                k = max(k - 1, 0)
            elif key in (13, 10) and len(clicks) >= 4:
                break
            elif key in (ord("q"), ord("Q"), 27):
                cv2.destroyWindow(WIN)
                return None
        H = homography([c for c, _ in clicks], [p for _, p in clicks])
        H = snap(frame, H, clicked_px=[p for _, p in clicks])
        over = cv2.resize(draw_court_overlay(frame, H, (255, 0, 255), 2, 0.9), None, fx=scale, fy=scale)
        cv2.rectangle(over, (0, 0), (over.shape[1], 34), (20, 20, 20), -1)
        cv2.putText(over, "Do the pink lines sit on the court lines?  ENTER = save,  R = redo",
                    (10, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.imshow(WIN, over)
        while True:
            key = cv2.waitKey(0) & 0xFF
            if key in (13, 10, ord("r"), ord("R"), 27, ord("q")):
                break
        if key in (27, ord("q")):
            cv2.destroyWindow(WIN)
            return None
        if key in (13, 10):
            break
    small = cv2.resize(frame, None, fx=scale, fy=scale)
    cv2.putText(small, "Drag a box over the scoreboard / logos to ignore, ENTER after each, ESC when done",
                (10, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2, cv2.LINE_AA)
    rois = cv2.selectROIs(WIN, small, showCrosshair=False)
    cv2.destroyWindow(WIN)
    ignore = [[int(x / scale), int(y / scale), int((x + rw) / scale), int((y + rh) / scale)] for x, y, rw, rh in rois]
    return H, ignore


def save(path: Path, H, ignore=(), size=None, frame=None) -> None:
    """Writes the calibration JSON and, next to it, the frame it was made on (so the
    tracker can recognise this camera view again when it comes back)."""
    rec = {"H_img_to_court": np.asarray(H).tolist(), "ignore": list(ignore), "frame_size": size}
    if frame is not None:
        img = path.with_suffix(".jpg")
        cv2.imwrite(str(img), frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
        rec["frame"] = img.name
    path.write_text(json.dumps(rec, indent=1))
    print("saved", path)


def load(path: Path, width: int | None = None):
    """(H_img_to_court, ignore_rects, frame or None), rescaled to frames `width` px wide."""
    c = json.loads(Path(path).read_text())
    H = np.array(c["H_img_to_court"], float)
    ignore = [tuple(r) for r in c.get("ignore", [])]
    frame = cv2.imread(str(Path(path).parent / c["frame"])) if c.get("frame") else None
    src_w = (c.get("frame_size") or [None])[0]
    if width and src_w and src_w != width:
        s = src_w / width
        H = H @ np.diag([s, s, 1.0])
        ignore = [tuple(int(v / s) for v in r) for r in ignore]
        if frame is not None:
            frame = cv2.resize(frame, (width, int(frame.shape[0] / s)))
    return H, ignore, frame


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", type=Path)
    ap.add_argument("--time", type=float, default=0.0, help="seconds into the video")
    ap.add_argument("--image", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--points", help='non-interactive: "x_ft,y_ft,px,py;..." (4 or more)')
    ap.add_argument("--ignore", nargs="*", default=[], help="x1,y1,x2,y2 rectangles to ignore (with --points)")
    ap.add_argument("--preview", type=Path, help="write the frame with the court drawn on it")
    args = ap.parse_args()

    if args.image:
        frame = cv2.imread(str(args.image))
    else:
        cap = cv2.VideoCapture(str(args.video))
        cap.set(cv2.CAP_PROP_POS_MSEC, args.time * 1000)
        ok, frame = cap.read()
        if not ok:
            sys.exit("could not read the video")

    if args.points:
        rows = [[float(v) for v in r.split(",")] for r in args.points.split(";") if r.strip()]
        ignore = [[int(v) for v in r.split(",")] for r in args.ignore]
        H = snap(frame, homography([r[:2] for r in rows], [r[2:] for r in rows]), ignore,
                 clicked_px=[r[2:] for r in rows])
    else:
        got = interactive(frame)
        if got is None:
            sys.exit("cancelled")
        H, ignore = got
    save(args.out, H, ignore, size=list(frame.shape[1::-1]), frame=frame)
    if args.preview:
        cv2.imwrite(str(args.preview), draw_court_overlay(frame, H, (255, 0, 255), 2, 0.9))


if __name__ == "__main__":
    main()
