"""Generate the glyphs Bad builds from its own parts.

    uv run scripts/generate_glyphs.py sources/Bad.glyphs sources/Bad-Italic.glyphs
    uv run scripts/derive_width.py --replace sources/Bad.glyphs sources/Bad-Italic.glyphs

Writes every glyph in SPECS into the normal-width masters, replacing an earlier
generated version, and sets the OpenType features that use them. The derived
width masters then come from derive_width.py as usual.

Shapes are built in deslanted coordinates (x - y * tan(italic angle)) from the
master's own stems and outlines, and slanted back on write, so the italic
follows the upright. Symbols marked upright stay unslanted in the italic.
"""

import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import glyphsLib
from glyphsLib.classes import GSComponent, GSFeature, GSFont, GSFontMaster, GSGlyph, GSLayer, GSNode, GSPath
from glyphsLib.types import Point

sys.path.insert(0, str(Path(__file__).parent))
from derive_width import NORMAL, WeightModel, master_layer, save  # noqa: E402

Pt = tuple[float, float]
Segment = tuple  # ("line", p) | ("curve", c1, c2, p)
Contour = list[Segment]

CAP = 687
XHEIGHT = 517
FIGURES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]


# Geometry helpers ------------------------------------------------------------


def rect(x0: float, y0: float, x1: float, y1: float) -> Contour:
    """Counter-clockwise rectangle, the direction of a filled contour."""
    return [("line", (x1, y0)), ("line", (x1, y1)), ("line", (x0, y1)), ("line", (x0, y0))]


def polygon(points: list[Pt]) -> Contour:
    contour = [("line", p) for p in points]
    return contour if area(contour) > 0 else reverse(contour)


def stroke(points: list[Pt], width: float, closed: bool = False) -> Contour:
    """Outline of a polyline stroked at `width`, with mitred joins and flat ends."""
    n = len(points)
    segs = list(range(n if closed else n - 1))

    def normal(i):
        (x0, y0), (x1, y1) = points[i], points[(i + 1) % n]
        d = math.hypot(x1 - x0, y1 - y0)
        return (-(y1 - y0) / d, (x1 - x0) / d)

    def offset_line(i, side):
        nx, ny = normal(i)
        h = side * width / 2
        (x0, y0), (x1, y1) = points[i], points[(i + 1) % n]
        return (x0 + nx * h, y0 + ny * h), (x1 + nx * h, y1 + ny * h)

    def intersect(l1, l2):
        (x1, y1), (x2, y2) = l1
        (x3, y3), (x4, y4) = l2
        den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
        if abs(den) < 1e-9:
            return l1[1]
        t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den
        return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))

    def side_points(side):
        out = []
        if not closed:
            out.append(offset_line(segs[0], side)[0])
        for k in range(len(segs) - (0 if closed else 1)):
            a, b = segs[k], segs[(k + 1) % len(segs)]
            out.append(intersect(offset_line(a, side), offset_line(b, side)))
        if not closed:
            out.append(offset_line(segs[-1], side)[1])
        return out

    left, right = side_points(1), side_points(-1)
    if closed:
        return polygon(left), polygon(right)  # type: ignore[return-value]
    return polygon(left + right[::-1])


def ellipse(cx: float, cy: float, rx: float, ry: float, filled: bool = True) -> Contour:
    k = 0.5523
    c = [
        ("curve", (cx + rx * k, cy - ry), (cx + rx, cy - ry * k), (cx + rx, cy)),
        ("curve", (cx + rx, cy + ry * k), (cx + rx * k, cy + ry), (cx, cy + ry)),
        ("curve", (cx - rx * k, cy + ry), (cx - rx, cy + ry * k), (cx - rx, cy)),
        ("curve", (cx - rx, cy - ry * k), (cx - rx * k, cy - ry), (cx, cy - ry)),
    ]
    return c if filled else reverse(c)


def ends(contour: Contour) -> list[Pt]:
    return [s[-1] for s in contour]


def area(contour: Contour) -> float:
    pts = ends(contour)
    return sum(pts[i - 1][0] * pts[i][1] - pts[i][0] * pts[i - 1][1] for i in range(len(pts))) / 2


def reverse(contour: Contour) -> Contour:
    pts = ends(contour)
    out = []
    for i in range(len(contour) - 1, -1, -1):
        s = contour[i]
        start = pts[i - 1]
        out.append(("line", start) if s[0] == "line" else ("curve", s[2], s[1], start))
    return out


