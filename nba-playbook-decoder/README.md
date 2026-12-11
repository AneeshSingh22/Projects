# NBA Playbook Decoder

Rebuild a team's playbook from game footage: find the plays a coach draws up
(after timeouts and in late, close games), draw them like a whiteboard diagram,
and group the ones that keep coming back into named sets (Horns, Spain PnR,
Floppy, sideline out-of-bounds sets, …).

![Warriors sideline out-of-bounds play](docs/example_gsw_slob.png)

*A Warriors after-timeout play found automatically from 2015-16 tracking data:
sideline inbound, Clark (4) comes up from the block off screens and hits the 3.*

## The idea in two halves

```
 broadcast video ──► [Phase 2: computer vision] ──► player + ball coordinates (feet)
                                                          │
 tracking data (SportVU 2015-16) ─────────────────────────┤
                                                          ▼
                     [Phase 1: play recognition] ──► after-timeout clips ──► diagrams ──► clusters = playbook
```

**Phase 1 works now** on real NBA tracking data, so the play-recognition side can be built
and checked without fighting video problems. **Phase 2** (YOLO + court homography + tracking)
replaces the tracking data with coordinates pulled from broadcast footage. See [`cv/README.md`](cv/README.md).

## Quick start (Phase 1)

```bash
pip install -r requirements.txt

# ~6 MB per game. Dataset covers Oct 27 2015 – Jan 23 2016 (636 games).
python scripts/download_data.py --team GSW --max-games 12

# Find every after-timeout possession, draw it, group look-alikes
python scripts/decode_team.py --team GSW
#   --only-own-timeouts   only timeouts the team called itself
#   --frontcourt-only     only sideline/baseline out-of-bounds sets
#   --max-feet 12         grouping threshold (smaller = stricter)
```

Output in `out/GSW/`:
- `plays/*.png`: one diagram per possession (numbered circles = where each player stood at the inbound, grey = defense, dashed = ball)
- `possessions.csv`: game, quarter, clock, who called the timeout, late & close flag, outcome
- `playbook.md`: diagrams grouped by similarity, biggest groups first

First run on 12 Warriors games found 43 after-timeout possessions (13 frontcourt inbounds,
2 late & close).

## How it works

| File | Does |
|---|---|
| `playbook/sportvu.py` | Loads the raw SportVU logs (25 Hz, 94×50 ft court) into one de-duplicated timeline |
| `playbook/pbp.py` | Play-by-play: timeouts, who called them, score margin, how the next possession ended |
| `playbook/possessions.py` | Cuts the clip after each timeout: from the inbound (clock restarts) to the shot release / turnover, flipped so the offense always attacks right |
| `playbook/plot.py` | Half-court whiteboard diagram |
| `playbook/cluster.py` | Play similarity: match players between two plays (Hungarian algorithm), try the mirror image, average distance in feet → hierarchical clustering |

## What I learned about the data

- The logs usually **drop the dead time** around a timeout, and sometimes the first 5–9 seconds
  after the inbound too. Those possessions are skipped (the set's start is missing), so roughly
  a third to half of timeouts give usable clips.
- Play-by-play clocks are whole seconds and shots are logged when they land, so the clip end
  is found from the ball going up (release), not the clock alone.
- Clean frontcourt inbounds (SLOB/BLOB) make the clearest diagrams. Backcourt inbounds and
  long possessions turn into spaghetti; the first action matters most.

## Roadmap

**Phase 1: tracking data → plays**
- [x] Load SportVU + play-by-play, find after-timeout possessions
- [x] Late & close flag, who called the timeout, frontcourt vs backcourt inbound
- [x] Whiteboard diagrams
- [x] First-pass similarity + clustering
- [ ] Run a full team (40+ games), tune the grouping threshold by eye
- [ ] Detect actions: on-ball screens, off-ball screens, handoffs, cuts (players within ~4 ft, then separating)
- [ ] Describe a play as a sequence of actions ("Horns → flare screen for 3") and cluster on that instead of raw paths
- [ ] Hand-label 50–100 plays with set names → train a classifier
- [ ] Animated replay (HTML/canvas) of a possession

**Phase 2: broadcast video → coordinates** (plan in [`cv/README.md`](cv/README.md))
- [ ] Court keypoints + homography on one frame
- [ ] YOLO player/ball detection + ByteTrack on a short clip
- [ ] Team colors, jersey numbers → roster
- [ ] Feed video-derived coordinates into Phase 1

## Data sources

- Tracking: [linouk23/NBA-Player-Movements](https://github.com/linouk23/NBA-Player-Movements) (SportVU, 2015-16 half season)
- Play-by-play: [sealneaward/nba-movement-data](https://github.com/sealneaward/nba-movement-data) (`data/events/<game_id>.csv`)
- Current seasons: [`nba_api`](https://github.com/swar/nba_api) for play-by-play (no public tracking)
