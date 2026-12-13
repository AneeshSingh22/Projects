"""Group possessions that look like the same set play.

Two possessions are compared by:
  1. resampling each offensive player's path to the same number of steps,
  2. matching players between the two possessions with the Hungarian algorithm
     (player "1" in one play might be player "4" in the other),
  3. also trying the play mirrored left/right (teams run sets to both sides),
and taking the smallest mean distance in feet. Average-linkage hierarchical
clustering on that distance matrix gives candidate "plays".
"""
from __future__ import annotations

import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.optimize import linear_sum_assignment
from scipy.spatial.distance import squareform

from .possessions import Possession
from .sportvu import COURT_WIDTH


def resample(pos: Possession, seconds: float = 4.0, steps: int = 24, before: float = 1.0) -> np.ndarray:
    """(steps, 6, 2): 5 offensive players + ball from `before` s before the set starts to
    `seconds` after it. The first few seconds after a timeout are where the drawn-up
    action lives; after that it usually turns into free-flowing basketball."""
    pos = pos.analysis()
    t = pos.t
    t0 = pos.set_t
    grid = np.linspace(max(t0 - before, 0.0), min(t0 + seconds, t[-1]), steps)
    traj = np.concatenate([pos.off_xy, pos.ball_xy[:, None, :]], axis=1)
    out = np.empty((steps, 6, 2))
    for k in range(6):
        for d in range(2):
            col = traj[:, k, d]
            ok = ~np.isnan(col)
            out[:, k, d] = np.interp(grid, t[ok], col[ok]) if ok.sum() >= 2 else np.nan
    return out


def _dist(a: np.ndarray, b: np.ndarray, ball_weight: float = 0.5) -> float:
    pa, pb = a[:, :5], b[:, :5]
    # cost[i, j] = mean distance between player i in A and player j in B over time
    cost = np.nanmean(np.linalg.norm(pa[:, :, None, :] - pb[:, None, :, :], axis=-1), axis=0)
    r, c = linear_sum_assignment(cost)
    ball = np.nanmean(np.linalg.norm(a[:, 5] - b[:, 5], axis=-1))
    return float((cost[r, c].mean() + ball_weight * ball) / (1 + ball_weight))


def distance(a: np.ndarray, b: np.ndarray) -> float:
    b_mirror = b.copy()
    b_mirror[..., 1] = COURT_WIDTH - b_mirror[..., 1]
    return min(_dist(a, b), _dist(a, b_mirror))


def distance_matrix(trajs: list[np.ndarray], kinds: list[str] | None = None,
                    kind_penalty: float = 10.0) -> np.ndarray:
    """Pairwise play distance in feet. `kinds` (e.g. SLOB / BLOB / backcourt) adds a
    penalty when two plays start differently, so a baseline out-of-bounds set never
    lands in the same group as a play brought up the floor."""
    n = len(trajs)
    D = np.zeros((n, n))
    for i in range(n):
        for j in range(i + 1, n):
            d = distance(trajs[i], trajs[j])
            if kinds is not None and kinds[i] != kinds[j]:
                d += kind_penalty
            D[i, j] = D[j, i] = d
    return D


def cluster(D: np.ndarray, max_feet: float = 8.0) -> np.ndarray:
    """Cluster labels (1..k). Possessions whose average spacing differs by less than
    ~`max_feet` feet end up together. Tune this by eye with the diagrams."""
    if len(D) < 2:
        return np.ones(len(D), dtype=int)
    Z = linkage(squareform(D, checks=False), method="average")
    return fcluster(Z, t=max_feet, criterion="distance")