def transform(contours: list[Contour], fn: Callable[[Pt], Pt]) -> list[Contour]:
    return [[(s[0], *(fn(p) for p in s[1:])) for s in c] for c in contours]


def move(contours: list[Contour], dx: float = 0, dy: float = 0) -> list[Contour]:
    return transform(contours, lambda p: (p[0] + dx, p[1] + dy))


def bbox(contours: list[Contour]) -> tuple[float, float, float, float]:
    pts = [p for c in contours for s in c for p in s[1:]]
    return min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)


# Master context --------------------------------------------------------------


@dataclass
class Ctx:
    font: GSFont
    master: GSFontMaster
    model: WeightModel
    stems: dict[str, float]
    hstems: dict[str, float]

    @property
    def weight(self) -> float:
        return self.master.axes[0]

    @property
    def slant(self) -> float:
        return math.tan(math.radians(self.master.italicAngle or 0))

    @property
    def V(self) -> float:
        return self.stems[self.master.id]

    @property
    def H(self) -> float:
        return self.hstems[self.master.id]

    def width(self, name: str, master_id: str | None = None) -> float:
        return master_layer(self.font.glyphs[name], master_id or self.master.id).width

    def outline(self, name: str, master_id: str | None = None) -> list[Contour]:
        """Decomposed, deslanted contours of a glyph in a master."""
        layer = master_layer(self.font.glyphs[name], master_id or self.master.id)
        out = [to_segments(p, self.slant) for p in layer.paths]
        for c in layer.components:
            a, b, cc, d, tx, ty = c.transform
            sub = self.outline(c.name, master_id)
            # Components are placed in slanted space: reslant, transform, deslant.
            sl = self.slant
            out += transform(sub, lambda p: _place(p, (a, b, cc, d, tx, ty), sl))
        return out

    def outline_at(self, name: str, weight: float) -> tuple[list[Contour], float]:
        """Outline and advance interpolated (or extrapolated) at another weight."""
        factors = self.model.factors(weight)
        shapes = {mid: self.outline(name, mid) for mid in factors}
        first = next(iter(shapes.values()))
        mixed = []
        for ci, contour in enumerate(first):
            mixed.append([
                (seg[0], *(
                    (sum(f * shapes[mid][ci][si][pi][0] for mid, f in factors.items()),
                     sum(f * shapes[mid][ci][si][pi][1] for mid, f in factors.items()))
                    for pi in range(1, len(seg))
                ))
                for si, seg in enumerate(contour)
            ])
        width = sum(f * self.width(name, mid) for mid, f in factors.items())
        return mixed, width

    def weight_for_stem(self, stem: float) -> float:
        """The weight whose vertical stem is `stem`, extrapolating past the masters."""
        lo, hi = -2000.0, 3000.0
        for _ in range(60):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if self.model.value(mid, self.stems) < stem else (lo, mid)
        return (lo + hi) / 2


def _place(p: Pt, m, slant: float) -> Pt:
    a, b, c, d, tx, ty = m
    x, y = p[0] + p[1] * slant, p[1]
    x, y = a * x + c * y + tx, b * x + d * y + ty
    return x - y * slant, y


def to_segments(path: GSPath, slant: float) -> Contour:
    nodes = list(path.nodes)
    k = max(i for i, n in enumerate(nodes) if n.type != "offcurve")
    nodes = nodes[k + 1:] + nodes[: k + 1]
    up = lambda n: (n.position.x - n.position.y * slant, n.position.y)
    out, pending = [], []
    for n in nodes:
        if n.type == "offcurve":
            pending.append(up(n))
        elif n.type == "curve":
            out.append(("curve", pending[0], pending[1], up(n)))
            pending = []
        elif n.type == "line":
            out.append(("line", up(n)))
        else:
            raise ValueError(f"unsupported node type {n.type}")
    return out


# Drawings --------------------------------------------------------------------


@dataclass
class Drawing:
    width: float
    contours: list[Contour] = field(default_factory=list)
    components: list[tuple[str, float, float]] = field(default_factory=list)
    upright: bool = False  # keep unslanted in the italic


@dataclass
class Spec:
    name: str
    draw: Callable[[Ctx], Drawing]
    unicodes: tuple[str, ...] = ()
    italic: bool = True  # also generate in the italic source
    kerning_like: str | None = None


