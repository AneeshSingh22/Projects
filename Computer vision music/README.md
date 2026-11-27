# Computer Vision Music — Air Instrument

Play music with your hands using just a webcam. Hand tracking runs in the browser with
[MediaPipe Hand Landmarker](https://ai.google.dev/edge/mediapipe/solutions/vision/hand_landmarker),
and the sound is generated live with the Web Audio API.

**▶ Open it:** https://raw.githack.com/AneeshSingh22/Projects/main/Computer%20vision%20music/index.html

(Use Chrome, click **Start**, and allow the camera. You need to be online the first time so the hand-tracking model can download.)

## Modes

**1 · Pinch notes**
- Touch your thumb to a finger to play a note; hold the pinch to hold the note.
- Hand on the left half of the screen plays C D E F, the right half plays G A B C.
- Move your hand into the high / middle / low band to change octave.

**2 · Strings**
- Pinch thumb + index, drag, and release to stretch a string of light.
- Longer strings play lower notes, shorter ones higher.
- Swipe a fingertip across a string to pluck it. A faster swipe plucks louder.

## Controls

| Key | Action |
| --- | --- |
| `1` / `2` | Pinch notes / Strings mode |
| `S` | Cycle scale (Major, Minor, Pentatonic) |
| `Z` | Undo last string |
| `C` | Clear strings |
| `H` | Hide / show camera feed |

The **Zoom** slider resizes the camera view; **Pinch sensitivity** sets how close your fingers must be to count as a pinch (raise it if pinches are missed, lower it if notes fire by accident).

## How it works

- 21 landmarks per hand from MediaPipe, smoothed with a One Euro filter (steady when still, responsive when moving).
- Pinches are measured in 3D using MediaPipe's real-world landmarks, so they register even when your hand is tilted.
- Sustained notes use layered oscillators; plucked strings use Karplus-Strong synthesis. A generated reverb sits on top.

Everything is a single `index.html` with no build step or install.
