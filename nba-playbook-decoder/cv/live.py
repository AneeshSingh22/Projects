"""Live tracking while you watch: grabs your screen, tracks players, shows the overlay.

    python cv/live.py --teams BKN:black NO:red

1. A screenshot of your screen opens: drag a box around the game video, press ENTER.
   (Use --region x,y,w,h to skip this, or --monitor 2 for a second screen.)
2. Calibrate: click 4+ court landmarks on that frame (see calibrate.py), ENTER.
   Then drag boxes over the scoreboard / logos to ignore, ESC.
3. The "NBA live tracking" window shows the broadcast with player tags and a live
   2D court. Keep it on the other half of the screen or a second monitor so it
   doesn't capture itself.

Keys in the tracking window:
   C  recalibrate (after the camera switched to a different angle for a while)
   SPACE  pause / resume      R  start/stop recording to out/live/*.mp4      Q  quit

Speed: on a laptop GPU (e.g. MX450) yolo11n at --imgsz 960 runs ~10-20 fps. Without a
CUDA build of PyTorch it runs on the CPU (a few fps). See cv/README.md.

Test without a screen: --source clip.mp4 --calib calib.json --headless reads a file
as if it were the screen.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from calibrate import interactive  # noqa: E402
from pipeline import Pipeline  # noqa: E402
from render import Renderer  # noqa: E402
from run_video import parse_teams  # noqa: E402

WIN = "NBA live tracking"


class ScreenSource:
    def __init__(self, monitor: int = 1, region: tuple | None = None):
        import mss  # pip install mss

        self.sct = mss.mss()
        mon = self.sct.monitors[monitor]
        if region is None:
            shot = np.array(self.sct.grab(mon))[:, :, :3]
            scale = min(1.0, 1400 / shot.shape[1])
            small = cv2.resize(shot, None, fx=scale, fy=scale)
            x, y, w, h = cv2.selectROI("Drag a box around the game video, then ENTER", small, showCrosshair=False)
            cv2.destroyAllWindows()
            if w == 0 or h == 0:
                x, y, w, h = 0, 0, small.shape[1], small.shape[0]
            region = (int(x / scale), int(y / scale), int(w / scale), int(h / scale))
        x, y, w, h = region
        self.box = {"left": mon["left"] + x, "top": mon["top"] + y, "width": w, "height": h}
        print("capturing", self.box)

    def read(self):
        return True, np.ascontiguousarray(np.array(self.sct.grab(self.box))[:, :, :3])


class FileSource:
    """Plays a video file as if it were the screen (for testing)."""

    def __init__(self, path):
        self.cap = cv2.VideoCapture(str(path))

    def read(self):
        return self.cap.read()


def fit_width(img, width):
    if width and img.shape[1] != width:
        return cv2.resize(img, (width, int(img.shape[0] * width / img.shape[1])), interpolation=cv2.INTER_AREA)
    return img


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--teams", nargs=2, default=["BKN:black", "NO:red"], help="NAME:color NAME:color")
    ap.add_argument("--monitor", type=int, default=1)
    ap.add_argument("--region", help="x,y,w,h of the game video on screen")
    ap.add_argument("--source", type=Path, help="video file instead of the screen (testing)")
    ap.add_argument("--calib", type=Path, help="reuse a calibration JSON instead of clicking")
    ap.add_argument("--model", default="yolo11n.pt")
    ap.add_argument("--imgsz", type=int, default=960)
    ap.add_argument("--work-width", type=int, default=1280, help="frames are resized to this width before tracking")
    ap.add_argument("--show-width", type=int, default=1280, help="width of the tracking window")
    ap.add_argument("--headless", action="store_true", help="no window (testing)")
    ap.add_argument("--max-frames", type=int, default=0)
    ap.add_argument("--out", type=Path, default=HERE.parent / "out" / "live")
    args = ap.parse_args()

    colors = parse_teams(args.teams)
    src = FileSource(args.source) if args.source else ScreenSource(
        args.monitor, tuple(int(v) for v in args.region.split(",")) if args.region else None)
    ok, frame = src.read()
    if not ok:
        sys.exit("no frames")
    frame = fit_width(frame, args.work_width)

    if args.calib:
        c = json.loads(args.calib.read_text())
        H = np.array(c["H_img_to_court"], float)
        ignore = [tuple(r) for r in c.get("ignore", [])]
        if c.get("frame_size") and c["frame_size"][0] != frame.shape[1]:
            # calibration was made on a different resolution: rescale pixels
            s = c["frame_size"][0] / frame.shape[1]
            S = np.diag([s, s, 1.0])
            H = H @ S
            ignore = [tuple(int(v / s) for v in r) for r in ignore]
    else:
        got = interactive(frame)
        if got is None:
            sys.exit("cancelled")
        H, ignore = got

    pipe = Pipeline(H, model_path=args.model, imgsz=args.imgsz, colors=colors, ignore_rects=tuple(ignore))
    rend = Renderer(colors, title=f"LIVE  {colors.names[0]} vs {colors.names[1]}")
    writer, paused, n, t0 = None, False, 0, time.time()
    last = time.time()
    fps = 0.0
    while True:
        if not paused:
            ok, frame = src.read()
            if not ok:
                break
            frame = fit_width(frame, args.work_width)
            res = pipe.process(frame)
            now = time.time()
            fps = 0.9 * fps + 0.1 / max(now - last, 1e-3) if n else 0.0
            last = now
            out = rend.draw(frame, res, now - t0, fps=fps)
            n += 1
            if writer is not None:
                writer.write(out)
            if args.headless and n % 25 == 0:
                print(f"{n} frames  {fps:.1f} fps  court lock {'ON' if res.calibrated else 'LOST'}", flush=True)
        if args.max_frames and n >= args.max_frames:
            break
        if args.headless:
            continue
        cv2.imshow(WIN, fit_width(out, args.show_width))
        key = cv2.waitKey(1) & 0xFF
        if key in (ord("q"), 27):
            break
        if key == ord(" "):
            paused = not paused
        if key in (ord("c"), ord("C")):
            got = interactive(frame)
            if got is not None:
                pipe.camera.recalibrate(got[0])
                pipe.ignore_rects = tuple(tuple(r) for r in got[1]) or pipe.ignore_rects
        if key in (ord("r"), ord("R")):
            if writer is None:
                args.out.mkdir(parents=True, exist_ok=True)
                path = args.out / time.strftime("live_%Y%m%d_%H%M%S.mp4")
                writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 15, out.shape[1::-1])
                print("recording to", path)
            else:
                writer.release()
                writer = None
                print("recording stopped")
    if writer is not None:
        writer.release()
    cv2.destroyAllWindows()
    print(f"{n} frames, {n / max(time.time() - t0, 1e-3):.1f} fps average")


if __name__ == "__main__":
    main()
