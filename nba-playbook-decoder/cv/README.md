# Phase 2: broadcast video → court coordinates

Turns NBA broadcast footage into the same data SportVU gave us (players in feet on the
court, ~25 fps), draws it on top of the video, and feeds it to the Phase 1 playbook code.
Works on a recorded clip (`run_video.py`) or live on whatever you're watching (`live.py`).

![Tracking overlay](../docs/video_tracking_overlay.jpg)

## Setup (Windows, in the repo's `.venv`)

```powershell
pip install ultralytics lap mss
# Optional but ~5-10x faster: a CUDA build of PyTorch for the laptop GPU (e.g. MX450)
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu121
python -c "import torch; print(torch.cuda.is_available())"   # True = GPU in use
```

The YOLO weights (`yolo11n.pt`, `yolo11m.pt`) download automatically the first time.

## Run it on a clip

Record 10–40 s of the main game camera (Win + Alt + R), put it in `clips\` (git-ignored).

```powershell
# 1. Calibrate one frame: click 4+ court landmarks (lane corners + a baseline corner work best)
python cv/calibrate.py --video clips/play.mp4 --time 0 --out clips/play_calib.json

# 2. Track it
python cv/run_video.py --video clips/play.mp4 --calib clips/play_calib.json --teams NO:red BKN:black
```

`out/video/<clip>/` then has:
- `tracked.mp4`: the broadcast with player tags (team, number, speed, court position),
  the court lines projected onto the floor, and a live 2D court in the corner
- `tracks.csv`: every detection with its court position in feet
- `playbook.html`: the clip as a replay in the playbook viewer, with detected actions

## Run it live while you watch

```powershell
python cv/live.py --teams BKN:black NO:red
```

1. Put the game in a Chrome window (not full screen) on the left two-thirds of the screen.
2. Drag a box around just the video in the screenshot that pops up, ENTER.
3. Click the court landmarks (top bar tells you which; **M** switches basket, **N** skips),
   ENTER, check the pink lines, ENTER, box the scoreboard, ESC.
4. The tracking window opens beside the game: the video with tags on the left, the live
   2D court, status and player list on the right. Drag and resize it freely. On Windows
   10/11 it's hidden from the screen capture, so it can't film itself.

Keys: **C** calibrates the current view. Do it once when play is at the other basket too:
the tracker remembers both (plus every view it sees while locked) and re-locks by itself
after replays and when the camera swings to the other end. **R** records, **SPACE**
pauses, **Q** quits. The panel shows **[GPU]** or **[CPU]**: on the CPU expect ~5-8 fps,
which is choppy but works; the CUDA install above makes it smooth.

## How it works

| File | Step |
|---|---|
| `court.py` | Court geometry in feet, drawing the court on the video and the 2D minimap |
| `calibrate.py` | Click landmarks → homography (pixels → feet), then snap it onto the painted lines |
| `camera.py` | Keeps the calibration locked while the camera pans: floor feature matching (ORB) predicts the motion, then the projected court lines are snapped onto the real ones every frame. Detects camera cuts and re-locks by itself when the main camera comes back |
| `pipeline.py` | YOLO (people + ball) + ByteTrack IDs, feet → court, drops bench/fans, team by jersey colour, referees by their long trousers |
| `render.py` | The overlay: player tags with stable 1–5 numbers per team, speed, court lines, minimap with trails, status panel |
| `export.py` | Stitches tracker IDs into 5 players per team, resamples to 25 fps, builds a `Possession` so `playbook/` runs on video |
| `run_video.py` / `live.py` | Clip runner / screen-capture runner |

## First test: Pelicans at Nets, Dec 10 2026 (13 s highlight clip)

- **Court lock:** held through the camera pan for the whole first play (10 s), lost at the
  highlight edit's cut, and **re-locked by itself** when the main camera came back.
  The clip's third segment is a different camera angle, so tracking pauses there.
- **Players:** Pelicans (red) are found almost every frame. Nets (black) are missed more
  often (dark jerseys against dark crowd, overlapping players), so their 2D paths have gaps.
- **Ball:** the stock COCO model finds it in about 30% of frames.
- **Actions from video:** works end to end, but with gaps in the paths it only picks up a
  few cuts and screens so far.

## What's next

1. **Ball + player model trained on basketball.** E-BARD has open YOLOv8 weights for ball,
   hoop, player and referee (huggingface.co/GabrieleGiudici/E-BARD-detection-models,
   CC-BY-4.0). Download `BODD_yolov8n_0001.pt` and pass `--model` to try it (untested here).
2. **Jersey numbers** (OCR on the torso crop) → real player names from the box score.
3. **Automatic calibration:** a court-keypoint model so no clicking is needed.
4. **Possession logic from video:** who has the ball, shot detection, and matching the clip
   to play-by-play (game clock from the scoreboard).

## Footage

Use clips you're allowed to watch, for personal research. Keep them out of the repo
(`*.mp4` is git-ignored) and only share derived coordinates or diagrams.