def tabular(ctx: Ctx, name: str, base: str) -> Drawing:
    """A figure centred on the shared tabular advance."""
    width, _ = tabular_metrics(ctx)
    x0, _, x1, _ = bbox(ctx.outline(base))
    drawing = Drawing(width, components=[(base, (width - (x1 - x0)) / 2 - x0, 0)])
    if base == "one":
        # A foot fills the wide tabular slot the way a slab would.
        stem_right = x1
        stem_mid = stem_right - ctx.V / 2 + (width - (x1 - x0)) / 2 - x0
        half = width * 0.27
        drawing.contours.append(rect(stem_mid - half, 0, stem_mid + half, ctx.H))
    return drawing


def tabular_metrics(ctx: Ctx) -> tuple[float, float]:
    inks, sides = [], []
    for f in FIGURES:
        x0, _, x1, _ = bbox(ctx.outline(f))
        inks.append(x1 - x0)
        sides.append((x0 + ctx.width(f) - x1) / 2)
    side = sum(sides) / len(sides)
    return round(max(inks) + 2 * side), side


# Small figures and letters --------------------------------------------------

SMALL_SCALE = 0.6
SMALL_STEM = 0.82
"""Superior figures are 60% tall, with stems at 82% of the master's (lighter in
Black, where the weight they are drawn from tops out at MAX_SOURCE_WEIGHT)."""
MAX_SOURCE_WEIGHT = 1000
SUPERIOR_BASELINE = CAP - 699 * SMALL_SCALE  # figure tops (699 with overshoot) on cap height
INFERIOR_BASELINE = -130
SMALL_PAD = 14


def small(ctx: Ctx, name: str, baseline: float) -> Drawing:
    weight = min(ctx.weight_for_stem(SMALL_STEM * ctx.V / SMALL_SCALE), MAX_SOURCE_WEIGHT)
    contours, width = ctx.outline_at(name, weight)
    contours = transform(contours, lambda p: (p[0] * SMALL_SCALE + SMALL_PAD, p[1] * SMALL_SCALE + baseline))
    return Drawing(width * SMALL_SCALE + 2 * SMALL_PAD, contours)


def shifted(ctx: Ctx, base: str, dy: float) -> Drawing:
    return Drawing(ctx.width(base), components=[(base, 0, dy)])


def ordinal(ctx: Ctx, letter: str) -> Drawing:
    baseline = CAP - 529 * SMALL_SCALE
    d = small(ctx, letter, baseline)
    x0, y0, x1, _ = bbox(d.contours)
    t = ctx.H * SMALL_SCALE * 1.1
    gap = t * 1.4
    d.contours.append(rect(x0, y0 - gap - t, x1, y0 - gap))
    return d


def fraction_slash(ctx: Ctx) -> Drawing:
    contours = ctx.outline("slash")
    x0, y0, x1, y1 = bbox(contours)
    k = CAP / (y1 - y0)
    contours = transform(contours, lambda p: ((p[0] - (x0 + x1) / 2) * k, (p[1] - y0) * k))
    ink = (x1 - x0) * k
    width = ink * 0.35
    return Drawing(width, move(contours, width / 2))


def vulgar(ctx: Ctx, num: str, den: str) -> Drawing:
    w1, wf, w2 = ctx.width(f"{num}superior"), ctx.width("fraction"), ctx.width(f"{den}.dnom")
    return Drawing(w1 + wf + w2, components=[(f"{num}superior", 0, 0), ("fraction", w1, 0), (f"{den}.dnom", w1 + wf, 0)])


# Punctuation and Latin-1 symbols ---------------------------------------------


def axis(ctx: Ctx) -> float:
    """Vertical centre of the math symbols, taken from the minus."""
    _, y0, _, y1 = bbox(ctx.outline("minus"))
    return (y0 + y1) / 2


def bar_thickness(ctx: Ctx) -> float:
    _, y0, _, y1 = bbox(ctx.outline("minus"))
    return y1 - y0


def ring_stroke(ctx: Ctx, radius: float) -> float:
    """Stroke for rings and outlined shapes, capped so the counter stays open in Black."""
    return min((ctx.V + ctx.H) / 2, 0.38 * radius)


