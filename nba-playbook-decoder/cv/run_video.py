"""Track a broadcast clip: annotated video + court coordinates + playbook replay page.

    # 1. calibrate the first frame once (click 4+ court landmarks)
    python cv/calibrate.py --video clips/play.mp4 --out clips/play_calib.json

    # 2. run the tracking
    python cv/run_video.py --video clips/play.mp4 --calib clips/play_calib.json \
        --teams NO:red BKN:black --ignore 440,920,1480,1000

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
    ap.add_argument("--calib", required=True, type=Path, help="JSON from calibrate.py (calibrates the first processed frame)")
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
    calib = json.loads(args.calib.read_text())
    H = np.array(calib["H_img_to_court"], float)
    out_dir = args.out / args.video.stem
    out_dir.mkdir(parents=True, exist_ok=True)

    ignore = tuple(tuple(r) for r in calib.get("ignore", [])) + tuple(parse_rect(r) for r in args.ignore)
    pipe = Pipeline(H, model_path=args.model, imgsz=args.imgsz, colors=colors, ignore_rects=ignore)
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

    # Replay page with detected actions, using the same viewer as the SportVU plays.
    try:
        from export import to_possession
        from playbook.actions import describe
        from playbook.viewer import play_record, write_html

        pos = to_possession(results, times, colors, label=args.title or args.video.stem)
        rec = play_record(0, pos, describe(pos), 1)
        write_html(out_dir / "playbook.html", pos.offense, [rec], 1, season=f"Video: {args.title or args.video.stem[:60]}",
                   title=f"{pos.offense} offense vs {pos.defense}, tracked from video")
        print("wrote", out_dir / "playbook.html")
    except ValueError as e:
        print("no replay page:", e)
    print("wrote", out_dir / "tracked.mp4")


if __name__ == "__main__":
    main()
