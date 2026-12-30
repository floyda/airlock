#!/usr/bin/env python3
"""Draws the diagrams of the README and docs/how-it-works.md as SVG, one light and one dark file each.

Usage: draw_diagrams.py [output folder, by default docs/img]
Each diagram is data: boxes placed by hand, zones, and arrows with explicit routes and label positions.
problems() is the layout's own check: no label or box overlaps another, and no arrow runs through a box or a label.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

FONT = '-apple-system, "Segoe UI", Helvetica, Arial, sans-serif'
TITLE_PX, TEXT_PX, LINE = 14, 13, 17
# Wide enough for the widest common system font, so a label measured here fits on every screen.
EM = {"bold": 0.60, "normal": 0.56}
MARGIN = 16

THEMES = {
    "light": {"page": "#ffffff", "text": "#1f2328", "muted": "#59636e", "line": "#59636e", "fill": "#f6f8fa",
              "stroke": "#d1d9e0", "accent": "#0969da", "warn": "#9a6700", "tint": 0.06},
    "dark": {"page": "#0d1117", "text": "#f0f6fc", "muted": "#9198a1", "line": "#9198a1", "fill": "#151b23",
             "stroke": "#3d444d", "accent": "#4493f8", "warn": "#d29922", "tint": 0.10},
}


def width_of(text: str, weight: str = "normal", size: int = TEXT_PX) -> float:
    return len(text) * size * EM[weight]


@dataclass
class Box:
    id: str
    x: float
    y: float
    w: float
    h: float
    title: list[str]
    sub: list[str] = field(default_factory=list)
    kind: str = "box"   # box, accent, warn, pill or tests (a cylinder)

    def rect(self) -> tuple[float, float, float, float]:
        return self.x, self.y, self.x + self.w, self.y + self.h


@dataclass
class Zone:
    x: float
    y: float
    w: float
    h: float
    label: str

    def rect(self) -> tuple[float, float, float, float]:
        return self.x, self.y, self.x + self.w, self.y + self.h


@dataclass
class Label:
    x: float
    y: float          # the first line's baseline
    lines: list[str]
    anchor: str = "start"
    on: str = "page"  # what the label sits on: page or zone, for the colour of its halo
    kind: str = "line"

    def rect(self) -> tuple[float, float, float, float]:
        w = max(width_of(line) for line in self.lines)
        left = {"start": self.x, "middle": self.x - w / 2, "end": self.x - w}[self.anchor]
        return left - 3, self.y - TEXT_PX + 1, left + w + 3, self.y + LINE * (len(self.lines) - 1) + 5


@dataclass
class Arrow:
    points: list[tuple[float, float]]
    label: Label | None = None
    both: bool = False
    kind: str = "line"   # line, or warn
    dashed: bool = False


@dataclass
class Diagram:
    name: str
    title: str
    size: tuple[float, float]
    boxes: list[Box]
    arrows: list[Arrow]
    zones: list[Zone] = field(default_factory=list)
    labels: list[Label] = field(default_factory=list)

    def all_labels(self) -> list[Label]:
        return self.labels + [arrow.label for arrow in self.arrows if arrow.label is not None]


# --- the layout's own check ---------------------------------------------------------------------------------

def _overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _shrink(r, by: float = 1.0):
    return r[0] + by, r[1] + by, r[2] - by, r[3] - by


def _crosses(p, q, r) -> bool:
    """Whether the straight segment p-q passes through the inside of the rectangle r. Segments are level or
    upright, or a straight slant, so a fine walk along them is exact enough."""
    steps = max(int(max(abs(q[0] - p[0]), abs(q[1] - p[1]))), 1)
    for i in range(steps + 1):
        x = p[0] + (q[0] - p[0]) * i / steps
        y = p[1] + (q[1] - p[1]) * i / steps
        if r[0] < x < r[2] and r[1] < y < r[3]:
            return True
    return False


def _box_text(box: Box) -> list[tuple[str, str, int]]:
    return [(line, "bold", TITLE_PX) for line in box.title] + [(line, "normal", TEXT_PX) for line in box.sub]


def problems(d: Diagram) -> list[str]:
    found: list[str] = []
    view = (0, 0, d.size[0], d.size[1])
    for box in d.boxes:
        for line, weight, size in _box_text(box):
            room = box.w - (24 if box.kind != "pill" else box.h)
            if width_of(line, weight, size) > room:
                found.append(f"{box.id}: '{line}' does not fit")
        if len(_box_text(box)) * LINE + 12 > box.h:
            found.append(f"{box.id}: its lines do not fit its height")
    for i, a in enumerate(d.boxes):
        for b in d.boxes[i + 1:]:
            if _overlap(_shrink(a.rect(), -8), b.rect()):
                found.append(f"{a.id} and {b.id} are closer than 8")
    labels = d.all_labels()
    for label in labels:
        r = label.rect()
        if not (r[0] >= 0 and r[1] >= 0 and r[2] <= view[2] and r[3] <= view[3]):
            found.append(f"label {label.lines[0]!r} is outside the drawing")
        for box in d.boxes:
            if _overlap(r, box.rect()):
                found.append(f"label {label.lines[0]!r} overlaps {box.id}")
        for zone in d.zones:
            title = (zone.x + 8, zone.y + 4, zone.x + 16 + width_of(zone.label, "bold"), zone.y + 26)
            if _overlap(r, title):
                found.append(f"label {label.lines[0]!r} overlaps the zone title {zone.label!r}")
    for i, a in enumerate(labels):
        for b in labels[i + 1:]:
            if _overlap(a.rect(), b.rect()):
                found.append(f"labels {a.lines[0]!r} and {b.lines[0]!r} overlap")
    for box in d.boxes:
        r = box.rect()
        if not (r[0] >= MARGIN - 1 and r[1] >= MARGIN - 1 and r[2] <= view[2] - MARGIN + 1
                and r[3] <= view[3] - MARGIN + 1):
            found.append(f"{box.id} is outside the margin")
    for n, arrow in enumerate(d.arrows):
        name = arrow.label.lines[0] if arrow.label else f"arrow {n}"
        for p, q in zip(arrow.points, arrow.points[1:]):
            for box in d.boxes:
                if _crosses(p, q, _shrink(box.rect())):
                    found.append(f"{name!r} runs through {box.id}")
            for other in labels:
                if other is not arrow.label and _crosses(p, q, _shrink(other.rect(), 2)):
                    found.append(f"{name!r} runs through the label {other.lines[0]!r}")
            for zone in d.zones:
                title = (zone.x + 8, zone.y + 4, zone.x + 16 + width_of(zone.label, "bold"), zone.y + 26)
                if _crosses(p, q, title):
                    found.append(f"{name!r} runs through the zone title {zone.label!r}")
        for m, other in enumerate(d.arrows):
            if m <= n:
                continue
            for p, q in zip(arrow.points, arrow.points[1:]):
                for s, t in zip(other.points, other.points[1:]):
                    if _segments_cross(p, q, s, t):
                        found.append(f"{name!r} crosses arrow {other.label.lines[0] if other.label else m!r}")
    return found


def _segments_cross(p, q, s, t) -> bool:
    """A proper crossing of two segments; touching at an end (two arrows leaving one point) does not count."""
    def side(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    d1, d2, d3, d4 = side(s, t, p), side(s, t, q), side(p, q, s), side(p, q, t)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and 0 not in (d1, d2, d3, d4)


# --- drawing ----------------------------------------------------------------------------------------------------

def _mix(colour: str, over: str, amount: float) -> str:
    a = [int(colour[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(over[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(y + (x - y) * amount):02x}" for x, y in zip(a, b))


def _n(value: float) -> str:
    return f"{value:g}"


def _text(x: float, y: float, line: str, colour: str, *, weight: str = "normal", size: int = TEXT_PX,
          anchor: str = "middle", halo: str | None = None) -> str:
    attrs = f'x="{_n(x)}" y="{_n(y)}" fill="{colour}" font-size="{size}" text-anchor="{anchor}"'
    if weight == "bold":
        attrs += ' font-weight="600"'
    if halo:
        attrs += f' stroke="{halo}" stroke-width="5" stroke-linejoin="round" paint-order="stroke"'
    return f"  <text {attrs}>{escape(line)}</text>"


def _box(box: Box, t: dict) -> list[str]:
    out: list[str] = []
    stroke, fill = t["stroke"], t["fill"]
    if box.kind in ("accent", "tests"):
        stroke, fill = t["accent"], _mix(t["accent"], t["page"], 0.12)
    elif box.kind == "warn":
        stroke, fill = t["warn"], _mix(t["warn"], t["page"], 0.10)
    x, y, w, h = box.x, box.y, box.w, box.h
    if box.kind == "tests":
        ry = 9
        out.append(f'  <path d="M{_n(x)},{_n(y + ry)} v{_n(h - 2 * ry)} a{_n(w / 2)},{ry} 0 0,0 {_n(w)},0 '
                   f'v{_n(-(h - 2 * ry))}" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>')
        out.append(f'  <ellipse cx="{_n(x + w / 2)}" cy="{_n(y + ry)}" rx="{_n(w / 2)}" ry="{ry}" fill="{fill}" '
                   f'stroke="{stroke}" stroke-width="1.5"/>')
        top = y + 2 * ry
    else:
        radius = h / 2 if box.kind == "pill" else 6
        out.append(f'  <rect x="{_n(x)}" y="{_n(y)}" width="{_n(w)}" height="{_n(h)}" rx="{_n(radius)}" '
                   f'fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>')
        top = y
    lines = _box_text(box)
    block = len(lines) * LINE
    baseline = top + (y + h - top - block) / 2 + LINE - 4
    for line, weight, size in lines:
        colour = t["text"] if weight == "bold" else t["muted"]
        out.append(_text(x + w / 2, baseline, line, colour, weight=weight, size=size))
        baseline += LINE
    return out


def _arrow(arrow: Arrow, t: dict) -> list[str]:
    colour = t["warn"] if arrow.kind == "warn" else t["line"]
    marker = "w" if arrow.kind == "warn" else "a"
    points = " ".join(f"{_n(x)},{_n(y)}" for x, y in arrow.points)
    attrs = f'points="{points}" fill="none" stroke="{colour}" stroke-width="1.5" stroke-linejoin="round"'
    if arrow.dashed:
        attrs += ' stroke-dasharray="5 4"'
    attrs += f' marker-end="url(#{marker})"'
    if arrow.both:
        attrs += f' marker-start="url(#{marker})"'
    return [f"  <polyline {attrs}/>"]


def _label(label: Label, t: dict, halos: dict[str, str]) -> list[str]:
    colour = t["warn"] if label.kind == "warn" else t["text"]
    return [_text(label.x, label.y + LINE * i, line, colour, anchor=label.anchor, halo=halos[label.on])
            for i, line in enumerate(label.lines)]


def render(d: Diagram, theme: str) -> str:
    t = THEMES[theme]
    tint = _mix(t["accent"], t["page"], t["tint"])
    halos = {"page": t["page"], "zone": tint}
    w, h = d.size
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_n(w)} {_n(h)}" width="{_n(w)}" '
           f'height="{_n(h)}" role="img" aria-labelledby="title" font-family=\'{FONT}\'>',
           f'  <title id="title">{escape(d.title)}</title>',
           "  <defs>"]
    for marker, colour in (("a", t["line"]), ("w", t["warn"])):
        out.append(f'    <marker id="{marker}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" '
                   f'markerHeight="8" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" '
                   f'fill="{colour}"/></marker>')
    out.append("  </defs>")
    for zone in d.zones:
        out.append(f'  <rect x="{_n(zone.x)}" y="{_n(zone.y)}" width="{_n(zone.w)}" height="{_n(zone.h)}" rx="10" '
                   f'fill="{tint}" stroke="{t["accent"]}" stroke-width="1.5"/>')
        out.append(_text(zone.x + 12, zone.y + 21, zone.label, t["accent"], weight="bold", anchor="start"))
    for arrow in d.arrows:
        out += _arrow(arrow, t)
    for box in d.boxes:
        out += _box(box, t)
    for label in d.all_labels():
        out += _label(label, t, halos)
    out.append("</svg>")
    return "\n".join(out) + "\n"


# --- the diagrams -----------------------------------------------------------------------------------------------

def overview() -> Diagram:
    sx, sw = 16, 200                    # the sandboxes' column
    ex, ew = 400, 140                   # the engine, a tall box facing all three
    rows = [112, 212, 312]              # the sandboxes' tops
    zx, zy = ex - 16, 72                # the host
    boxes = [
        Box("ticket", ex + ew / 2 - 115, 16, 230, 44, ["Ticket and specification"]),
        Box("worker", sx, rows[0], sw, 60, ["Coding sandbox"], ["a model writes code"]),
        Box("build", sx, rows[1], sw, 60, ["Build sandbox"]),
        Box("test", sx, rows[2], sw, 60, ["Test sandbox"], ["no network"]),
        Box("engine", ex, 112, ew, 260, ["airlock"], kind="accent"),
        Box("tests", ex + 5, 400, ew - 10, 70, ["Hidden tests"], kind="tests"),
        Box("pr", 650, 152, 160, 60, ["Pull request"], ["for review"]),
        Box("back", 650, 272, 160, 60, ["Handed back"], ["to a person"]),
    ]
    mid = (sx + sw + zx) / 2
    arrows = [
        Arrow([(ex + ew / 2, 60), (ex + ew / 2, 112)]),
        Arrow([(sx + sw, rows[0] + 30), (ex, rows[0] + 30)], Label(mid, rows[0] + 3, ["ticket, failures in;", "commits out"], "middle"), both=True),
        Arrow([(sx + sw, rows[1] + 30), (ex, rows[1] + 30)], Label(mid, rows[1] + 3, ["commit in;", "program out"], "middle"), both=True),
        Arrow([(sx + sw, rows[2] + 30), (ex, rows[2] + 30)], Label(mid, rows[2] + 3, ["program in;", "results out"], "middle"), both=True),
        Arrow([(ex + 5, 440), (sx + sw / 2, 440), (sx + sw / 2, rows[2] + 60)],
              Label(mid, 430, ["copied in"], "middle")),
        Arrow([(ex + ew, 182), (650, 182)], Label(595, 173, ["passes"], "middle")),
        Arrow([(ex + ew, 302), (650, 302)], Label(595, 293, ["still failing"], "middle")),
    ]
    zones = [Zone(zx, zy, ew + 32, 414, "Your Mac")]
    return Diagram("overview", "airlock in one picture: the host holds the hidden tests and runs each step; a model "
                   "writes code in one sandbox, the code is built in a second and tested in a third with no network; "
                   "work that passes becomes a pull request, and work that does not is handed back to a person.",
                   (826, 502), boxes, arrows, zones)


def zones() -> Diagram:
    top, bottom = 170, 330              # the engine's foot and the sandboxes' heads: the arrows between them
    upper, lower = top + 44, top + 102  # the first baselines of labels by an arrow going down, and going up
    boxes = [
        Box("github", 280, 16, 160, 44, ["GitHub or GitLab"]),
        Box("engine", 32, 120, 594, 50, ["Engine"]),
        Box("tests", 640, 104, 94, 78, ["Hidden", "tests"], kind="tests"),
        Box("worker", 16, bottom, 260, 60, ["Worker sandbox"], ["its branch and the specification"]),
        Box("build", 292, bottom, 196, 60, ["Build sandbox"]),
        Box("test", 504, bottom, 252, 60, ["Test sandbox"], ["no network"]),
        Box("gateway", 140, 480, 260, 60, ["OpenShell gateway"], ["holds the model token"]),
        Box("model", 520, 478, 200, 44, ["Model API"]),
        Box("packages", 520, 560, 200, 44, ["Package hosts"]),
    ]
    arrows = [
        Arrow([(46, top), (46, bottom)], Label(54, upper, ["its branch, the", "specification,", "the prompt"])),
        Arrow([(246, bottom), (246, top)], Label(238, lower, ["its commits,", "as one file"], "end")),
        Arrow([(310, top), (310, bottom)], Label(318, upper, ["the commit"])),
        Arrow([(470, bottom), (470, top)], Label(462, lower, ["built archive,", "never opened", "on the host"], "end")),
        Arrow([(522, top), (522, bottom)], Label(530, upper, ["the archive"])),
        Arrow([(687, 182), (687, bottom)], Label(695, upper, ["copied in"])),
        Arrow([(618, bottom), (618, top)], Label(610, lower, ["scorecard"], "end")),
        Arrow([(200, 390), (200, 480)], Label(192, 440, ["model calls, downloads"], "end")),
        Arrow([(340, 390), (340, 480)], Label(348, 440, ["downloads"])),
        Arrow([(400, 500), (520, 500)], Label(460, 491, ["token added"], "middle")),
        Arrow([(270, 540), (270, 582), (520, 582)], Label(400, 573, ["GET and HEAD only"], "middle")),
        Arrow([(360, 120), (360, 60)], Label(368, 79, ["push, pull request"])),
    ]
    return Diagram("zones", "The zones: the host holds the hidden tests and is the only one to push to GitHub or "
                   "GitLab; the "
                   "worker, build and test sandboxes each get only what is drawn; the test sandbox has no network; "
                   "the worker and the build reach the outside only through the OpenShell gateway, which holds the "
                   "model token.", (780, 620), boxes, arrows, [Zone(16, 88, 740, 108, "The host: your Mac")])


def ticket_path() -> Diagram:
    sx, sw = 210, 260                   # the spine, top to bottom
    c = sx + sw / 2
    y = {"intake": 16, "prepare": 112, "implement": 244, "collect": 344, "validate": 444, "filter": 544,
         "pipeline": 644, "review": 744, "sabotage": 864, "deliver": 964}
    boxes = [
        Box("intake", sx, y["intake"], sw, 60, ["intake"], ["every criterion has hidden tests"]),
        Box("prepare", sx, y["prepare"], sw, 60, ["prepare"], ["a clean clone and a branch"]),
        Box("implement", sx, y["implement"], sw, 60, ["implement"], ["the worker writes and commits"]),
        Box("collect", sx, y["collect"], sw, 60, ["collect"], ["take the commit out"]),
        Box("validate", sx, y["validate"], sw, 60, ["validate"], ["build, then run the hidden tests"]),
        Box("filter", sx, y["filter"], sw, 60, ["filter"], ["each criterion met or not"]),
        Box("pipeline", sx, y["pipeline"], sw, 60, ["pipeline"], ["the project's CI; gate only"]),
        Box("review", sx, y["review"], sw, 60, ["review (if set)"], ["read what tests cannot see"]),
        Box("sabotage", sx, y["sabotage"], sw, 60, ["sabotage (if set)"], ["try to break it; report only"]),
        Box("deliver", sx, y["deliver"], sw, 60, ["deliver"], ["a pull request"]),
        Box("handback", 630, 394, 176, 60, ["hand back"], ["a draft pull request"], kind="warn"),
        Box("stop", 650, 16, 180, 60, ["The run stops", "for a person"], kind="pill"),
    ]
    mid = {name: top + 30 for name, top in y.items()}
    back = []   # the repair loop: each way round goes left, up and into implement, nested so none crosses another
    for name, lane, entry, words in (("collect", 124, 298, "no commit"), ("validate", 100, 286, "build failed"),
                                     ("filter", 76, 274, "not passed"), ("pipeline", 52, 262, "pipeline red"),
                                     ("review", 28, 250, "to put right")):
        back.append(Arrow([(sx, mid[name]), (lane, mid[name]), (lane, entry), (sx, entry)],
                          Label((lane + sx) / 2, mid[name] - 8, [words], "middle", on="zone")))
    arrows = back + [
        Arrow([(c, y["intake"] + 60), (c, y["prepare"])]),
        Arrow([(c, y["prepare"] + 60), (c, y["implement"])]),
        Arrow([(c, y["implement"] + 60), (c, y["collect"])]),
        Arrow([(c, y["collect"] + 60), (c, y["validate"])], Label(c + 8, y["collect"] + 84, ["new commit"], on="zone")),
        Arrow([(c, y["validate"] + 60), (c, y["filter"])], Label(c + 8, y["validate"] + 84, ["scored"], on="zone")),
        Arrow([(c, y["filter"] + 60), (c, y["pipeline"])], Label(c + 8, y["filter"] + 84, ["passed"], on="zone")),
        Arrow([(c, y["pipeline"] + 60), (c, y["review"])], Label(c + 8, y["pipeline"] + 84, ["green, or no gate"], on="zone")),
        Arrow([(c, y["review"] + 60), (c, y["sabotage"])], Label(c + 8, y["review"] + 98, ["nothing to send back"])),
        Arrow([(c, y["sabotage"] + 60), (c, y["deliver"])]),
        Arrow([(490, 424), (630, 424)], Label(560, 373, ["iterations used,", "or no commit", "twice running"], "middle",
                                               kind="warn"), kind="warn"),
        Arrow([(sx + sw, mid["intake"]), (650, mid["intake"])], Label(560, mid["intake"] - 8, ["refused"], "middle")),
        Arrow([(sx + sw, mid["filter"]), (820, mid["filter"]), (820, 76)],
              Label(645, mid["filter"] - 25, ["untestable, or only", "carried tests fail"], "middle")),
    ]
    return Diagram("ticket-path", "One ticket's path: intake, prepare, then the repair loop of implement, collect, "
                   "validate and filter, which goes round again on no commit, a failed build or a gate not passed; "
                   "under pipelines: gate, an attempt that meets every criterion is tried on the project's own CI, "
                   "and a red pipeline goes round again too; with quality.review set, a reviewer then reads the "
                   "passed attempt, and what it finds of a high or medium risk goes round again; with sabotage set, "
                   "saboteurs then try to break the passed attempt and report what the hidden tests caught; a pass is delivered as a pull request, a "
                   "loop that runs out or is stuck is handed back as a draft, and a refused ticket, an untestable "
                   "gate, or an attempt that failed only hidden tests recheck carried stops the run for a person.",
                   (846, 1040), boxes, arrows, [Zone(16, 204, 474, 620, "The repair loop")])


def crossing() -> Diagram:
    gx, gw = 470, 120                   # the gate: the one module every word for a worker passes through
    mid = (282 + gx) / 2
    boxes = [
        Box("words", 32, 52, 250, 60, ["The ticket and", "the owner's feedback"]),
        Box("brief", 32, 128, 250, 76, ["Project brief"], ["build command, folders, hosts,", "the tests' entry points"]),
        Box("fixed", 32, 220, 250, 60, ["Fixed sentences"], ["no new commit; commit refused"]),
        Box("log", 32, 296, 250, 44, ["Build log, red CI jobs"]),
        Box("card", 32, 380, 120, 44, ["Scorecard"]),
        Box("filter", 212, 380, 100, 44, ["filter"]),
        Box("kept", 200, 456, 290, 60, ["Kept back"], ["each scenario's id, input and output"], kind="warn"),
        Box("gate", gx, 52, gw, 372, ["crossing.py"], kind="accent"),
        Box("worker", 690, 214, 100, 48, ["Worker"]),
    ]
    arrows = [
        Arrow([(282, 82), (gx, 82)], Label(mid, 74, ["as written"], "middle", on="zone")),
        Arrow([(282, 166), (gx, 166)]),
        Arrow([(282, 250), (gx, 250)]),
        Arrow([(282, 318), (gx, 318)], Label(mid, 310, ["their ends, as plain text"], "middle", on="zone")),
        Arrow([(152, 402), (212, 402)]),
        Arrow([(312, 402), (gx, 402)], Label(391, 371, ["met or not met,", "and counts"], "middle", on="zone")),
        Arrow([(92, 424), (92, 486), (200, 486)], Label(146, 478, ["never crosses"], "middle", on="zone", kind="warn"),
              kind="warn", dashed=True),
        Arrow([(gx + gw, 238), (690, 238)], Label(648, 230, ["the prompt"], "middle")),
    ]
    return Diagram("crossing", "What crosses to the worker: the ticket and the owner's feedback, the project brief, "
                   "fixed sentences, the end of the build log and, under pipelines: gate, of each failed CI job's log, and, from the scorecard through the filter, only met or "
                   "not met and counts all pass through one module, crossing.py, which builds the prompt; each "
                   "scenario's id, input and output is kept back on the host.",
                   (806, 548), boxes, arrows, [Zone(16, 16, 590, 516, "On the host")])


def hand_back() -> Diagram:
    c = 410                             # the middle column: the run, its pull request, the owner
    boxes = [
        Box("run", c - 115, 56, 230, 56, ["A run of the repair loop"]),
        Box("ready", c - 95, 186, 190, 46, ["Pull request, ready"]),
        Box("draft", 570, 160, 220, 84, ["Draft pull request,", "not passing"], ["the counts, their trend,", "what was unclear"],
            kind="warn"),
        Box("owner", c - 125, 300, 250, 70, ["The specification's", "owner"]),
        Box("round", 24, 160, 200, 84, ["A new round", "of the same run"], ["same branch,", "same pull request"]),
        Box("spec", 24, 430, 200, 44, ["The specification"]),
        Box("merged", c - 75, 430, 150, 44, ["Merged"], kind="pill"),
    ]
    arrows = [
        Arrow([(c, 112), (c, 186)], Label(c + 8, 154, ["passes"])),
        Arrow([(c + 115, 84), (680, 84), (680, 160)], Label(c + 125, 44, ["stuck, out of iterations",
                                                                     "or over its cost limit"], kind="warn"), kind="warn"),
        Arrow([(680, 244), (680, 335), (c + 125, 335)], Label(688, 280, ["why a person", "is needed"], kind="warn"), kind="warn"),
        Arrow([(c, 232), (c, 300)], Label(c + 8, 271, ["review"])),
        Arrow([(c - 125, 318), (160, 318), (160, 244)], Label(222, 310, ["airlock feedback"], "middle")),
        Arrow([(c - 125, 352), (100, 352), (100, 430)], Label(190, 370, ["answers in it"], "middle")),
        Arrow([(40, 430), (40, 244)], Label(48, 300, ["read by the", "next worker"])),
        Arrow([(124, 160), (124, 84), (c - 115, 84)]),
        Arrow([(c, 370), (c, 430)], Label(c + 8, 405, ["merges"])),
    ]
    return Diagram("hand-back", "The hand-back loop: a run that passes opens a ready pull request for review; a run "
                   "that is stuck, out of iterations or over its cost limit opens a draft that says why a person is "
                   "needed; the specification's owner answers in the specification and gives feedback, and the same "
                   "run carries on in a new round on the same branch and pull request, until the owner merges.",
                   (806, 490), boxes, arrows)


def factory() -> Diagram:
    lx, rx, w = 56, 440, 300            # the agreement lane's column and the ticket lane's
    rows = [164, 254, 344, 434]         # the boxes' tops in each lane
    boxes = [
        Box("spec", 300, 16, 360, 60, ["Specification"], ["the owner's; read by every reader and worker"],
            kind="accent"),
        Box("cases", lx, rows[0], w - 20, 60, ["Cases and an answer format"], ["inputs only, in chunks"]),
        Box("readers", lx, rows[1], w - 20, 60, ["Two or more readers"], ["each alone, in a sandbox"]),
        Box("compare", lx, rows[2], w - 20, 60, ["compare, on the host"], ["equal as JSON values"]),
        Box("scenarios", lx, rows[3], w - 20, 60, ["scenarios"], ["from a template; no model"]),
        Box("tests", 131, 552, 130, 72, ["Hidden tests"], kind="tests"),
        Box("ticket", rx, rows[0], w, 60, ["Ticket"], ["names the criteria of its gate"]),
        Box("implement", rx, rows[1], w, 60, ["implement"], ["a worker codes in a sandbox"]),
        Box("validate", rx, rows[2], w, 60, ["build, then test"], ["the hidden tests, no network"]),
        Box("pipeline", rx, rows[3], w, 60, ["pipeline"], ["the project's own CI (gate)"]),
        Box("pr", 832, 434, 136, 60, ["Pull request"], ["for review"]),
        Box("merged", 842, 554, 116, 44, ["Merged"], kind="pill"),
        Box("back", 300, 660, 360, 60, ["Handed back to the owner"], ["a report, or a draft pull request"],
            kind="warn"),
    ]
    arrows = [
        Arrow([(388, 76), (388, rows[1] + 30), (lx + w - 20, rows[1] + 30)],
              Label(380, 104, ["copied", "into each", "sandbox"], "end")),
        Arrow([(388, 76), (388, rows[1] + 30), (rx, rows[1] + 30)]),
        Arrow([(lx + 140, rows[0] + 60), (lx + 140, rows[1])]),
        Arrow([(lx + 140, rows[1] + 60), (lx + 140, rows[2])], Label(lx + 148, rows[1] + 82, ["answers"], on="zone")),
        Arrow([(lx + 140, rows[2] + 60), (lx + 140, rows[3])], Label(lx + 148, rows[2] + 82, ["agreed"], on="zone")),
        Arrow([(196, rows[3] + 60), (196, 552)]),
        Arrow([(261, 588), (420, 588), (420, rows[2] + 30), (rx, rows[2] + 30)],
              Label(338, 580, ["copied in"], "middle")),
        Arrow([(rx + 150, rows[0] + 60), (rx + 150, rows[1])]),
        Arrow([(rx + 150, rows[1] + 60), (rx + 150, rows[2])]),
        Arrow([(rx + 150, rows[2] + 60), (rx + 150, rows[3])], Label(rx + 158, rows[2] + 82, ["all met"], on="zone")),
        Arrow([(rx + w, rows[3] + 16), (770, rows[3] + 16), (770, rows[1] + 30), (rx + w, rows[1] + 30)],
              Label(778, 372, ["again"], on="zone")),
        Arrow([(rx + w, rows[3] + 46), (832, rows[3] + 46)], Label(795, 472, ["passed"], "middle")),
        Arrow([(900, 494), (900, 554)], Label(908, 530, ["a person"])),
        Arrow([(lx, rows[2] + 30), (36, rows[2] + 30), (36, 690), (300, 690)],
              Label(168, 682, ["not agreed"], "middle", kind="warn"), kind="warn"),
        Arrow([(590, rows[3] + 60), (590, 660)], Label(598, 560, ["stuck, or out", "of attempts"], kind="warn"),
              kind="warn"),
        Arrow([(660, 700), (976, 700), (976, 46), (660, 46)],
              Label(816, 38, ["the owner answers in it"], "middle")),
    ]
    zones = [Zone(16, 124, 360, 400, "Agreement lane, per chunk"), Zone(400, 124, 420, 400, "Ticket lane, per ticket")]
    return Diagram("factory", "From a specification to merged code: the owner writes a specification and cases; an "
                   "agreement lane has two or more readers answer each chunk of cases apart, compares their answers on "
                   "the host and writes the agreed ones into the hidden tests by a template; a ticket lane then has a "
                   "worker code each ticket, built and tested against those hidden tests and, under gate, the "
                   "project's own CI, until a pull request opens for a person to merge. Whatever does not agree or "
                   "pass is handed back to the owner, who answers in the specification.",
                   (992, 740), boxes, arrows, zones)


def agreement() -> Diagram:
    cx, cw = 200, 300                   # the chain of one round
    c = cx + cw / 2
    rx, rw = 600, 260                   # what happens when a round does not agree
    boxes = [
        Box("inputs", cx - 20, 16, cw + 40, 60, ["Specification, one chunk of cases,"], ["and the answer format"]),
        Box("recheck", cx, 132, cw, 60, ["recheck (if set)"], ["lists cases an edit could change"]),
        Box("read1", cx, 232, cw, 60, ["read-1"], ["a reader in a fresh sandbox"]),
        Box("read2", cx, 332, cw, 60, ["read-2"], ["another, in a sandbox of its own"]),
        Box("compare", cx, 448, cw, 76, ["compare, on the host"], ["parsed, held to the format,", "equal as JSON values"]),
        Box("scenarios", cx, 570, cw, 76, ["scenarios (if set)"], ["agreed answers, by a template;", "tried on stubs"]),
        Box("tests", c - 65, 690, 130, 72, ["Hidden tests"], kind="tests"),
        Box("judge", 16, 696, 250, 60, ["judge (on by default)"], ["each ticket lane's base branch"]),
        Box("explain", rx, 448, rw, 76, ["explain (if set)"], ["one more model, its own", "sandbox; never picks"]),
        Box("back", rx, 580, rw, 60, ["Handed back"], ["a report of each case"], kind="warn"),
        Box("owner", rx, 690, rw, 60, ["The owner"], ["decides; fixes the spec"]),
    ]
    arrows = [
        Arrow([(c, 76), (c, 132)], Label(c + 8, 98, ["copied in"])),
        Arrow([(c, 192), (c, 232)], Label(c + 8, 216, ["only those are read"], on="zone")),
        Arrow([(c, 392), (c, 448)], Label(c + 8, 438, ["their answers"])),
        Arrow([(cx, 500), (60, 500), (60, 262), (cx, 262)],
              Label(118, 470, ["split on a few:", "fresh readers,", "once (relook)"], "middle")),
        Arrow([(cx + cw, 486), (rx, 486)], Label(550, 478, ["not agreed"], "middle", kind="warn"), kind="warn"),
        Arrow([(c, 524), (c, 570)], Label(c + 8, 551, ["every case agreed"])),
        Arrow([(c, 646), (c, 690)]),
        Arrow([(c - 65, 726), (266, 726)]),
        Arrow([(rx + rw / 2, 524), (rx + rw / 2, 580)]),
        Arrow([(rx + rw / 2, 640), (rx + rw / 2, 690)]),
        Arrow([(rx + rw, 720), (890, 720), (890, 262), (cx + cw, 262)],
              Label(700, 228, ["airlock feedback: the fix committed,", "fresh readers on the chunks handed back"],
                    "middle")),
    ]
    zones = [Zone(cx - 24, 108, cw + 48, 308, "Sandboxes")]
    labels = [Label(c, 317, ["at the same time"], "middle", on="zone"),
              Label(168, 330, ["side by side;", "neither sees", "the other's", "answers"], "end")]
    return Diagram("agreement", "An agreement lane's round: with recheck set, a checker first lists the cases a "
                   "spec edit could change, and only those are read; the readers work side by side, and each gets the "
                   "specification, the chunk's case inputs and the answer format in a fresh sandbox of its own; the "
                   "host compares their answers by one rule; with relook set, a few split cases are read once more by fresh "
                   "readers; if every case agrees, the scenarios stage writes them into the hidden tests by a "
                   "template and tries them on stubs, and unless judge is off each ticket lane's base branch is then "
                   "judged with them; if not, an optional explainer describes the disagreement without picking an "
                   "answer, the run is handed back, and once the owner has fixed the specification, airlock feedback "
                   "commits the fix with a note and starts a new round of fresh readers.",
                   (906, 778), boxes, arrows, zones, labels)


def where_it_runs() -> Diagram:
    sandboxes = [("worker", "Worker", "or saboteur|or reviewer"), ("reader", "Reader", "or a checker"),
                 ("explainer", "Explainer", "on a hand-back"), ("build", "Build", "one commit"),
                 ("test", "Test", "no network")]
    boxes = [
        Box("engine", 36, 56, 180, 70, ["airlock"], ["run, resume, feedback"], kind="accent"),
        Box("ledger", 276, 56, 120, 70, ["Ledger"], kind="tests"),
        Box("serve", 456, 56, 180, 70, ["airlock serve"], ["reads only; local"]),
        Box("browser", 676, 66, 100, 50, ["Browser"]),
        Box("docker", 86, 166, 150, 60, ["Docker"], ["builds images"]),
        Box("notify", 276, 166, 200, 60, ["Your notify program"], ["fixed fields only"]),
        Box("forgecli", 516, 166, 160, 60, ["gh or glab"], ["your login"]),
        Box("gateway", 36, 276, 464, 70, ["OpenShell gateway"], ["starts each sandbox; holds the model token"]),
        Box("meter", 540, 276, 220, 50, ["Spend meter (optional)"]),
        Box("forge", 836, 156, 140, 80, ["GitHub", "or GitLab"], ["and its CI"]),
        Box("outside", 836, 306, 140, 64, ["Model API and", "package hosts"]),
    ] + [Box(name, 36 + 144 * n, 422, 128, 74, [title], sub.split("|")) for n, (name, title, sub) in enumerate(sandboxes)]
    arrows = [
        Arrow([(216, 91), (276, 91)], Label(246, 82, ["writes"], "middle", on="zone")),
        Arrow([(456, 91), (396, 91)], Label(426, 82, ["reads"], "middle", on="zone")),
        Arrow([(676, 91), (636, 91)]),
        Arrow([(160, 126), (160, 166)]),
        Arrow([(176, 126), (176, 146), (376, 146), (376, 166)]),
        Arrow([(206, 126), (206, 140), (596, 140), (596, 166)]),
        Arrow([(676, 196), (836, 196)], Label(756, 188, ["push, pull request"], "middle")),
        Arrow([(56, 126), (56, 276)], both=True),
        Arrow([(500, 301), (540, 301)]),
        Arrow([(500, 338), (836, 338)], Label(668, 362, ["token added"], "middle")),
        Arrow([(150, 422), (150, 346)]),
        Arrow([(270, 422), (270, 346)]),
        Arrow([(330, 422), (330, 346)]),
        Arrow([(490, 422), (490, 346)], Label(498, 372, ["downloads only"], on="zone")),
    ]
    zones = [Zone(16, 16, 780, 500, "Your Mac"), Zone(24, 396, 764, 108, "Sandboxes")]
    return Diagram("where-it-runs", "What runs where: on the Mac, the airlock engine writes the ledger, which airlock "
                   "serve only reads for a browser on the same machine; the engine builds images with Docker, hands a "
                   "run's fixed fields to the owner's notify program, and reaches GitHub or GitLab only through gh or "
                   "glab; OpenShell's gateway starts every sandbox and holds the model token, asks the optional spend "
                   "meter about each call, and is the only way out for the worker (or saboteur, or reviewer), "
                   "reader (or checker), explainer and build sandboxes; the test sandbox has no network.", (992, 532), boxes, arrows, zones)


DIAGRAMS: list[Diagram] = [overview(), factory(), zones(), ticket_path(), crossing(), hand_back(), agreement(),
                           where_it_runs()]


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "docs" / "img"
    out.mkdir(parents=True, exist_ok=True)
    for diagram in DIAGRAMS:
        for theme in THEMES:
            (out / f"{diagram.name}-{theme}.svg").write_text(render(diagram, theme), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
