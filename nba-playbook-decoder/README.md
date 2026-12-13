# NBA Playbook Decoder

Rebuild a team's playbook from game footage: find the plays a coach draws up
(after timeouts and in late, close games), draw them like a whiteboard diagram,
and group the ones that keep coming back into named sets (Horns, Spain PnR,
Floppy, sideline out-of-bounds sets, …).

![Nets after-timeout scouting summary](docs/nets_scouting_summary.png)

*Scouting page generated for the 2015-16 Nets: 124 possessions right after a timeout, who finished
them, points per play, how each play started and which actions came first.*

![Animated replays](docs/animated_replays.png)

*Every play has an animated replay that runs through the shot: players move on the court, the
current action is ringed and named, the ball flight is traced after the release, and the result
(made / missed / turnover / fouled) pops up when the ball gets to the rim.*

## The idea in two halves

```
 broadcast video ──► [Phase 2: computer vision] ──► player + ball coordinates (feet)
                                                          │
 tracking data (SportVU 2015-16) ─────────────────────────┤
                                                          ▼
                     [Phase 1: play recognition] ──► after-timeout clips ──► diagrams ──► clusters = playbook
```

**Phase 1 works** on real NBA tracking data (2015-16, the last public season).
**Phase 2 works end to end on a first clip**: YOLO + court calibration + tracking turn
broadcast video into court coordinates, drawn live on the video, and the Phase 1 code runs
on them. It runs on a recorded clip or live on your screen while you watch.
See [`cv/README.md`](cv/README.md).

![Broadcast tracking](docs/video_tracking_overlay.jpg)

*Pelicans at Nets, Dec 10 2026: players tagged by team with speed and court position, the
court lines locked onto the floor as the camera pans, and a live 2D court in the corner.*

## Quick start (Phase 1)

```bash
pip install -r requirements.txt

# ~6 MB per game. Dataset covers Oct 27 2015 – Jan 23 2016 (636 games, ~40 per team).
python scripts/download_data.py --team BKN --max-games 45

# Find every after-timeout possession, detect the actions, build the playbook page
python scripts/decode_team.py --team BKN
#   --only-own-timeouts   only timeouts the team called itself
#   --frontcourt-only     only sideline/baseline out-of-bounds sets
#   --max-feet 8          "similar paths" threshold (smaller = stricter)
```

Then open **`out/BKN/playbook.html`** in a browser (double-click it). Everything is in that one file.

Output in `out/<TEAM>/`:
- `playbook.html`: scouting summary + animated replay of every play, grouped by play type or by similar paths, with filters (late & close, own timeouts, sideline/baseline OB, scored)
- `plays/*.png`: one static diagram per possession (numbered circles = where each player stood when the set started, grey = defense, dashed = ball)
- `possessions.csv`: one row per play: date, opponent, clock, who called the timeout, play type, result, finisher, points, shot style, detected actions
- `playbook.md`: the static diagrams grouped by similar paths (handy inside VS Code, Ctrl+Shift+V)

Full runs: Nets 124 after-timeout plays in 41 games (0.68 points per play), Warriors 143 in 42 games (0.92).

## How it works

| File | Does |
|---|---|
| `playbook/sportvu.py` | Loads the raw SportVU logs (25 Hz, 94×50 ft court) into one de-duplicated timeline |
| `playbook/pbp.py` | Play-by-play: timeouts, who called them, score margin, how the next possession ended |
| `playbook/possessions.py` | Cuts the clip after each timeout: from the inbound (clock restarts) to the shot release / turnover / foul, flipped so the offense always attacks right. Plays brought up the floor start when the ball crosses half court. Attaches result, finisher, assist and points |
| `playbook/actions.py` | Detects actions from the paths: passes, handoffs, ball screens (pick-and-roll / pop), down / back / flare / stagger screens, cuts, drives, catch-and-shoot vs off the dribble, sideline vs baseline inbound, Horns and Box alignments. Builds the play type and a one-line description |
| `playbook/plot.py` | Half-court whiteboard diagram |
| `playbook/cluster.py` | Play similarity: match players between two plays (Hungarian algorithm), try the mirror image, average distance in feet over the first 4 seconds → hierarchical clustering |
| `playbook/viewer.py` | Writes the self-contained `playbook.html` (scouting tables + canvas animations) |

