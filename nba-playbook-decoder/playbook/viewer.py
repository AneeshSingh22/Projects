"""Write a single self-contained playbook.html: scouting summary + animated replays.

Open the file in any browser (no server needed). Everything (data, code, styles)
is inside the one file.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import numpy as np

from .possessions import Possession

STEP = 2  # keep every 2nd frame (12.5 fps) to keep the file small
ACTION_KINDS = {"handoff", "pick-and-roll", "pick-and-pop", "ball screen", "down screen", "back screen",
                "flare screen", "stagger screen", "cut", "drive"}


def _r(a) -> list:
    a = np.round(np.asarray(a, dtype=float), 1)
    return np.where(np.isnan(a), None, a).tolist()


def play_record(i: int, pos: Possession, desc: dict, group: int) -> dict:
    s = slice(0, len(pos.t), STEP)
    short = [n.split(" ")[-1] for n in desc["names"]]
    return dict(
        id=i, group=int(group), family=desc["family"], label=pos.label, date=pos.date, opp=pos.defense,
        period=pos.period, clock=pos.clock_s, caller=pos.caller, late_close=pos.late_close,
        inbound=desc["inbound"], formation=desc["formation"], summary=desc["summary"],
        finish=desc["finish"], style=desc["style"], end_type=pos.end_type, points=pos.points,
        finisher=pos.finisher, three=pos.three, outcome=pos.outcome, names=short,
        t=_r(pos.t[s]), off=_r(pos.off_xy[s]), dfn=_r(pos.def_xy[s]), ball=_r(pos.ball_xy[s]),
        bz=_r(pos.ball_z[s]), t_inbound=round(pos.inbound_t, 2), t_set=round(pos.set_t, 2),
        actions=[dict(t=round(float(a.t), 2), kind=a.kind, a=a.a, b=a.b, text=a.text(short))
                 for a in desc["actions"]] + ([_finish_event(pos, desc)] if desc["finish"] else []),
        t_end=round(float(pos.t[max(pos.end_i - 1, 0)]), 2),
        t_shot=round(float(pos.t[pos.shot_i]), 2) if pos.shot_i >= 0 else None,
        finisher_k=int(np.where(pos.off_ids == pos.finisher_id)[0][0]) if pos.finisher_id in pos.off_ids else -1,
    )


def _finish_event(pos: Possession, desc: dict) -> dict:
    """The end of the play as one more entry in the action list (the shot, turnover or foul)."""
    k = int(np.where(pos.off_ids == pos.finisher_id)[0][0]) if pos.finisher_id in pos.off_ids else -1
    t = pos.t[pos.shot_i] if pos.shot_i >= 0 else pos.t[max(pos.end_i - 1, 0)]
    kind = "shot" if pos.end_type in ("made", "miss") else pos.end_type
    text = desc["finish"] + (f" ({desc['style']})" if desc["style"] else "")
    return dict(t=round(float(t), 2), kind=kind, a=k, b=-1, text=text)


def summary_stats(plays: list[dict]) -> dict:
    n = len(plays)
    shots = [p for p in plays if p["end_type"] in ("made", "miss")]
    made = [p for p in shots if p["end_type"] == "made"]
    by_finisher: dict[str, list[int]] = {}
    for p in plays:
        if p["finisher"]:
            by_finisher.setdefault(p["finisher"], []).append(p["points"])
    by_inbound: dict[str, list[int]] = {}
    for p in plays:
        by_inbound.setdefault(p["inbound"], []).append(p["points"])
    fam: dict[str, list[dict]] = {}
    for p in plays:
        fam.setdefault(p["family"], []).append(p)
    families = []
    for k, ps in sorted(fam.items(), key=lambda kv: -len(kv[1])):
        top = Counter(p["finisher"] for p in ps if p["finisher"]).most_common(1)
        families.append([k, len(ps), round(sum(p["points"] for p in ps) / len(ps), 2), top[0][0] if top else ""])
    kinds = Counter(a["kind"] for p in plays for a in p["actions"] if a["kind"] in ACTION_KINDS)
    return dict(
        n=n, ppp=round(sum(p["points"] for p in plays) / n, 2) if n else 0,
        fg=round(100 * len(made) / len(shots)) if shots else 0,
        three_rate=round(100 * sum(p["three"] for p in shots) / len(shots)) if shots else 0,
        tov=sum(p["end_type"] == "turnover" for p in plays),
        late_close=sum(p["late_close"] for p in plays),
        finishers=sorted(([k, len(v), sum(v)] for k, v in by_finisher.items()), key=lambda r: -r[1])[:10],
        inbound=sorted(([k, len(v), round(sum(v) / len(v), 2)] for k, v in by_inbound.items()), key=lambda r: -r[1]),
        families=families[:12],
        actions=[[k, c, round(100 * sum(any(a["kind"] == k for a in p["actions"]) for p in plays) / n)]
                 for k, c in kinds.most_common(10)],
    )


def write_html(path: Path, team: str, plays: list[dict], n_games: int, season: str = "2015-16",
               title: str | None = None) -> None:
    title = title or f"{team} after-timeout playbook"
    data = dict(team=team, season=season, games=n_games, plays=plays, stats=summary_stats(plays), title=title)
    html = TEMPLATE.replace("__DATA__", json.dumps(data, separators=(",", ":"), ensure_ascii=False))
    html = html.replace("__TITLE__", title)
    Path(path).write_text(html, encoding="utf-8")


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root { --bg:#f6f4ef; --card:#fff; --ink:#1d1d1f; --mute:#6b6b70; --line:#e4e0d6;
          --good:#1f8a4c; --bad:#c0392b; --accent:#e4572e; }
  * { box-sizing:border-box; }
  body { margin:0; font:15px/1.45 -apple-system, "Segoe UI", Roboto, sans-serif; background:var(--bg); color:var(--ink); }
  header { padding:28px 32px 8px; }
  h1 { margin:0; font-size:26px; letter-spacing:-.01em; }
  .sub { color:var(--mute); margin-top:4px; }
  main { padding:8px 32px 60px; max-width:1400px; }
  .grid { display:grid; gap:14px; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); margin:16px 0; }
  .kpi { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }
  .kpi b { display:block; font-size:26px; font-variant-numeric:tabular-nums; }
  .kpi span { color:var(--mute); font-size:13px; }
  .tables { display:grid; gap:14px; grid-template-columns:repeat(auto-fit,minmax(300px,1fr)); }
  .box { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }
  .box h3 { margin:0 0 8px; font-size:14px; text-transform:uppercase; letter-spacing:.05em; color:var(--mute); }
  table { width:100%; border-collapse:collapse; font-variant-numeric:tabular-nums; }
  td, th { padding:5px 4px; border-bottom:1px solid var(--line); text-align:left; font-size:14px; }
  th { color:var(--mute); font-weight:500; }
  td.n, th.n { text-align:right; }
  .filters { display:flex; flex-wrap:wrap; gap:8px; margin:26px 0 10px; align-items:center; }
  .filters button { border:1px solid var(--line); background:var(--card); border-radius:999px; padding:6px 12px; cursor:pointer; font:inherit; font-size:13px; }
  .filters button.on { background:var(--ink); color:#fff; border-color:var(--ink); }
  h2 { font-size:18px; margin:26px 0 4px; }
  .gmeta { color:var(--mute); font-size:13px; margin-bottom:10px; }
  .plays { display:grid; gap:14px; grid-template-columns:repeat(auto-fill,minmax(420px,1fr)); }
  .play { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px; }
  .play .top { display:flex; justify-content:space-between; gap:8px; font-size:13px; color:var(--mute); }
  .badge { font-weight:600; border-radius:6px; padding:1px 7px; font-size:12px; }
  .made { background:#e5f4ea; color:var(--good); } .miss, .turnover { background:#fbe9e7; color:var(--bad); }
  .fouled, .free { background:#fff4dc; color:#9a6b00; }
  .lc { background:#efe7ff; color:#5b3fb5; }
  canvas { width:100%; display:block; margin:8px 0 6px; border-radius:8px; background:#efe2c8; cursor:pointer; }
  .ctrl { display:flex; gap:8px; align-items:center; font-size:13px; }
  .ctrl button { border:1px solid var(--line); background:#fff; border-radius:6px; padding:3px 10px; cursor:pointer; font:inherit; }
  .ctrl input[type=range] { flex:1; }
  .summary { font-size:13px; margin-top:6px; }
  .acts { margin:6px 0 0; padding:0; list-style:none; font-size:13px; color:var(--mute); }
  .acts li.now { color:var(--ink); font-weight:600; }
  .acts li::before { content:attr(data-t); display:inline-block; width:44px; color:#aaa; font-variant-numeric:tabular-nums; }
  .note { color:var(--mute); font-size:13px; max-width:900px; }
</style></head>
<body>
<header>
  <h1 id="title"></h1>
  <div class="sub" id="sub"></div>
</header>
<main>
  <div class="grid" id="kpis"></div>
  <div class="tables">
    <div class="box"><h3>Who finishes the play</h3><table id="fin"></table></div>
    <div class="box"><h3>How the play starts</h3><table id="inb"></table></div>
    <div class="box"><h3>Most common actions</h3><table id="act"></table></div>
  </div>
  <div class="tables" style="margin-top:14px">
    <div class="box"><h3>Play types (how it starts + first action)</h3><table id="fam"></table></div>
  </div>
  <p class="note">Play type = how the possession starts + the first real action (screen, handoff, drive).
  "Similar paths" groups plays whose five players move the same way (mirror images count as the same).
  Actions are detected automatically from the tracking data, so expect some misses. Click any court to watch the play.</p>
  <div class="filters" id="filters"></div>
  <div id="groups"></div>
</main>
<script>
const D = __DATA__;
const COLORS = ["#e4572e","#29a3a3","#f3a712","#6a4c93","#3d9970"];
const KIND_LABEL = {made:"made",miss:"miss",turnover:"turnover","free throws":"free throws",fouled:"fouled",unknown:"?"};
const $ = s => document.querySelector(s);
const fmtClock = s => `${Math.floor(s/60)}:${String(Math.floor(s%60)).padStart(2,"0")}`;

$("#title").textContent = D.title;
$("#sub").textContent = D.season.startsWith("Video") ? `${D.season} · tracked from broadcast video`
  : `${D.season} season · ${D.games} games of tracking data · ${D.plays.length} possessions right after a timeout`;

const S = D.stats;
$("#kpis").innerHTML = [
  [S.n, "after-timeout plays"], [S.ppp, "points per play"], [S.fg + "%", "FG% on shots"],
  [S.three_rate + "%", "of shots are 3s"], [S.tov, "turnovers"], [S.late_close, "late & close"],
].map(([v,l]) => `<div class="kpi"><b>${v}</b><span>${l}</span></div>`).join("");
$("#fin").innerHTML = "<tr><th>Player</th><th class=n>Plays</th><th class=n>Pts</th><th class=n>Pts/play</th></tr>" +
  S.finishers.map(([n,c,p]) => `<tr><td>${n}</td><td class=n>${c}</td><td class=n>${p}</td><td class=n>${(p/c).toFixed(2)}</td></tr>`).join("");
$("#inb").innerHTML = "<tr><th>Start</th><th class=n>Plays</th><th class=n>Pts/play</th></tr>" +
  S.inbound.map(([k,c,p]) => `<tr><td>${{SLOB:"Sideline out of bounds",BLOB:"Baseline out of bounds",backcourt:"Brought up the floor",frontcourt:"Frontcourt inbound","half court":"Half court (video)"}[k]||k}</td><td class=n>${c}</td><td class=n>${p}</td></tr>`).join("");
$("#act").innerHTML = "<tr><th>Action</th><th class=n>Seen</th><th class=n>% of plays</th></tr>" +
  S.actions.map(([k,c,p]) => `<tr><td>${k}</td><td class=n>${c}</td><td class=n>${p}%</td></tr>`).join("");

$("#fam").innerHTML = "<tr><th>Play type</th><th class=n>Plays</th><th class=n>Pts/play</th><th>Usually finished by</th></tr>" +
  S.families.map(([k,c,p,f]) => `<tr><td>${k}</td><td class=n>${c}</td><td class=n>${p}</td><td>${f}</td></tr>`).join("");

// ---- grouping mode ----
let mode = "family";
const pathGroups = {}; for (const p of D.plays) (pathGroups[p.group] ||= []).push(p.id);

// ---- filters ----
const FILTERS = [["all","All plays"],["late","Late & close"],["own","Own timeouts"],["SLOB","Sideline OB"],["BLOB","Baseline OB"],["backcourt","Brought up"],["scored","Scored"]];
let filter = "all";
$("#filters").innerHTML = '<span style="color:var(--mute);font-size:13px">Group by</span>' +
  '<button data-m="family" class="on">Play type</button><button data-m="path">Similar paths</button>' +
  '<span style="width:16px"></span><span style="color:var(--mute);font-size:13px">Show</span>' +
  FILTERS.map(([k,l]) => `<button data-f="${k}" class="${k==="all"?"on":""}">${l}</button>`).join("");
$("#filters").addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.m) { mode = b.dataset.m; document.querySelectorAll("#filters button[data-m]").forEach(x => x.classList.toggle("on", x === b)); }
  else { filter = b.dataset.f; document.querySelectorAll("#filters button[data-f]").forEach(x => x.classList.toggle("on", x === b)); }
  render();
});
const keep = p => filter==="all" || (filter==="late" && p.late_close) || (filter==="own" && p.caller===D.team)
  || (filter==="scored" && p.points>0) || p.inbound===filter;

// ---- court drawing ----
function view(p) {
  // Show from just left of half court, or more if the play starts in the backcourt.
  let minx = 44;
  for (const f of p.off) for (const q of f) if (q[0] !== null) minx = Math.min(minx, q[0] - 3);
  minx = Math.max(0, Math.floor(minx));
  return {x0:minx, x1:95, y0:-1.5, y1:51.5};
}
function drawCourt(ctx, sx, sy) {
  ctx.strokeStyle = "#8a7454"; ctx.lineWidth = 1.5;
  const L = (x1,y1,x2,y2) => { ctx.beginPath(); ctx.moveTo(sx(x1),sy(y1)); ctx.lineTo(sx(x2),sy(y2)); ctx.stroke(); };
  const C = (x,y,r,a0=0,a1=2*Math.PI) => { ctx.beginPath(); ctx.arc(sx(x),sy(y),Math.abs(sx(x+r)-sx(x)),a0,a1); ctx.stroke(); };
  ctx.strokeRect(sx(0), sy(0), sx(94)-sx(0), sy(50)-sy(0));
  L(47,0,47,50); C(47,25,6);
  for (const [bx,dir] of [[88.75,1],[5.25,-1]]) {
    const base = dir>0 ? 94 : 0, ft = dir>0 ? 75 : 19;
    ctx.strokeRect(Math.min(sx(base),sx(ft)), sy(17), Math.abs(sx(base)-sx(ft)), sy(33)-sy(17));
    C(ft,25,6); C(bx,25,0.75);
    const cx = dir>0 ? 80.2 : 13.8; L(cx,3,base,3); L(cx,47,base,47);
    const a = Math.acos(22/23.75);
    if (dir>0) C(bx,25,23.75,Math.PI-(Math.PI/2-a)-Math.PI/2+Math.PI/2- (Math.PI/2 - a), Math.PI+(Math.PI/2-a));
    else C(bx,25,23.75,-(Math.PI/2-a),(Math.PI/2-a));
    L(dir>0?90:4,22,dir>0?90:4,28);
  }
}

function makePlayer(card, p) {
  const cv = card.querySelector("canvas"), ctx = cv.getContext("2d");
  const V = view(p);
  const W = 640, H = Math.round(W * (V.y1-V.y0)/(V.x1-V.x0));
  const dpr = window.devicePixelRatio || 1;
  cv.width = W*dpr; cv.height = H*dpr; ctx.scale(dpr,dpr);
  const sx = x => (x - V.x0) / (V.x1 - V.x0) * W, sy = y => (y - V.y0) / (V.y1 - V.y0) * H;
  const slider = card.querySelector("input"), btn = card.querySelector("button.pp"), speedSel = card.querySelector("select");
  const lis = [...card.querySelectorAll(".acts li")];
  const N = p.t.length; let f = 0, playing = false, last = 0, acc = 0;
  // When to show the result: when the ball gets to the rim (shots) or at the end of the play.
  let tResult = p.t_end;
  if (p.t_shot !== null) {
    let best = 1e9; tResult = p.t[N - 1];
    for (let j = 0; j < N; j++) { if (p.t[j] < p.t_shot) continue; const q = p.ball[j]; if (q[0]===null) continue;
      const d = Math.hypot(q[0] - 88.75, q[1] - 25); if (d < best) { best = d; tResult = p.t[j]; } }
  }
  const resultAt = now => now >= tResult ? tResult : null;
  const who = p.finisher ? p.finisher.split(" ").pop() : "";
  const resultText = () => ({made: `✓ ${p.three ? "3" : "2"} pts · ${who}`, miss: `✗ Missed ${p.three ? "3" : "2"} · ${who}`,
    turnover: `Turnover · ${who}`, "free throws": `Fouled · ${who} ${p.points}/FT`, fouled: "Fouled"}[p.end_type] || p.end_type);
  slider.max = N - 1;

  function frame(i) {
    ctx.clearRect(0,0,W,H);
    drawCourt(ctx, sx, sy);
    const now = p.t[i];
    // trails
    for (let k=0;k<5;k++) {
      ctx.strokeStyle = COLORS[k]; ctx.lineWidth = 2.5; ctx.globalAlpha = .55; ctx.beginPath();
      let started = false;
      for (let j=0;j<=i;j++) { const q = p.off[j][k]; if (q[0]===null) { started = false; continue; }
        if (!started) { ctx.moveTo(sx(q[0]),sy(q[1])); started = true; } else ctx.lineTo(sx(q[0]),sy(q[1])); }
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
    // active action highlight (screens: ring around screener and user)
    const act = p.actions.filter(a => a.t <= now && now - a.t < 1.2).pop();
    if (act) for (const who of [act.a, act.b]) if (who >= 0) {
      const q = p.off[i][who]; if (q[0]===null) continue;
      ctx.strokeStyle = "#111"; ctx.lineWidth = 2; ctx.setLineDash([4,3]);
      ctx.beginPath(); ctx.arc(sx(q[0]),sy(q[1]),16,0,2*Math.PI); ctx.stroke(); ctx.setLineDash([]);
    }
    // defense
    for (const q of p.dfn[i]) { if (q[0]===null) continue;
      ctx.fillStyle = "#fff"; ctx.strokeStyle = "#555"; ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.arc(sx(q[0]),sy(q[1]),7,0,2*Math.PI); ctx.fill(); ctx.stroke(); }
    // offense
    ctx.font = "600 12px system-ui"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    for (let k=0;k<5;k++) { const q = p.off[i][k]; if (q[0]===null) continue;
      ctx.fillStyle = COLORS[k]; ctx.beginPath(); ctx.arc(sx(q[0]),sy(q[1]),10,0,2*Math.PI); ctx.fill();
      ctx.fillStyle = "#fff"; ctx.fillText(k+1, sx(q[0]), sy(q[1])+.5);
      ctx.fillStyle = "#2b2b2b"; ctx.font = "11px system-ui"; ctx.fillText(p.names[k], sx(q[0]), sy(q[1])+19); ctx.font = "600 12px system-ui"; }
    // shot: ball flight trail from the release, rim flash and result banner
    if (p.t_shot !== null && now >= p.t_shot) {
      const s0 = p.t.findIndex(t => t >= p.t_shot);
      ctx.strokeStyle = "#d35400"; ctx.lineWidth = 2; ctx.setLineDash([5,4]); ctx.beginPath();
      let st = false;
      for (let j=s0;j<=i;j++) { const q = p.ball[j]; if (q[0]===null) continue;
        if (!st) { ctx.moveTo(sx(q[0]),sy(q[1])); st = true; } else ctx.lineTo(sx(q[0]),sy(q[1])); }
      ctx.stroke(); ctx.setLineDash([]);
    }
    const res = resultAt(now);
    if (res && p.end_type === "made") {
      const age = now - res; ctx.strokeStyle = `rgba(31,138,76,${Math.max(0, 1 - age)})`; ctx.lineWidth = 4;
      ctx.beginPath(); ctx.arc(sx(88.75), sy(25), 10 + age * 30, 0, 2*Math.PI); ctx.stroke();
    }
    // ball (bigger when higher)
    const b = p.ball[i]; if (b[0]!==null) {
      const z = p.bz[i] || 0; ctx.fillStyle = "#d35400"; ctx.strokeStyle = "#5a2500";
      ctx.beginPath(); ctx.arc(sx(b[0]),sy(b[1]),4 + Math.min(z,15)*0.35,0,2*Math.PI); ctx.fill(); ctx.stroke(); }
    // clock / phase
    const phase = now < p.t_inbound ? "setting up" : (now < p.t_set ? "bringing it up"
      : (p.t_shot !== null && now >= p.t_shot ? "shot" : (now > p.t_end ? "after the play" : "play")));
    ctx.fillStyle = "rgba(255,255,255,.85)"; ctx.fillRect(8,8,230,24);
    ctx.fillStyle = "#222"; ctx.textAlign = "left"; ctx.font = "12px system-ui";
    ctx.fillText(`${(now - p.t_inbound >= 0 ? "+" : "") + (now - p.t_inbound).toFixed(1)}s from inbound · ${phase}`, 14, 20);
    if (act && !res) { ctx.fillStyle = "rgba(17,17,17,.85)"; const w = ctx.measureText(act.text).width + 20;
      ctx.fillRect(W - w - 8, 8, w, 24); ctx.fillStyle = "#fff"; ctx.fillText(act.text, W - w + 2, 20); }
    if (res) {
      const good = p.points > 0, txt = resultText();
      ctx.font = "700 20px system-ui"; const w = ctx.measureText(txt).width + 36;
      ctx.fillStyle = good ? "rgba(31,138,76,.92)" : "rgba(192,57,43,.92)";
      ctx.fillRect((W - w) / 2, H - 52, w, 38); ctx.fillStyle = "#fff"; ctx.textAlign = "center";
      ctx.fillText(txt, W / 2, H - 32); ctx.textAlign = "left"; ctx.font = "12px system-ui";
    }
    lis.forEach((li, j) => li.classList.toggle("now", p.actions[j] === act));
    slider.value = i;
  }
  function tick(ts) {
    if (!playing) return;
    const speed = +speedSel.value;
    if (last) acc += (ts - last) / 1000 * speed; last = ts;
    while (f < N - 1 && p.t[f+1] - p.t[0] <= p.t[f] - p.t[0] + acc) { acc -= (p.t[f+1] - p.t[f]); f++; }
    frame(f);
    if (f >= N - 1) { playing = false; btn.textContent = "Replay"; return; }
    requestAnimationFrame(tick);
  }
  function play() { if (f >= N - 1) f = 0; playing = true; last = 0; acc = 0; btn.textContent = "Pause"; requestAnimationFrame(tick); }
  function pause() { playing = false; btn.textContent = "Play"; }
  btn.onclick = () => playing ? pause() : play();
  cv.onclick = () => playing ? pause() : play();
  slider.oninput = () => { pause(); f = +slider.value; frame(f); };
  // first view: where everyone stands when the set starts, with full paths faint
  f = p.t.findIndex(t => t >= p.t_set); if (f < 0) f = 0; frame(f);
}

function card(p) {
  const res = `<span class="badge ${p.end_type.split(" ")[0]}">${p.points ? "+" + p.points + " " : ""}${KIND_LABEL[p.end_type]||p.end_type}</span>`;
  const el = document.createElement("div"); el.className = "play";
  el.innerHTML = `
    <div class="top"><span>${p.period === 0 ? `${p.outcome} · tracked from video` : `#${p.id} · ${p.date} vs ${p.opp} · Q${p.period > 4 ? "OT" + (p.period-4) : p.period} ${fmtClock(p.clock)}
      ${p.caller ? "· " + p.caller + " timeout" : "· TV timeout"}`}</span>
      <span>${p.late_close ? '<span class="badge lc">late & close</span> ' : ""}${res}</span></div>
    <canvas></canvas>
    <div class="ctrl"><button class="pp">Play</button><input type="range" min="0" value="0">
      <select><option value="0.5">0.5×</option><option value="1" selected>1×</option><option value="2">2×</option></select></div>
    <div class="summary">${p.summary}</div>
    ${pathGroups[p.group].length > 1 ? `<div class="gmeta" style="margin:4px 0 0">Similar paths: ${pathGroups[p.group].filter(i => i !== p.id).map(i => "#" + i).join(", ")}</div>` : ""}
    <ul class="acts">${p.actions.map(a => `<li data-t="${(a.t - p.t_inbound).toFixed(1)}s"${["shot","turnover","free throws","fouled"].includes(a.kind) ? ' style="font-weight:600"' : ""}>${a.text}</li>`).join("")}</ul>`;
  return el;
}

const observer = new IntersectionObserver(entries => {
  for (const e of entries) if (e.isIntersecting && !e.target._ready) {
    e.target._ready = true; makePlayer(e.target, e.target._play); observer.unobserve(e.target);
  }
}, {rootMargin: "300px"});

function render() {
  const root = $("#groups"); root.innerHTML = "";
  const groups = {};
  for (const p of D.plays) if (keep(p)) (groups[mode === "family" ? p.family : p.group] ||= []).push(p);
  const order = Object.entries(groups).sort((a,b) => b[1].length - a[1].length);
  let n = 0;
  for (const [g, ps] of order) {
    const pts = ps.reduce((s,p) => s + p.points, 0);
    const kinds = {}; for (const p of ps) for (const a of p.actions) if (!a.kind.includes("pass") && !["shot","turnover","free throws","fouled"].includes(a.kind)) kinds[a.kind] = (kinds[a.kind]||0) + 1;
    const top = Object.entries(kinds).sort((a,b) => b[1]-a[1]).slice(0,3).map(([k]) => k).join(", ");
    const sec = document.createElement("section");
    const fin = {}; for (const p of ps) if (p.finisher) fin[p.finisher] = (fin[p.finisher]||0) + 1;
    const finTxt = Object.entries(fin).sort((a,b) => b[1]-a[1]).slice(0,3).map(([k,c]) => `${k.split(" ").pop()} ${c}`).join(", ");
    const title = mode === "family" ? g : (ps.length > 1 ? "Similar paths " + (++n) : "One-off play");
    sec.innerHTML = `<h2>${title} <span style="font-weight:400;color:var(--mute)">· ${ps.length} play${ps.length>1?"s":""}</span></h2>
      <div class="gmeta">${(pts/ps.length).toFixed(2)} points per play${finTxt ? " · finished by " + finTxt : ""}${top && mode==="path" ? " · common actions: " + top : ""}</div>`;
    const grid = document.createElement("div"); grid.className = "plays";
    for (const p of ps) { const c = card(p); c._play = p; grid.appendChild(c); observer.observe(c); }
    sec.appendChild(grid); root.appendChild(sec);
  }
}
render();
</script>
</body></html>
"""
