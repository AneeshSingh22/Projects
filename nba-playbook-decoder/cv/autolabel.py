"""Turn calibrated clips into training data for a court-keypoint model (no hand labels).

    python cv/autolabel.py --video clips/game1.mp4 --calib clips/left.json clips/right.json \
        --out datasets/court

Every frame where the court lock fits the painted lines well already "knows" where every
court landmark is: we project the 28 landmarks (cv/court.py COURT_KEYPOINTS) into the
frame and save the frame + their positions in YOLO-pose format. Frames are sampled
(--every), only strong fits are kept, and whole stretches go to train or val so the
validation frames aren't near-copies of training frames.

Run it on several clips (different arenas, both baskets): each run adds to the same
dataset folder. Then train with cv/train_court_keypoints.ipynb (free Colab GPU).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from calibrate import load  # noqa: E402
from camera import CourtTracker  # noqa: E402
from court import FLIP_IDX, KEYPOINT_XY, draw_court_overlay, project_visible  # noqa: E402

MIN_FIT = 0.33      # share of visible line points on painted lines (strong lock only)
MIN_POINTS = 80


def write_yaml(root: Path) -> None:
    (root / "court.yaml").write_text(
        f"path: {root.resolve().as_posix()}\ntrain: images/train\nval: images/val\n"
        f"kpt_shape: [{len(KEYPOINT_XY)}, 3]\nflip_idx: {FLIP_IDX}\nnames:\n  0: court\n")


def label_line(H_court_to_img, w, h, margin=0.0) -> str | None:
    px, vis = project_visible(H_court_to_img, KEYPOINT_XY, w, h)
    if vis.sum() < 4:
        return None
    # box = the visible part of the court (the court polygon clipped to the frame)
    corners = cv2.perspectiveTransform(np.array([[[0, 0]], [[94, 0]], [[94, 50]], [[0, 50]]], np.float64),
                                       H_court_to_img).reshape(-1, 2)
    x1, y1 = np.clip(corners.min(0), 0, [w, h])
    x2, y2 = np.clip(corners.max(0), 0, [w, h])
    if x2 - x1 < 10 or y2 - y1 < 10:
        return None
    vals = [0, (x1 + x2) / 2 / w, (y1 + y2) / 2 / h, (x2 - x1) / w, (y2 - y1) / h]
    for (x, y), v in zip(px, vis):
        vals += [x / w, y / h, 2] if v else [0, 0, 0]
    return " ".join(f"{v:.6f}" if isinstance(v, float) else str(int(v)) for v in vals)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True, type=Path)
    ap.add_argument("--calib", required=True, type=Path, nargs="+")
    ap.add_argument("--out", type=Path, default=HERE.parent / "datasets" / "court")
    ap.add_argument("--every", type=int, default=4, help="keep every Nth good frame")
    ap.add_argument("--val-every", type=int, default=5, help="every Nth stretch (2 s) goes to validation")
    ap.add_argument("--preview", type=int, default=3, help="write N preview images with the labels drawn")
    args = ap.parse_args()

    views = [load(c) for c in args.calib]
    H, ignore, frame0 = views[0]
    tr = CourtTracker(H)
    tr.ignore_rects = tuple(ignore)
    first = True
    for d in ("images/train", "images/val", "labels/train", "labels/val", "preview"):
        (args.out / d).mkdir(parents=True, exist_ok=True)

    cap = cv2.VideoCapture(str(args.video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    i = kept = good = previews = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if first:
            tr.search = max(6, int(14 * frame.shape[1] / 1920))
            if frame0 is not None:
                tr.keyframes[0] = tr._make_keyframe(cv2.cvtColor(frame0, cv2.COLOR_BGR2GRAY), tr.Hc)
            for Hx, fx in views[1:]:
                tr.add_keyframe(Hx, fx, make_current=False)
            first = False
        st = tr.update(frame, ignore_rects=tuple(ignore))
        i += 1
        if not (st.ok and st.n_matches >= MIN_POINTS and tr.last_ratio >= MIN_FIT):
            continue
        good += 1
        if good % args.every:
            continue
        h, w = frame.shape[:2]
        line = label_line(st.H_court_to_img, w, h)
        if line is None:
            continue
        split = "val" if int(i / (2 * fps)) % args.val_every == args.val_every - 1 else "train"
        name = f"{args.video.stem}_{i:06d}"
        cv2.imwrite(str(args.out / "images" / split / f"{name}.jpg"), frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
        (args.out / "labels" / split / f"{name}.txt").write_text(line + "\n")
        kept += 1
        if previews < args.preview and kept % 25 == 1:
            pv = draw_court_overlay(frame, np.linalg.inv(st.H_court_to_img), (255, 0, 255), 2, 0.6)
            px, vis = project_visible(st.H_court_to_img, KEYPOINT_XY, w, h)
            for k, (x, y) in enumerate(px):
                if vis[k]:
                    cv2.circle(pv, (int(x), int(y)), 7, (0, 255, 255), 2)
                    cv2.putText(pv, str(k), (int(x) + 8, int(y) - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
            cv2.imwrite(str(args.out / "preview" / f"{name}.jpg"), pv)
            previews += 1
    write_yaml(args.out)
    print(f"{i} frames read, {good} with a strong court lock, {kept} saved to {args.out}")


if __name__ == "__main__":
    main()