def plusminus(ctx: Ctx) -> Drawing:
    x0, y0, x1, y1 = bbox(ctx.outline("plus"))
    t, v = bar_thickness(ctx), ctx.V * 1.0
    cx, h = (x0 + x1) / 2, y1 - y0
    bottom, top = y0 - 0.12 * h, y1 + 0.06 * h
    plus_low = bottom + t + t * 1.3
    mid = (plus_low + top) / 2
    return Drawing(ctx.width("plus"), [
        rect(x0, bottom, x1, bottom + t),
        rect(x0, mid - t / 2, x1, mid + t / 2),
        rect(cx - v / 2, plus_low, cx + v / 2, top),
    ])


def logicalnot(ctx: Ctx) -> Drawing:
    x0, y0, x1, y1 = bbox(ctx.outline("minus"))
    drop = 0.3 * (x1 - x0)
    return Drawing(ctx.width("minus"), [rect(x0, y0, x1, y1), rect(x1 - ctx.V, y0 - drop, x1, y1)])


def currency(ctx: Ctx) -> Drawing:
    x0, _, x1, _ = bbox(ctx.outline("plus"))
    cx, cy = (x0 + x1) / 2, axis(ctx)
    r = (x1 - x0) * 0.3
    t = ring_stroke(ctx, r)
    out = [ellipse(cx, cy, r, r), ellipse(cx, cy, r - t, r - t, filled=False)]
    for a in (45, 135, 225, 315):
        c, s_ = math.cos(math.radians(a)), math.sin(math.radians(a))
        out.append(stroke([(cx + c * (r - t / 2), cy + s_ * (r - t / 2)), (cx + c * r * 1.45, cy + s_ * r * 1.45)], t))
    return Drawing(ctx.width("plus"), out)


def micro(ctx: Ctx) -> Drawing:
    contours = ctx.outline("u")
    x0, _, _, _ = bbox(contours)
    _, desc, _, _ = bbox(ctx.outline("p"))
    return Drawing(ctx.width("u"), contours + [rect(x0, desc, x0 + ctx.V, 200)])


def prime(ctx: Ctx, count: int) -> Drawing:
    q = ctx.outline("quotesingle")
    _, y0, _, y1 = bbox(q)
    mid = (y0 + y1) / 2
    q = transform(q, lambda p: (p[0] + (p[1] - mid) * 0.32, p[1]))
    if count == 1:
        return Drawing(ctx.width("quotesingle"), q)
    step = next(c.transform[4] for c in master_layer(ctx.font.glyphs["quotedbl"], ctx.master.id).components if c.transform[4])
    return Drawing(ctx.width("quotedbl"), q + move(q, step))


def dagger(ctx: Ctx, double: bool) -> Drawing:
    x0, _, x1, _ = bbox(ctx.outline("plus"))
    cx = (x0 + x1) / 2
    half = (x1 - x0) * 0.42
    out = [rect(cx - ctx.V / 2, -120, cx + ctx.V / 2, 700)]
    out.append(rect(cx - half, 470 - ctx.H / 2, cx + half, 470 + ctx.H / 2))
    if double:
        out.append(rect(cx - half, 110 - ctx.H / 2, cx + half, 110 + ctx.H / 2))
    return Drawing(ctx.width("plus"), out)


# Arrows, math and shapes -----------------------------------------------------


def arrow(ctx: Ctx, angle: float, double: bool = False) -> Drawing:
    """Arrow pointing at `angle` degrees (0 = right), upright in the italic."""
    vertical = angle in (90, 270)
    t = bar_thickness(ctx) * (ctx.V / ctx.H if vertical else 1)
    length = 700 if not vertical else CAP
    head = length * 0.36
    cx, cy = (length / 2 + 70, axis(ctx)) if not vertical else (ctx.width("plus") / 2, CAP / 2)
    c, s_ = math.cos(math.radians(angle)), math.sin(math.radians(angle))

    def at(u, v):  # u along the arrow, v across, from the centre
        return (cx + u * c - v * s_, cy + u * s_ + v * c)

    tip = length / 2
    out = [stroke([at(-tip + (t if double else 0), 0), at(tip - t, 0)], t)]
    for sign in ((1, -1) if double else (1,)):
        p = sign * tip
        out.append(stroke([at(p - sign * head, head), at(p, 0), at(p - sign * head, -head)], t))
    width = length + 140 if not vertical else ctx.width("plus")
    return Drawing(width, out, upright=True)


