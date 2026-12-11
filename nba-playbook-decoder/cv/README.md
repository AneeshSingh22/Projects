# Phase 2: broadcast video → court coordinates (plan)

Goal: produce the same thing SportVU gives us in Phase 1 (10 players + ball,
in feet, ~25 fps) from a broadcast clip. Then the Phase 1 code runs on it unchanged.

## Pipeline

| Step | What | Starting point |
|---|---|---|
| 1. Shot filter | Keep only the main wide "game camera" shots; drop close-ups, replays, crowd | Shot-boundary detection (frame histogram diff) + a tiny classifier on court-line pixels |
| 2. Detect | Players, refs, ball per frame | YOLO (Ultralytics) fine-tuned on a Roboflow basketball dataset |
| 3. Court keypoints | Find lane corners, baseline, 3-pt arc, half-court line | YOLO-pose / keypoint model trained on ~300 hand-labeled frames |
| 4. Homography | Pixel → court feet every frame (camera pans & zooms) | `cv2.findHomography` on the keypoints, smoothed over time |
| 5. Track | Keep the same ID on a player across frames | ByteTrack / BoT-SORT (via `supervision`) |
| 6. Team + identity | Which team; which player | Jersey color clustering (k-means on torso crops) → jersey number OCR → roster from the box score |
| 7. Export | Same arrays as `playbook.sportvu.Game` | Write a loader so `after_timeout_possessions` just works |

## Hard parts to expect

- The camera only shows part of the court. Off-screen players are missing → interpolate, or accept 3–4 visible players for the first version.
- Replays and cuts break tracks. Detect cuts and restart tracking.
- Bunched players (screens!) cause ID swaps right when the play matters.
- Jersey numbers are rarely readable. Team color + court role is often enough to start.

## Milestones

1. Homography on a single still frame (click 4 court points by hand) → draw players on a 2D court.
2. Automatic keypoints + homography on a 10-second clip.
3. Detection + tracking on that clip → animated 2D court.
4. Run the after-timeout detector on a full game's video with play-by-play timestamps.
5. Check against Phase 1 diagrams for plays where both exist (2015-16 games).

## Footage

Use clips you have the right to use for personal research (e.g. your own recordings),
keep them out of the repo (`*.mp4` is git-ignored), and only publish derived coordinates
or diagrams.
