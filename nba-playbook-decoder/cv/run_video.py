"""Track a broadcast clip: annotated video + court coordinates + playbook replay page.

    # 1. calibrate one frame at each basket (click 4+ court landmarks)
    python cv/calibrate.py --video clips/play.mp4 --time 2 --out clips/left.json
    python cv/calibrate.py --video clips/play.mp4 --time 20 --out clips/right.json

    # 2. run the tracking
    python cv/run_video.py --video clips/play.mp4 --calib clips/left.json clips/right.json \
        --teams NO:red BKN:black

Outputs in out/video/<clip name>/:
    tracked.mp4      broadcast with player tags, court lines and a live 2D court
    tracks.csv       frame, time, track id, team, court x/y (feet)
    playbook.html    the clip as a replay in the playbook viewer, with detected actions
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from pipeline import Pipeline, TeamColors  # noqa: E402
from render import Renderer  # noqa: E402

COLOR_BGR = {"red": (60, 60, 225), "black": (40, 40, 40), "white": (235, 235, 235), "blue": (200, 90, 30),
             "green": (60, 150, 40), "yellow": (40, 200, 230), "grey": (150, 150, 150)}


def parse_teams(spec: list[str]) -> TeamColors:
    (n1, c1), (n2, c2) = (s.split(":") for s in spec)
    return TeamColors(names=(n1, n2), draw_bgr=(COLOR_BGR[c1], COLOR_BGR[c2]), kinds=(c1, c2))


def parse_rect(s: str) -> tuple:
    return tuple(int(v) for v in s.split(","))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True, type=Path)
    ap.add_argument("--calib", type=Path, nargs="+", default=[],
                    help="one or more JSONs from calibrate.py, e.g. one per basket")
    ap.add_argument("--court-model", help="court-keypoint model (.pt): calibrates by itself, no clicks needed")
    ap.add_argument("--teams", nargs=2, default=["NO:red", "BKN:black"], help="NAME:color NAME:color (red, black, white, blue, green, yellow)")
    ap.add_argument("--ignore", nargs="*", default=[], help="x1,y1,x2,y2 screen areas to ignore (scoreboard, player controls)")
    ap.add_argument("--start", type=float, default=0.0, help="seconds")
    ap.add_argument("--end", type=float, default=1e9, help="seconds")
    ap.add_argument("--model", default="yolo11m.pt", help="YOLO weights (yolo11n.pt is faster, yolo11m.pt more accurate)")
    ap.add_argument("--imgsz", type=int, default=1280)
    ap.add_argument("--out", type=Path, default=HERE.parent / "out" / "video")
    ap.add_argument("--title", default="")
    args = ap.parse_args()

    colors = parse_teams(args.teams)
    from calibrate import load
    if not args.calib and not args.court_model:
        sys.exit("give --calib (from calibrate.py) and/or --court-model")
    views = [load(c) for c in args.calib]
    H, calib_ignore, calib_frame = views[0] if views else (None, [], None)
    out_dir = args.out / args.video.stem
    out_dir.mkdir(parents=True, exist_ok=True)

    ignore = tuple({tuple(r) for v in views for r in v[1]}) + tuple(parse_rect(r) for r in args.ignore)
    pipe = Pipeline(H, model_path=args.model, imgsz=args.imgsz, colors=colors, ignore_rects=ignore,
                    calib_frame=calib_frame, extra_views=tuple((v[0], v[2]) for v in views[1:]),
                    court_model=args.court_model)
    rend = Renderer(colors, title=args.title or args.video.stem[:40])

    cap = cv2.VideoCapture(str(args.video))
    cap.set(cv2.CAP_PROP_POS_MSEC, args.start * 1000)
    fps_in = cap.get(cv2.CAP_PROP_FPS) or 30
    W, Hh = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    writer = None  # created on the first frame (the output is wider: video + side column)

    results, times, rows = [], [], []
    t0, n = time.time(), 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
        if t > args.end:
            break
        res = pipe.process(frame)
        n += 1
        speed = n / (time.time() - t0)
        drawn = rend.draw(frame, res, t - args.start, fps=speed)
        if writer is None:
            writer = cv2.VideoWriter(str(out_dir / "tracked.mp4"), cv2.VideoWriter_fourcc(*"mp4v"),
                                     min(fps_in, 30), drawn.shape[1::-1])
        writer.write(drawn)
        results.append(res)
        times.append(t - args.start)
        for p in res.players:
            rows.append([res.index, round(t - args.start, 3), p.track_id, p.team, round(p.court[0], 2), round(p.court[1], 2)])
        if n % 25 == 0:
            print(f"{n} frames  {speed:.1f} fps  court lock {'ON' if res.calibrated else 'LOST'}", flush=True)
    if writer is not None:
        writer.release()

    with open(out_dir / "tracks.csv", "w", newline="") as f:
        csv.writer(f).writerows([["frame", "t", "track", "team", "x_ft", "y_ft"]] + rows)

    # Replay page: one replay per stretch of continuous tracking (a highlight video has
    # several plays, at both ends; each stretch between cuts becomes its own possession).
    from export import to_possession
    from playbook.actions import describe
    from playbook.viewer import play_record, write_html

    records, start, gap = [], None, 0
    segments = []
    for i, r in enumerate(results + [None]):
        if r is not None and r.calibrated:
            start = i if start is None else start
            gap = 0
            continue
        gap += 1
        if start is not None and (r is None or gap > 8):
            segments.append((start, i - gap + 1))
            start = None
    for a, b in segments:
        if times[b - 1] - times[a] < 3.0:
            continue
        try:
            pos = to_possession(results[a:b], times[a:b], colors,
                                label=f"{args.title or args.video.stem[:40]} · {times[a]:.0f}-{times[b - 1]:.0f}s")
        except ValueError:
            continue
        records.append(play_record(len(records), pos, describe(pos), len(records) + 1))
    if records:
        write_html(out_dir / "playbook.html", colors.names[0], records, 1,
                   season=f"Video: {args.title or args.video.stem[:60]}",
                   title=f"{colors.names[0]} vs {colors.names[1]}, tracked from video ({len(records)} plays)")
        print("wrote", out_dir / "playbook.html", f"({len(records)} plays)")
    else:
        print("no replay page: no stretch of 3+ seconds with the court locked")
    print("wrote", out_dir / "tracked.mp4")


if __name__ == "__main__":
    main()
