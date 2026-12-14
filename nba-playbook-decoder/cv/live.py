"""Live tracking while you watch: grabs your screen, tracks players, shows the overlay.

    python cv/live.py --teams BKN:black NO:red

1. A screenshot of your screen opens: drag a box around the game video, press ENTER.
   (Use --region x,y,w,h to skip this, or --monitor 2 for a second screen.)
2. Calibrate: click 4+ court landmarks on that frame (see calibrate.py), ENTER.
   Then drag boxes over the scoreboard / logos to ignore, ESC.
3. The "NBA live tracking" window shows the broadcast with player tags and a live
   2D court. It opens beside the game, can be dragged and resized, and on Windows 10/11
   it's hidden from the screen capture, so it can't film itself.

Keys in the tracking window:
   C  calibrate the current view. Do it once at each basket: the tracker remembers both
      (and every view it sees while locked) and re-locks by itself after replays.
   SPACE  pause / resume      R  start/stop recording to out/live/*.mp4      Q  quit

Speed: the status panel says whether the detector runs on the GPU or the CPU. On the CPU
expect ~3-6 fps; with the CUDA build of PyTorch on a laptop GPU ~10-20. See cv/README.md.

Test without a screen: --source clip.mp4 --calib calib.json --headless reads a file
as if it were the screen.
"""
from __future__ import annotations

import argparse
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


def exclude_from_capture(title: str) -> bool:
    """Windows 10 2004+: make our window invisible to screen capture, so the tracker
    never films its own output even when the window sits on top of the game."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title)
        return bool(hwnd) and bool(user32.SetWindowDisplayAffinity(hwnd, 0x11))  # WDA_EXCLUDEFROMCAPTURE
    except Exception:
        return False


def place_window(title: str, capture_box: dict | None, screen: dict | None, aspect: float, width: int = 0):
    """Resizable window, placed beside the game when there's room (drag/resize it freely)."""
    cv2.namedWindow(title, cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO)
    if screen and capture_box:
        right_space = screen["left"] + screen["width"] - (capture_box["left"] + capture_box["width"])
        left_space = capture_box["left"] - screen["left"]
        if not width:
            width = max(min(max(right_space, left_space) - 20, 1100), 560)
        x = capture_box["left"] + capture_box["width"] + 10 if right_space >= left_space else max(screen["left"], capture_box["left"] - width - 10)
        x = min(x, screen["left"] + screen["width"] - width)
        cv2.resizeWindow(title, width, int(width / aspect))
        cv2.moveWindow(title, int(x), int(screen["top"] + 40))
    else:
        width = width or 900
        cv2.resizeWindow(title, width, int(width / aspect))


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
        self.screen = mon
        self.box = {"left": mon["left"] + x, "top": mon["top"] + y, "width": w, "height": h}
        print("capturing", self.box)

    def read(self):
        return True, np.ascontiguousarray(np.array(self.sct.grab(self.box))[:, :, :3])


class FileSource:
    """Plays a video file as if it were the screen (for testing)."""

    def __init__(self, path):
        self.cap = cv2.VideoCapture(str(path))
        self.box = self.screen = None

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
    ap.add_argument("--calib", type=Path, nargs="+", help="reuse calibration JSONs instead of clicking")
    ap.add_argument("--court-model", help="court-keypoint model (.pt): no clicking at all")
    ap.add_argument("--model", default="yolo11n.pt")
    ap.add_argument("--imgsz", type=int, default=640, help="detector input size (640 fast, 960 more accurate)")
    ap.add_argument("--work-width", type=int, default=960, help="frames are resized to this width before tracking")
    ap.add_argument("--show-width", type=int, default=0, help="tracking window width (default: fits next to the game)")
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

    calib_frame, extra = frame, ()
    if args.calib:
        from calibrate import load
        views = [load(c, width=frame.shape[1]) for c in args.calib]
        H, ignore, calib_frame = views[0]
        extra = tuple((v[0], v[2]) for v in views[1:])
    elif args.court_model:
        H, ignore = None, []       # the model finds the court by itself
    else:
        got = interactive(frame)
        if got is None:
            sys.exit("cancelled")
        H, ignore = got

    pipe = Pipeline(H, model_path=args.model, imgsz=args.imgsz, colors=colors, ignore_rects=tuple(ignore),
                    calib_frame=calib_frame, extra_views=extra, court_model=args.court_model)
    rend = Renderer(colors, title=f"LIVE  {colors.names[0]} vs {colors.names[1]}  [{pipe.device}]")
    writer, paused, n, t0 = None, False, 0, time.time()
    window_ready = False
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
        if not window_ready:
            place_window(WIN, src.box, src.screen, out.shape[1] / out.shape[0], args.show_width)
        cv2.imshow(WIN, out)
        key = cv2.waitKey(1) & 0xFF
        if not window_ready:
            window_ready = True
            if exclude_from_capture(WIN):
                print("tracking window is hidden from screen capture: it can overlap the game")
            else:
                print("keep the tracking window outside the box around the game (it would film itself)")
        if key in (ord("q"), 27):
            break
        if key == ord(" "):
            paused = not paused
        if key in (ord("c"), ord("C")):
            # Calibrate the current camera view. It's added to the remembered views, so
            # do it once for each basket and the tracker can switch between them itself.
            got = interactive(frame)
            if got is not None:
                if pipe.camera is None:
                    pipe.H_img_to_court = got[0]
                else:
                    pipe.camera.add_keyframe(got[0], frame)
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
