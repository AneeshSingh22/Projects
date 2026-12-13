"""Draw a possession as a coach's-whiteboard style half-court diagram."""
from __future__ import annotations

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Arc, Circle, Rectangle

from dataclasses import replace

import numpy as np

from .possessions import Possession

BASKET_X, BASKET_Y = 88.75, 25.0
OFF_COLORS = ["#e4572e", "#29a3a3", "#f3a712", "#6a4c93", "#3d9970"]


def draw_half_court(ax, color="#444", lw=1.5):
    ax.set_xlim(44, 95)
    ax.set_ylim(-1, 51)
    ax.set_aspect("equal")
    ax.axis("off")
    kw = dict(fill=False, ec=color, lw=lw)
    ax.add_patch(Rectangle((47, 0), 47, 50, **kw))                           # half court
    ax.add_patch(Rectangle((75, 17), 19, 16, **kw))                          # lane
    ax.add_patch(Circle((75, 25), 6, **kw))                                  # free-throw circle
    ax.add_patch(Circle((BASKET_X, BASKET_Y), 0.75, **kw))                   # rim
    ax.plot([90, 90], [22, 28], color=color, lw=lw)                          # backboard
    ax.add_patch(Arc((BASKET_X, BASKET_Y), 8, 8, theta1=90, theta2=270, ec=color, lw=lw))  # restricted
    ax.plot([80.2, 94], [3, 3], color=color, lw=lw)                          # corner threes
    ax.plot([80.2, 94], [47, 47], color=color, lw=lw)
    ax.add_patch(Arc((BASKET_X, BASKET_Y), 47.5, 47.5, theta1=112, theta2=248, ec=color, lw=lw))
    ax.add_patch(Arc((47, 25), 12, 12, theta1=270, theta2=90, ec=color, lw=lw))  # center circle


DIAGRAM_SECONDS = 10.0  # static diagrams show the first 10 s of the set (the drawn-up part)


def draw_possession(pos: Possession, path=None, names: dict[int, str] | None = None, title: str | None = None):
    pos = pos.analysis()
    e = int(np.sum(pos.t <= pos.set_t + DIAGRAM_SECONDS))
    pos = replace(pos, t=pos.t[:e], off_xy=pos.off_xy[:e], def_xy=pos.def_xy[:e], ball_xy=pos.ball_xy[:e],
                  ball_z=pos.ball_z[:e], end_i=e)
    fig = plt.figure(figsize=(6.6, 6.6))
    ax = fig.add_axes([0.02, 0.07, 0.96, 0.85])
    draw_half_court(ax)

    a = pos.set_i  # the set starts here: frontcourt inbound, or ball crossing half court

    # Defense: faint grey paths. Ball: dashed black.
    for k in range(5):
        ax.plot(pos.def_xy[a:, k, 0], pos.def_xy[a:, k, 1], color="#bbb", lw=1, alpha=0.7)
    ax.plot(pos.ball_xy[a:, 0], pos.ball_xy[a:, 1], "k--", lw=1, alpha=0.6, label="ball")

    # Offense: coloured paths, start marker = numbered circle, end = arrow head.
    for k in range(5):
        xy = pos.off_xy[a:, k]
        c = OFF_COLORS[k]
        ax.plot(xy[:, 0], xy[:, 1], color=c, lw=2.2)
        if len(xy) > 5:
            ax.annotate("", xy=xy[-1], xytext=xy[-5], arrowprops=dict(arrowstyle="-|>", color=c, lw=2))
        s = xy[0]
        ax.scatter(*s, s=260, color=c, zorder=5, ec="white", lw=1.5)
        ax.text(*s, str(k + 1), ha="center", va="center", color="white", fontsize=10, weight="bold",
                zorder=6, clip_on=True)
        nm = (names or pos.names or {}).get(int(pos.off_ids[k]), "")
        if nm:
            ax.text(s[0], s[1] - 2.6, nm.split(" ")[-1], ha="center", fontsize=7, color=c, clip_on=True)

    fig.suptitle(title or pos.label, fontsize=10, y=0.97)
    if pos.outcome:
        fig.text(0.5, 0.03, pos.outcome[:100], ha="center", fontsize=8, color="#555")
    if path:
        fig.savefig(path, dpi=110)
        plt.close(fig)
    return fig