## What I learned about the data

- The logs usually **drop the dead time** around a timeout, and sometimes the first 5–9 seconds
  after the inbound too. Those possessions are skipped (the set's start is missing), so roughly
  a third to half of timeouts give usable clips.
- Play-by-play clocks are whole seconds and shots are logged when they land, so the clip end
  is found from the ball going up (release), not the clock alone.
- Clean frontcourt inbounds (SLOB/BLOB) make the clearest diagrams. For plays brought up the
  floor, the set only starts once the ball crosses half court, so that's where diagrams start.
- Grouping by raw paths finds plays with the same *spacing*, but real repeats of the exact same
  set are rare in ~40 games (about 3 timeouts a game). Grouping by play type is more useful.
- Action detection is rule-based (distances and speeds), so it's fast and explainable but
  noisy. The thresholds live at the top of `playbook/actions.py`.

## Where do play names come from?

There is no public dataset that says "this possession was Horns Flare". The NBA and Synergy
publish *play-type* totals per team (pick-and-roll ball handler, off screen, handoff, cut, …)
but not per possession, and nobody publishes the names coaches use. So this project works the
way an advance scout does:

1. **Describe** each play from what the players do (how it starts + the first real action).
2. **Group** plays that look the same.
3. **You name** the recurring groups ("Spain PnR", "Floppy", "Zipper") after watching them,
   and those names become training labels for a classifier later.

The scouting questions don't need names anyway: *what do they run after a timeout, who gets
the shot, and does it work?* That's what `playbook.html` answers.

## Roadmap

**Phase 1: tracking data → plays**
- [x] Load SportVU + play-by-play, find after-timeout possessions
- [x] Late & close flag, who called the timeout, frontcourt vs backcourt inbound
- [x] Whiteboard diagrams
- [x] First-pass similarity + clustering
- [x] Run full teams (Nets, Warriors: ~40 games each), tune the grouping by eye (8 ft over the first 4 s)
- [x] Detect actions: ball screens, off-ball screens, handoffs, cuts, drives, catch-and-shoot
- [x] Play types ("Sideline OB · down screen") + finisher + points per play
- [x] Animated replay page with scouting summary
- [ ] Tune the action thresholds by watching replays (back screens are over-detected on plays brought up the floor)
- [ ] Group on the action sequence, not just the first action
- [ ] Hand-label 50–100 plays with set names → train a classifier

**Phase 2: broadcast video → coordinates** ([`cv/README.md`](cv/README.md))
- [x] Click-to-calibrate homography, snapped onto the painted lines
- [x] Court lock that follows camera pans, detects cuts and re-locks after replays
- [x] YOLO detection + ByteTrack, team by jersey colour, referees filtered
- [x] Overlay video with live 2D court; export into the Phase 1 format and replay page
- [x] Live mode from screen capture (`cv/live.py`)
- [ ] Basketball-trained ball/player model (ball is found in ~30% of frames now)
- [ ] Jersey numbers → real player names
- [ ] Automatic calibration (court keypoint model)
- [ ] Possession, shot and play-by-play matching from video

## Data sources

- Tracking: [linouk23/NBA-Player-Movements](https://github.com/linouk23/NBA-Player-Movements) (SportVU, 2015-16 half season)
- Play-by-play: [sealneaward/nba-movement-data](https://github.com/sealneaward/nba-movement-data) (`data/events/<game_id>.csv`)
- Current seasons: [`nba_api`](https://github.com/swar/nba_api) for play-by-play (no public tracking)