def compare(ctx: Ctx, base: str) -> Drawing:
    contours = ctx.outline(base)
    x0, y0, x1, y1 = bbox(contours)
    t = bar_thickness(ctx)
    k = 0.8
    bottom = y0 - 0.12 * (y1 - y0)
    lift = bottom + t + t * 1.3
    contours = transform(contours, lambda p: (p[0], (p[1] - y0) * k + lift))
    return Drawing(ctx.width(base), contours + [rect(x0, bottom, x1, bottom + t)])


def approx(ctx: Ctx) -> Drawing:
    tilde = ctx.outline("asciitilde")
    x0, y0, x1, y1 = bbox(tilde)
    cy, h = axis(ctx), y1 - y0
    w = ctx.width("plus")
    dx = (w - (x1 - x0)) / 2 - x0
    return Drawing(w, move(tilde, dx, cy + 0.62 * h - (y0 + y1) / 2) + move(tilde, dx, cy - 0.62 * h - (y0 + y1) / 2))


def infinity(ctx: Ctx) -> Drawing:
    x0, _, x1, _ = bbox(ctx.outline("plus"))
    t = (ctx.V + ctx.H) / 2
    w = (x1 - x0) * 1.3
    cy, ry = axis(ctx), (x1 - x0) * 0.26
    rx = (w + t) / 4
    left, right = x0 - 0.15 * (x1 - x0) + rx, x0 - 0.15 * (x1 - x0) + w - rx
    tx, ty = min(ctx.V, 0.45 * rx), min(ctx.H, 0.45 * ry)
    out = []
    for cx in (left, right):
        out += [ellipse(cx, cy, rx, ry), ellipse(cx, cy, rx - tx, ry - ty, filled=False)]
    return Drawing(w + 2 * (x0 - 0.15 * (x1 - x0)), out)


def radical(ctx: Ctx) -> Drawing:
    x0, _, x1, _ = bbox(ctx.outline("plus"))
    w = (x1 - x0) * 1.15
    t = (ctx.V + ctx.H) / 2
    pts = [(x0, CAP * 0.42), (x0 + 0.24 * w, t / 2), (x0 + 0.58 * w, CAP - t / 2), (x0 + w, CAP - t / 2)]
    return Drawing(w + 2 * x0, [stroke(pts, t)])


def nary(ctx: Ctx, kind: str) -> Drawing:
    x0, _, x1, _ = bbox(ctx.outline("plus"))
    w = (x1 - x0) * 1.15
    bottom, top = -120, CAP + 50
    if kind == "product":
        return Drawing(w + 2 * x0, [
            rect(x0, top - ctx.H, x0 + w, top),
            rect(x0 + 0.08 * w, bottom, x0 + 0.08 * w + ctx.V, top),
            rect(x0 + 0.92 * w - ctx.V, bottom, x0 + 0.92 * w, top),
        ])
    t = (ctx.V + ctx.H) / 2
    pts = [(x0 + w, top - t / 2), (x0 + t / 2, top - t / 2), (x0 + 0.55 * w, (top + bottom) / 2), (x0 + t / 2, bottom + t / 2), (x0 + w, bottom + t / 2)]
    return Drawing(w + 2 * x0, [stroke(pts, t)])


def increment(ctx: Ctx) -> Drawing:
    x0, _, x1, _ = bbox(ctx.outline("A.alt"))
    return Drawing(ctx.width("A.alt"), [rect(x0 + ctx.V * 0.3, 0, x1 - ctx.V * 0.3, ctx.H)], components=[("A.alt", 0, 0)])


def partial(ctx: Ctx) -> Drawing:
    six = ctx.outline("six")
    x0, _, x1, _ = bbox(six)
    mirrored = [reverse(c) for c in transform(six, lambda p: (x0 + x1 - p[0], p[1]))]
    return Drawing(ctx.width("six"), mirrored)


def shape(ctx: Ctx, kind: str) -> Drawing:
    d = CAP * 0.66
    side = 70
    cx, cy = side + d / 2, CAP / 2
    r = d / 2
    t = ring_stroke(ctx, r)
    if kind == "circle":
        out = [ellipse(cx, cy, r, r)]
    elif kind == "ring":
        out = [ellipse(cx, cy, r, r), ellipse(cx, cy, r - t, r - t, filled=False)]
    elif kind == "square":
        out = [rect(cx - r * 0.9, cy - r * 0.9, cx + r * 0.9, cy + r * 0.9)]
    elif kind == "box":
        q = r * 0.9
        out = [rect(cx - q, cy - q, cx + q, cy + q), reverse(rect(cx - q + t, cy - q + t, cx + q - t, cy + q - t))]
    elif kind in ("up", "down"):
        s_ = 1 if kind == "up" else -1
        out = [polygon([(cx - r, cy - s_ * r * 0.8), (cx + r, cy - s_ * r * 0.8), (cx, cy + s_ * r * 0.95)])]
    else:  # diamond
        out = [polygon([(cx, cy - r * 1.1), (cx + r * 0.85, cy), (cx, cy + r * 1.1), (cx - r * 0.85, cy)])]
    return Drawing(d + 2 * side, out, upright=True)


