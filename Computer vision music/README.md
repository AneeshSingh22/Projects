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

**4 · Scribble**
- Pinch thumb + index and move to draw a glowing line in the air. Release to finish. A quick tap makes a single note.
- A pink playhead sweeps left → right and plays whatever it crosses: higher = higher pitch, left → right = time. Lines crossing it together play as chords.
- **Scribble loop** sets how long one sweep takes. **Snap to scale** keeps every pitch in key (turn it off for smooth slides).

**3 · Song (learn a song)**
- Click **Load MIDI…** (or drag a `.mid` file onto the page). Try **Demo: Ode to Joy** to test.
- The app detects the key, picks the melody track (change it in the dropdown), and fits the song into three octaves.
- *Pinch mode:* the zone you need lights up gold with "RIGHT hand · RING · A4", and the finger to pinch gets a gold ring.
- *Strings mode:* dashed outlines show every string the song needs. Draw over them and they snap into place (or click **Build strings for me**). The string to pluck next glows.
- It waits for the right note before moving on. The strip at the bottom shows the next notes. **▶ Listen** plays the melody (at 50/75/100% speed) so you know how it goes.
- Melody only: when notes overlap, the highest one is used. Notes outside the key are rounded to the nearest note in the key.

## Controls

| Key | Action |
| --- | --- |
| `1` / `2` / `4` | Pinch notes / Strings / Scribble mode |
| `S` | Cycle scale (Major, Minor, Pentatonic) |
| `Z` | Undo last string or scribble |
| `C` | Clear strings or scribbles |
| `H` | Hide / show camera feed |
| `3` | Show / hide song panel |

The **Zoom** slider resizes the camera view; **Pinch sensitivity** sets how close your fingers must be to count as a pinch (raise it if pinches are missed, lower it if notes fire by accident).

## How it works

- 21 landmarks per hand from MediaPipe, smoothed with a One Euro filter (steady when still, responsive when moving).
- Pinches are measured in 3D using MediaPipe's real-world landmarks, so they register even when your hand is tilted.
- Sustained notes use layered oscillators; plucked strings use Karplus-Strong synthesis. A generated reverb sits on top.

Everything is a single `index.html` with no build step or install.