def check(ctx: Ctx, cross: bool) -> Drawing:
    t = (ctx.V + ctx.H) / 2
    w, h, x0 = 560, CAP * 0.86, 70
    if cross:
        out = [stroke([(x0, 0), (x0 + w, h)], t), stroke([(x0, h), (x0 + w, 0)], t)]
    else:
        out = [stroke([(x0, h * 0.48), (x0 + w * 0.36, t / 2), (x0 + w, h)], t)]
    return Drawing(w + 2 * x0, out, upright=True)


CASE_GLYPHS = [
    "hyphen", "uni2010", "endash", "emdash", "parenleft", "parenright", "bracketleft", "bracketright",
    "braceleft", "braceright", "guilsinglleft", "guilsinglright", "guillemetleft", "guillemetright",
    "bullet", "periodcentered", "at",
]


def case_form(ctx: Ctx, base: str) -> Drawing:
    """The glyph moved to centre on cap height instead of the lowercase."""
    _, y0, _, y1 = bbox(ctx.outline(base))
    return Drawing(ctx.width(base), components=[(base, 0, round(CAP / 2 - (y0 + y1) / 2))])


SUPERIOR_UNICODES = ["2070", "00B9", "00B2", "00B3", "2074", "2075", "2076", "2077", "2078", "2079"]

SPECS: list[Spec] = [
    *(Spec(f"{f}.tf", lambda c, f=f: tabular(c, f"{f}.tf", f)) for f in FIGURES),
    Spec("zero.zero.tf", lambda c: tabular(c, "zero.zero.tf", "zero.zero"), italic=False),
    # Latin-1 and punctuation
    Spec("uni00AD", lambda c: shifted(c, "hyphen", 0), ("00AD",)),
    Spec("uni2010", lambda c: shifted(c, "hyphen", 0), ("2010",)),
    *(Spec(f"{f}superior", lambda c, f=f: small(c, f, SUPERIOR_BASELINE), (u,)) for f, u in zip(FIGURES, SUPERIOR_UNICODES)),
    *(Spec(f"{f}inferior", lambda c, f=f: shifted(c, f"{f}superior", INFERIOR_BASELINE - SUPERIOR_BASELINE), (f"208{i}",)) for i, f in enumerate(FIGURES)),
    *(Spec(f"{f}.numr", lambda c, f=f: shifted(c, f"{f}superior", 0)) for f in FIGURES),
    *(Spec(f"{f}.dnom", lambda c, f=f: shifted(c, f"{f}superior", -SUPERIOR_BASELINE)) for f in FIGURES),
    Spec("fraction", fraction_slash, ("2044",)),
    Spec("onequarter", lambda c: vulgar(c, "one", "four"), ("00BC",)),
    Spec("onehalf", lambda c: vulgar(c, "one", "two"), ("00BD",)),
    Spec("threequarters", lambda c: vulgar(c, "three", "four"), ("00BE",)),
    Spec("ordfeminine", lambda c: ordinal(c, "a"), ("00AA",)),
    Spec("ordmasculine", lambda c: ordinal(c, "o"), ("00BA",)),
    Spec("plusminus", plusminus, ("00B1",)),
    Spec("logicalnot", logicalnot, ("00AC",)),
    Spec("currency", currency, ("00A4",)),
    Spec("mu", micro, ("00B5",)),
    Spec("minute", lambda c: prime(c, 1), ("2032",)),
    Spec("second", lambda c: prime(c, 2), ("2033",)),
    Spec("dagger", lambda c: dagger(c, False), ("2020",)),
    Spec("daggerdbl", lambda c: dagger(c, True), ("2021",)),
    *(Spec(f"{n}.case", lambda c, n=n: case_form(c, n)) for n in CASE_GLYPHS),
    # Arrows, math and shapes
    Spec("arrowleft", lambda c: arrow(c, 180), ("2190",)),
    Spec("arrowup", lambda c: arrow(c, 90), ("2191",)),
    Spec("arrowright", lambda c: arrow(c, 0), ("2192",)),
    Spec("arrowdown", lambda c: arrow(c, 270), ("2193",)),
    Spec("arrowleftright", lambda c: arrow(c, 0, double=True), ("2194",)),
    Spec("arrowupdown", lambda c: arrow(c, 90, double=True), ("2195",)),
    Spec("lessequal", lambda c: compare(c, "less"), ("2264",)),
    Spec("greaterequal", lambda c: compare(c, "greater"), ("2265",)),
    Spec("approxequal", approx, ("2248",)),
    Spec("infinity", infinity, ("221E",)),
    Spec("radical", radical, ("221A",)),
    Spec("summation", lambda c: nary(c, "sum"), ("2211",)),
    Spec("product", lambda c: nary(c, "product"), ("220F",)),
    Spec("increment", increment, ("2206",)),
    Spec("partialdiff", partial, ("2202",)),
    Spec("checkmark", lambda c: check(c, False), ("2713",)),
    Spec("ballotx", lambda c: check(c, True), ("2717",)),
    Spec("blackCircle", lambda c: shape(c, "circle"), ("25CF",)),
    Spec("whiteCircle", lambda c: shape(c, "ring"), ("25CB",)),
    Spec("blackSquare", lambda c: shape(c, "square"), ("25A0",)),
    Spec("whiteSquare", lambda c: shape(c, "box"), ("25A1",)),
    Spec("blackUpPointingTriangle", lambda c: shape(c, "up"), ("25B2",)),
    Spec("blackDownPointingTriangle", lambda c: shape(c, "down"), ("25BC",)),
    Spec("blackDiamond", lambda c: shape(c, "diamond"), ("25C6",)),
]

def cls(names: list[str], suffix: str = "") -> str:
    return "[" + " ".join(n + suffix for n in names) + "]"


SUPERIORS = [f"{f}superior" for f in FIGURES]
INFERIORS = [f"{f}inferior" for f in FIGURES]


def features(font: GSFont, italic: bool) -> dict[str, list[str]]:
    """Features this script owns. A line is kept only when every glyph it names
    is in the source, so the italic simply leaves out what it has no glyphs for."""
    alts = lambda first: [g.name[:-4] for g in font.glyphs if g.name.endswith(".alt") and g.name[0] == first and g.export]
    def variant(label: str, bases: list[str]) -> list[str]:
        return [f'cvParameters {{ FeatUILabelNameID {{ name "{label}"; }}; }};'] + [f"sub {b} by {b}.alt;" for b in bases]
    return {
        "zero": ["sub zero by zero.zero;", "sub zero.tf by zero.zero.tf;"],
        "tnum": [f"sub {cls(FIGURES)} by {cls(FIGURES, '.tf')};", "sub zero.zero by zero.zero.tf;"],
        "case": [f"sub {cls(CASE_GLYPHS)} by {cls(CASE_GLYPHS, '.case')};"],
        "sups": [f"sub {cls(FIGURES)} by {cls(SUPERIORS)};"],
        "subs": [f"sub {cls(FIGURES)} by {cls(INFERIORS)};"],
        "sinf": [f"sub {cls(FIGURES)} by {cls(INFERIORS)};"],
        "numr": [f"sub {cls(FIGURES)} by {cls(FIGURES, '.numr')};"],
        "dnom": [f"sub {cls(FIGURES)} by {cls(FIGURES, '.dnom')};"],
        "frac": [
            f"sub {cls(FIGURES)} by {cls(FIGURES, '.numr')};",
            "sub slash by fraction;",
            f"sub fraction {cls(FIGURES, '.numr')}' by {cls(FIGURES, '.dnom')};",
            f"sub {cls(FIGURES, '.dnom')} {cls(FIGURES, '.numr')}' by {cls(FIGURES, '.dnom')};",
        ],
        "ordn": [f"sub {cls(FIGURES)} [a o]' by [ordfeminine ordmasculine];"],
        "calt": [
            # The case feature runs first and may already have swapped the hyphen.
            "sub less [hyphen hyphen.case] greater by arrowleftright;",
            "sub [hyphen hyphen.case] greater by arrowright;",
            "sub less [hyphen hyphen.case] by arrowleft;",
        ],
        "cv01": variant("Double-story a" if italic else "Single-story a", alts("a")),
        "cv02": variant("Alternate W", ["W"]),
        "cv03": variant("Alternate B", ["B"]),
        "cv04": variant("Alternate G", ["G"]),
        "cv05": variant("A without crossbar", alts("A")),
    }


# Writing ---------------------------------------------------------------------


def write_layer(ctx: Ctx, glyph: GSGlyph, drawing: Drawing) -> None:
    layer = GSLayer()
    layer.layerId = layer.associatedMasterId = ctx.master.id
    layer.width = round(drawing.width)
    slant = ctx.slant
    if drawing.upright and slant and drawing.contours:
        _, y0, _, y1 = bbox(drawing.contours)
        shift = (y0 + y1) / 2 * slant
        place = lambda p: (p[0] + shift, p[1])
    else:
        place = lambda p: (p[0] + p[1] * slant, p[1])
    for contour in drawing.contours:
        path = GSPath()
        path.closed = True
        nodes = []
        for seg in contour:
            pts = [place(p) for p in seg[1:]]
            if seg[0] == "line":
                nodes.append(GSNode(Point(round(pts[0][0]), round(pts[0][1])), "line"))
            else:
                nodes.append(GSNode(Point(round(pts[0][0]), round(pts[0][1])), "offcurve"))
                nodes.append(GSNode(Point(round(pts[1][0]), round(pts[1][1])), "offcurve"))
                nodes.append(GSNode(Point(round(pts[2][0]), round(pts[2][1])), "curve", smooth=True))
        path.nodes = nodes
        layer.paths.append(path)
    for name, dx, dy in drawing.components:
        layer.components.append(GSComponent(name, offset=Point(round(dx + dy * slant), round(dy))))
    glyph.layers.append(layer)


LABELS = ("featureNames", "cvParameters")


def set_features(font: GSFont, italic: bool) -> None:
    keywords = {"sub", "by", "ignore", "lookup"}
    for tag, lines in features(font, italic).items():
        kept = [
            line for line in lines
            if line.startswith(LABELS)
            or all(font.glyphs[n] for n in set(re.findall(r"(?<![@\w.])[A-Za-z][\w.]*", line)) - keywords)
        ]
        existing = next((f for f in font.features if f.name == tag), None)
        if not any(not line.startswith(LABELS) for line in kept):
            if existing:
                font.features.remove(existing)
        elif existing:
            existing.code = "\n".join(kept)
        else:
            font.features.append(GSFeature(name=tag, code="\n".join(kept)))


def main() -> None:
    names = {s.name for s in SPECS}
    for path in map(Path, sys.argv[1:]):
        font = glyphsLib.GSFont(path)
        italic = bool(font.masters[0].italicAngle)
        for name in names:
            if font.glyphs[name]:
                del font.glyphs[name]
        normal = [m for m in font.masters if m.axes[1] == NORMAL]
        model = WeightModel(font, normal)
        slant = math.tan(math.radians(normal[0].italicAngle or 0))
        stems, hstems = {}, {}
        for m in normal:
            l = master_layer(font.glyphs["l"], m.id)
            xs = [n.position.x - n.position.y * slant for p in l.paths for n in p.nodes]
            stems[m.id] = max(xs) - min(xs)
            h = master_layer(font.glyphs["H"], m.id)
            ys = sorted({n.position.y for p in h.paths for n in p.nodes if 100 < n.position.y < 600})
            hstems[m.id] = ys[-1] - ys[0]
        specs = [s for s in SPECS if s.italic or not italic]
        glyphs = {}
        for spec in specs:
            glyph = GSGlyph(spec.name)
            glyph.export = True
            if spec.unicodes:
                glyph.unicodes = list(spec.unicodes)
            font.glyphs.append(glyph)
            glyphs[spec.name] = glyph
        for m in normal:
            ctx = Ctx(font, m, model, stems, hstems)
            for spec in specs:
                write_layer(ctx, glyphs[spec.name], spec.draw(ctx))
        # Glyphs in the derived masters are rebuilt by derive_width.py; drop stale layers.
        normal_ids = {m.id for m in normal}
        for glyph in glyphs.values():
            glyph.layers = [l for l in glyph.layers if l.layerId in normal_ids]
        set_features(font, italic)
        save(font, path)
        print(f"{path}: {len(specs)} glyphs")


if __name__ == "__main__":
    main()
