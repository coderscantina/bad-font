"""Generate the glyphs Bad builds from its own parts.

    uv run scripts/generate_glyphs.py sources/Bad.glyphs sources/Bad-Italic.glyphs
    uv run scripts/derive_masters.py --replace sources/Bad.glyphs sources/Bad-Italic.glyphs

Writes every glyph in SPECS, plus a small cap for every capital, into the
normal-width masters, replacing an earlier generated version, and sets the
OpenType features and small cap kerning that use them. The derived
width and optical size masters then come from derive_masters.py.

Shapes are built in deslanted coordinates (x - y * tan(italic angle)) from the
master's own stems and outlines, and slanted back on write, so the italic
follows the upright. Symbols marked upright stay unslanted in the italic.
"""

import math
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import glyphsLib
from glyphsLib.glyphdata import get_glyph
from glyphsLib.classes import GSAnchor, GSComponent, GSFeature, GSFont, GSFontMaster, GSGlyph, GSLayer, GSNode, GSPath
from glyphsLib.types import Point

sys.path.insert(0, str(Path(__file__).parent))
from derive_masters import WeightModel, is_source, master_layer, save  # noqa: E402

Pt = tuple[float, float]
Segment = tuple  # ("line", p) | ("curve", c1, c2, p)
Contour = list[Segment]

CAP = 687
XHEIGHT = 517
FIGURES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]


# Geometry helpers ------------------------------------------------------------


def rect(x0: float, y0: float, x1: float, y1: float) -> Contour:
    """Counter-clockwise rectangle, the direction of a filled contour, whichever
    way round the corners are given."""
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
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


def arc(cx: float, cy: float, r: float, a0: float, a1: float, width: float) -> Contour:
    """A stroke of `width` along the circle of radius `r` from angle `a0` to `a1`
    (degrees, counter-clockwise), with flat ends."""
    return ring_arc(cx, cy, r + width / 2, r + width / 2, a0, a1, width, width)


def ring_arc(cx: float, cy: float, rx: float, ry: float, a0: float, a1: float, tx: float, ty: float) -> Contour:
    """A stroke along an ellipse with outer radii `rx`, `ry` from angle `a0` to `a1`
    (degrees, counter-clockwise), `tx` thick at its sides and `ty` at top and bottom,
    like a bowl with vertical stems and thinner horizontals. Flat ends."""
    pieces = math.ceil((a1 - a0) / 90)
    at = lambda rad_x, rad_y, a: (cx + rad_x * math.cos(math.radians(a)), cy + rad_y * math.sin(math.radians(a)))

    def curves(rad_x: float, rad_y: float, start: float, end: float) -> Contour:
        step = (end - start) / pieces
        k = 4 / 3 * math.tan(math.radians(step) / 4)
        out = []
        for i in range(pieces):
            u, v = start + i * step, start + (i + 1) * step
            (x0, y0), (x3, y3) = at(rad_x, rad_y, u), at(rad_x, rad_y, v)
            su, cu = math.sin(math.radians(u)), math.cos(math.radians(u))
            sv, cv = math.sin(math.radians(v)), math.cos(math.radians(v))
            out.append(("curve", (x0 - k * rad_x * su, y0 + k * rad_y * cu), (x3 + k * rad_x * sv, y3 - k * rad_y * cv), (x3, y3)))
        return out

    ix, iy = rx - tx, ry - ty
    contour = [("line", at(rx, ry, a0)), *curves(rx, ry, a0, a1), ("line", at(ix, iy, a1)), *curves(ix, iy, a1, a0)]
    return contour if area(contour) > 0 else reverse(contour)


def hollow(points: list[Pt], width: float) -> list[Contour]:
    """A closed polygon drawn as an outline `width` thick, inside its edges."""
    inner = min(stroke(points, 2 * width, closed=True), key=lambda c: abs(area(c)))  # type: ignore[arg-type]
    return [polygon(points), reverse(inner)]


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

    def anchor(self, name: str, anchor: str) -> Pt | None:
        """A deslanted anchor of a glyph in this master, if it has one."""
        layer = master_layer(self.font.glyphs[name], self.master.id)
        a = next((a for a in layer.anchors if a.name == anchor), None)
        return (a.position.x - a.position.y * self.slant, a.position.y) if a else None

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
    anchors: list[tuple[str, float, float]] = field(default_factory=list)


@dataclass
class Spec:
    name: str
    draw: Callable[[Ctx], Drawing]
    unicodes: tuple[str, ...] = ()
    italic: bool = True  # also generate in the italic source
    groups: tuple[str, str] | None = None  # left and right kerning group
    kern_like: tuple[str, str] | None = None  # take the left group of the first glyph, the right of the second


def tabular(ctx: Ctx, name: str, base: str) -> Drawing:
    """A figure centred on the shared tabular advance."""
    width, _ = tabular_metrics(ctx)
    x0, _, x1, _ = bbox(ctx.outline(base))
    drawing = Drawing(width, components=[(base, (width - (x1 - x0)) / 2 - x0, 0)])
    if base.split(".")[0] == "one":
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


def reduced_weight(ctx: Ctx, scale: float, stem: float, max_weight: float = MAX_SOURCE_WEIGHT) -> float:
    """The weight to draw from so that, scaled by `scale`, stems are `stem` of the master's."""
    return min(ctx.weight_for_stem(stem * ctx.V / scale), max_weight)


def small(
    ctx: Ctx, name: str, baseline: float,
    scale: float = SMALL_SCALE, stem: float = SMALL_STEM, pad: float = SMALL_PAD,
    max_weight: float = MAX_SOURCE_WEIGHT,
) -> Drawing:
    """The glyph scaled by `scale`, drawn from the weight whose scaled stem is `stem`
    of the master's. Past MAX_SOURCE_WEIGHT extrapolation closes the counters of
    letters like A, B and G, so Black small caps come out a little lighter than its
    lowercase."""
    contours, width = ctx.outline_at(name, reduced_weight(ctx, scale, stem, max_weight))
    contours = transform(contours, lambda p: (p[0] * scale + pad, p[1] * scale + baseline))
    return Drawing(width * scale + 2 * pad, contours)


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


# Old-style figures -----------------------------------------------------------

OLDSTYLE_SCALE = XHEIGHT / CAP
OLDSTYLE_DESCENDING = ("three", "four", "five", "seven", "nine")
OLDSTYLE_ASCENDING = ("six", "eight")
OLDSTYLE_STEM = 0.88
"""The reduced 0 1 2 at 88% of the stem: at full stem their smaller counters made
them look heavier than the other figures."""
OLDSTYLE_MAX_WEIGHT = 1100
"""0 1 2 survive extrapolation past Black, so Black gets the same 88% (weight ~1040)."""


def oldstyle(ctx: Ctx, base: str) -> Drawing:
    """0 1 2 shrink to x-height at OLDSTYLE_STEM, 3 4 5 7 9 drop so their top
    meets the x-height, 6 and 8 stay as they are."""
    figure = base.split(".")[0]
    # Outlines, not components, so the text optical size can raise them with the x-height.
    if figure in OLDSTYLE_ASCENDING:
        return Drawing(ctx.width(base), ctx.outline(base))
    if figure in OLDSTYLE_DESCENDING:
        return Drawing(ctx.width(base), move(ctx.outline(base), 0, XHEIGHT - CAP))
    return small(ctx, base, 0, scale=OLDSTYLE_SCALE, stem=OLDSTYLE_STEM, max_weight=OLDSTYLE_MAX_WEIGHT)


# Small caps -------------------------------------------------------------------

SC_SCALE = 529 / CAP
"""Small caps are capitals scaled so their flat tops meet the x-height overshoot (529)."""
SC_PAD = 18
"""Units added to each side, so small caps space a little looser than scaled capitals."""
SC_EXTRAS = [*FIGURES, "ampersand", "exclam", "exclamdown", "question", "questiondown", "percent", "perthousand"]
"""Figures and cap-height punctuation that c2sc also brings down to small cap size."""


def is_mark(name: str) -> bool:
    return get_glyph(name.split(".")[0]).category == "Mark"


def capitals(font: GSFont) -> dict[str, str]:
    """Exported capital or capital alternate -> name of its small cap: the
    lowercase name plus .sc, and .alt for an alternate (A.alt -> a.sc.alt)."""
    by_unicode = {g.unicode: g.name for g in font.glyphs if g.unicode}
    out = {}
    for g in font.glyphs:
        base, _, suffix = g.name.partition(".")
        plain = font.glyphs[base]
        if not (g.export and base[:1].isupper() and suffix in ("", "alt") and plain) or is_mark(base):
            continue
        lower = plain.unicode and chr(int(plain.unicode, 16)).lower()
        name = by_unicode.get(f"{ord(lower):04X}") if lower and len(lower) == 1 else None
        out[g.name] = f"{name or base.lower()}.sc" + (f".{suffix}" if suffix else "")
    return out


def small_cap(ctx: Ctx, cap: str, names: dict[str, str]) -> Drawing:
    """A capital at small cap size. Accented capitals become the small cap base
    plus the same accents, set as low as on the lowercase. An accent beside the
    letter instead of above or below it is scaled with the letter."""
    layer = master_layer(ctx.font.glyphs[cap], ctx.master.id)
    bases = [c for c in layer.components if not is_mark(c.name)]
    if layer.paths or len(bases) != 1 or bases[0].name not in names:
        return small(ctx, cap, 0, scale=SC_SCALE, stem=1, pad=SC_PAD)
    width = ctx.width(cap) * SC_SCALE + 2 * SC_PAD
    drawing = Drawing(width)
    for c in layer.components:
        tx, ty = c.transform[4] - c.transform[5] * ctx.slant, c.transform[5]
        if c is bases[0]:
            drawing.components.append((names[c.name], tx * SC_SCALE, ty * SC_SCALE))
            continue
        x0, y0, x1, _ = bbox(ctx.outline(c.name))
        if 0 <= y0 + ty < CAP:
            # Beside the letter, like the caron of Ľ: part of the letter, so it scales with it.
            contours, _ = ctx.outline_at(c.name, reduced_weight(ctx, SC_SCALE, 1))
            drawing.contours += transform(contours, lambda p: ((p[0] + tx) * SC_SCALE + SC_PAD, (p[1] + ty) * SC_SCALE))
            continue
        centre = (x0 + x1) / 2
        dy = ty - CAP * (1 - SC_SCALE) if y0 + ty > CAP / 2 else ty
        drawing.components.append((c.name, (tx + centre) * SC_SCALE + SC_PAD - centre, dy))
    return drawing


def small_cap_specs(font: GSFont) -> list[Spec]:
    names = capitals(font)
    specs = []
    for cap, sc in names.items():
        glyph = font.glyphs[cap]
        groups = (glyph.leftKerningGroup, glyph.rightKerningGroup)
        specs.append(Spec(sc, lambda c, cap=cap: small_cap(c, cap, names), groups=tuple(f"{g}.sc" if g else None for g in groups)))
    return specs


def small_cap_kerning(font: GSFont, masters: list[GSFontMaster], caps: list[str]) -> None:
    """Kern small caps like the capitals, scaled: with each other, with
    punctuation, and after a capital. Replaces earlier small cap pairs."""
    is_sc = lambda key: key.endswith(".sc")
    lower = {g.name for g in font.glyphs if g.name[0].islower() and get_glyph(g.name.split(".")[0]).category == "Letter"}
    left_caps = {font.glyphs[c].rightKerningGroup for c in caps} - {None}
    right_caps = {font.glyphs[c].leftKerningGroup for c in caps} - {None}
    lower_groups = {font.glyphs[n].leftKerningGroup for n in lower} | {font.glyphs[n].rightKerningGroup for n in lower}

    def side(key: str, prefix: str, cap_groups: set[str]) -> tuple[str | None, bool]:
        """(small cap key or None, whether this side is a lowercase letter)."""
        group = key[len(prefix):] if key.startswith(prefix) else None
        if group in cap_groups:
            return f"{prefix}{group}.sc", False
        return None, (group in lower_groups) if group else key in lower

    for m in masters:
        table = font.kerning.get(m.id, {})
        for left in [k for k in table if is_sc(k)]:
            del table[left]
        for row in table.values():
            for right in [k for k in row if is_sc(k)]:
                del row[right]
        added: dict[str, dict[str, int]] = {}
        for left, row in table.items():
            left_sc, left_lower = side(left, "@MMK_L_", left_caps)
            for right, value in row.items():
                right_sc, right_lower = side(right, "@MMK_R_", right_caps)
                pairs = []
                if left_sc and right_sc:
                    pairs += [(left_sc, right_sc), (left, right_sc)]
                elif left_sc and not right_lower:
                    pairs.append((left_sc, right))
                elif right_sc and not left_lower:
                    pairs.append((left, right_sc))
                for l, r in pairs:
                    if v := round(value * SC_SCALE):
                        added.setdefault(l, {})[r] = v
        for l, row in added.items():
            table.setdefault(l, {}).update(row)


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
    """Arrow pointing at `angle` degrees (0 = right), upright in the italic.
    Diagonal arrows span the cap height, centred on it."""
    vertical = angle in (90, 270)
    diagonal = angle % 90 != 0
    t = bar_thickness(ctx) * (ctx.V / ctx.H if vertical else 1)
    length = CAP if vertical else CAP * math.sqrt(2) * 0.92 if diagonal else 700
    head = 252 if diagonal else length * 0.36
    if diagonal:
        width = length / math.sqrt(2) + t + 140
        cx, cy = width / 2, CAP / 2
    elif vertical:
        width = ctx.width("plus")
        cx, cy = width / 2, CAP / 2
    else:
        width = length + 140
        cx, cy = length / 2 + 70, axis(ctx)
    c, s_ = math.cos(math.radians(angle)), math.sin(math.radians(angle))

    def at(u, v):  # u along the arrow, v across, from the centre
        return (cx + u * c - v * s_, cy + u * s_ + v * c)

    tip = length / 2 - (t / math.sqrt(2) if diagonal else 0)
    # The shaft runs into the head, past its inner corner, so no notch shows there.
    out = [stroke([at(-tip, 0), at(tip, 0)], t)]
    for sign in ((1, -1) if double else (1,)):
        p = sign * tip
        out.append(stroke([at(p - sign * head, head), at(p, 0), at(p - sign * head, -head)], t))
    return Drawing(width, out, upright=True)


ARROW_SIDE = 70
ARROW_HEAD = 252
"""Sidebearing and half-height of the arrowheads, as in the arrows above."""
ARROW_LIGATURES = [
    *(["hyphen"] * n + ["greater"] for n in (1, 2, 3)),
    *(["equal"] * n + ["greater"] for n in (1, 2, 3)),
    *(["less"] + ["hyphen"] * n for n in (1, 2, 3)),
    *(["less"] + ["hyphen"] * n + ["greater"] for n in (1, 2, 3)),
]
"""-> --> --->, => ==> ===>, <- <-- <---, <-> <--> <--->, as calt ligatures."""


ARROW_CODES = {"hyphen": "h", "equal": "e", "less": "l", "greater": "g"}


def ligature_name(parts: list[str]) -> str:
    """arrow_hhg.liga for --> and so on: spelled out, the longest names passed the
    31 characters PostScript allows."""
    return "arrow_" + "".join(ARROW_CODES[p] for p in parts) + ".liga"


def arrow_ligature(ctx: Ctx, parts: list[str]) -> Drawing:
    """One arrow as wide as the characters it replaces, so its length follows
    the count. A single glyph, so browsers draw no seams inside it."""
    width = sum(ctx.width(p) for p in parts)
    t, cy = bar_thickness(ctx), axis(ctx)
    left, right = parts[0] == "less", parts[-1] == "greater"
    # The mitred point of a 90 degree head reaches t / 2 / sin(45) past its tip.
    x0 = ARROW_SIDE + (t / math.sqrt(2) if left else 0)
    x1 = width - ARROW_SIDE - (t / math.sqrt(2) if right else 0)
    if "equal" in parts:
        bars = [bbox([c])[1::2] for c in ctx.outline("equal")]
        offsets = [((y0 + y1) / 2 - cy, y1 - y0) for y0, y1 in bars]
        head = max(ARROW_HEAD, 1.5 * max(abs(d) + h for d, h in offsets))
        # The 45 degree arms cross a bar at offset d at |d| from the tip: end the bars there.
        out = [stroke([(x0, cy + d), (x1 - (abs(d) if right else 0), cy + d)], h) for d, h in offsets]
    else:
        head = ARROW_HEAD
        out = [stroke([(x0, cy), (x1, cy)], t)]  # into the heads, past their inner corners
    if right:
        out.append(stroke([(x1 - head, cy + head), (x1, cy), (x1 - head, cy - head)], t))
    if left:
        out.append(stroke([(x0 + head, cy - head), (x0, cy), (x0 + head, cy + head)], t))
    return Drawing(width, out, upright=True)


def x_centred(ctx: Ctx, base: str) -> Drawing:
    """A math sign moved from the figures' centre to the x-height's, for use before lowercase.
    Outlines, not a component, so the text optical size raises it with the lowercase."""
    contours = ctx.outline(base)
    _, y0, _, y1 = bbox(contours)
    return Drawing(ctx.width(base), move(contours, 0, XHEIGHT / 2 - (y0 + y1) / 2))


MATH_OPS = [
    "plus", "minus", "equal", "multiply", "divide", "plusminus", "notequal",
    "less", "greater", "lessequal", "greaterequal", "approxequal",
]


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


# UI and Mac key symbols -----------------------------------------------------

SEAM = 1
"""How far a straight stroke runs into the curve it joins, so the two never share
an edge (some rasterizers draw a hairline along a shared edge)."""

ICON_SIDE = 70
ICON_STROKE_MAX = CAP * 0.2
"""Heaviest symbol stroke. Below it the stroke follows the weight; shapes that would
close up make room for it instead (see command, tab, page, shift)."""


def icon(width: float, contours: list[Contour]) -> Drawing:
    """A symbol drawn in a box from x 0 to `width`. It slants with the italic."""
    return Drawing(width + 2 * ICON_SIDE, move(contours, ICON_SIDE))


def icon_stroke(ctx: Ctx, cap: float = ICON_STROKE_MAX) -> float:
    return min((ctx.V + ctx.H) / 2, cap, ICON_STROKE_MAX)


def arrow_head_at(tip: Pt, angle: float, head: float, t: float) -> Contour:
    """Arrowhead strokes meeting at `tip`, for an arrow pointing at `angle` degrees."""
    back = math.radians(angle + 180)
    arm = lambda turn: (tip[0] + head * math.cos(back + turn), tip[1] + head * math.sin(back + turn))
    return stroke([arm(math.pi / 4), tip, arm(-math.pi / 4)], t)


def command(ctx: Ctx) -> Drawing:
    """⌘: a square whose extended sides run into four loops. It grows a little
    with the stroke, so the loops stay open in Black."""
    t = icon_stroke(ctx)
    size = CAP + t * 0.6
    r = (size - t) / 6
    t = min(t, 1.1 * r)
    a, cx, cy = 2 * r, size / 2, CAP / 2
    c = a / 2 + r
    e = c + SEAM  # into the loops, so no edge is drawn twice
    out = []
    for d in (-a / 2, a / 2):
        out.append(stroke([(cx - e, cy + d), (cx + e, cy + d)], t))
        out.append(stroke([(cx + d, cy - e), (cx + d, cy + e)], t))
    for sx in (-1, 1):
        for sy in (-1, 1):
            inward = math.degrees(math.atan2(-sy, -sx))
            out.append(arc(cx + sx * c, cy + sy * c, r, inward + 45, inward + 315, t))
    return icon(size, out)


def option(ctx: Ctx) -> Drawing:
    """⌥"""
    t = icon_stroke(ctx)
    w, h = CAP * 1.05, CAP * 0.62
    top, bottom = CAP / 2 + h / 2, CAP / 2 - h / 2
    return icon(w, [
        stroke([(0, top), (0.36 * w, top), (0.68 * w, bottom), (w, bottom)], t),
        stroke([(0.6 * w, top), (w, top)], t),
    ])


def shift_points(w: float, stem: float, bottom: float, top: float, head: float = 0.5) -> list[Pt]:
    neck = top - w * head
    return [
        (w / 2, top), (w, neck), (w / 2 + stem, neck), (w / 2 + stem, bottom),
        (w / 2 - stem, bottom), (w / 2 - stem, neck), (0, neck),
    ]


def shift(ctx: Ctx, caps_lock: bool = False) -> Drawing:
    """⇧ as a hollow arrow at the full stroke, its stem widening with the stroke
    so the counter stays open; ⇪ adds a hollow box under it, as wide as the stem."""
    w = CAP * 0.95
    # ⇪ fits an arrow and a box in the cap height, so it stays lighter in Black.
    t = icon_stroke(ctx, CAP * (0.13 if caps_lock else 0.16))
    stem = max(w * 0.2, t * 1.7)
    if not caps_lock:
        return icon(w, hollow(shift_points(w, stem, 0, CAP), t))
    # A flatter head than ⇧ leaves the arrow a stem above the box.
    box = max(CAP * 0.18, t * 2.8)
    gap = max(CAP * 0.06, t * 0.5)
    box_points = [(w / 2 - stem, 0), (w / 2 + stem, 0), (w / 2 + stem, box), (w / 2 - stem, box)]
    return icon(w, hollow(shift_points(w, stem, box + gap, CAP, head=0.4), t) + hollow(box_points, t))


def chevron(ctx: Ctx, up: bool) -> Drawing:
    """⌃ and ⌄"""
    t = icon_stroke(ctx)
    w, h = CAP * 0.72, CAP * 0.33
    cy = CAP * (0.55 if up else 0.45)
    s_ = 1 if up else -1
    return icon(w, [stroke([(0, cy - s_ * h / 2), (w / 2, cy + s_ * h / 2), (w, cy - s_ * h / 2)], t)])


def escape(ctx: Ctx) -> Drawing:
    """⎋: a circle open at the upper left, and an arrow from its centre whose head
    sits in the gap, outside the ring."""
    t = icon_stroke(ctx, CAP * 0.15)
    reach = 1.12  # tip distance from the centre, in radii
    r = (CAP - t) / (1 + reach / math.sqrt(2))
    cx, cy = CAP - r - t / 2, r + t / 2
    tip = (cx - r * reach / math.sqrt(2), cy + r * reach / math.sqrt(2))
    return icon(CAP, [
        arc(cx, cy, r, 165, 465, t),
        stroke([(cx, cy), tip], t),
        arrow_head_at(tip, 135, r * 0.5, t),
    ])


def return_key(ctx: Ctx, hooked: bool) -> Drawing:
    """⏎ (angular) and ↩ (hooked): an arrow to the left out of a line coming down or round."""
    t = icon_stroke(ctx)
    # The head grows with the stroke so it stays a head in Black, and the arrow rises to make room.
    w, head = CAP * 0.95, max(CAP * 0.27, t * 2.1)
    low = max(CAP * 0.3, head / math.sqrt(2) + t * 0.6)
    tip = (t / math.sqrt(2), low)
    if hooked:
        top = CAP * 0.86
        r = (top - low) / 2
        x = w - r - t / 2
        out = [stroke([(w * 0.4, top), (x + SEAM, top)], t), arc(x, (top + low) / 2, r, -90, 90, t), stroke([tip, (x + SEAM, low)], t)]
    else:
        out = [stroke([tip, (w - t / 2, low), (w - t / 2, CAP)], t)]
    return icon(w, out + [arrow_head_at(tip, 180, head, t)])


def delete_key(ctx: Ctx, forward: bool) -> Drawing:
    """⌫ and ⌦: a key cap pointing left (or right) with a cross in it."""
    w, cy = CAP * 1.3, CAP / 2
    point, top, bottom = CAP * 0.36, CAP * 0.86, CAP * 0.14
    t = icon_stroke(ctx, CAP * 0.13)
    cx, x = point + (w - point) / 2 - t / 4, CAP * 0.13
    out = hollow([(0, cy), (point, top), (w, top), (w, bottom), (point, bottom)], t)
    out += [stroke([(cx - x, cy - x), (cx + x, cy + x)], t), stroke([(cx - x, cy + x), (cx + x, cy - x)], t)]
    if forward:
        out = [reverse(c) for c in transform(out, lambda p: (w - p[0], p[1]))]
    return icon(w, out)


def tab(ctx: Ctx, left: bool) -> Drawing:
    """⇥ and ⇤: an arrow against a bar, wider as the stroke grows."""
    t = icon_stroke(ctx)
    w, head, cy = CAP + t * 1.5, max(CAP * 0.3, t * 2.1), CAP / 2
    tip = (w - t * 1.6 - t / math.sqrt(2), cy)
    out = [stroke([(0, cy), tip], t), arrow_head_at(tip, 0, head, t), rect(w - t, cy - head, w, cy + head)]
    if left:
        out = [reverse(c) for c in transform(out, lambda p: (w - p[0], p[1]))]
    return icon(w, out)


def eject(ctx: Ctx) -> Drawing:
    """⏏"""
    w = CAP * 0.95
    return icon(w, [polygon([(0, CAP * 0.4), (w, CAP * 0.4), (w / 2, CAP)]), rect(0, 0, w, CAP * 0.2)])


def page(ctx: Ctx, up: bool) -> Drawing:
    """⇞ and ⇟: an arrow whose shaft is crossed by two bars, hung below the head
    and spaced by the stroke. Lighter than the other symbols in Black, which has
    no room for head and bars at full stroke."""
    t = icon_stroke(ctx, CAP * 0.15)
    w = CAP * 0.72
    cx, drop = w / 2, CAP * 0.26
    tip = (cx, CAP - t / math.sqrt(2))
    bar = w * 0.3
    upper = tip[1] - drop - t * 1.2 - t / 2
    out = [stroke([(cx, 0), tip], t), arrow_head_at(tip, 90, drop * math.sqrt(2), t)]
    out += [stroke([(cx - bar, y), (cx + bar, y)], t) for y in (upper, upper - t - max(t * 0.6, CAP * 0.08))]
    if not up:
        out = [reverse(c) for c in transform(out, lambda p: (p[0], CAP - p[1]))]
    return icon(w, out)


def power(ctx: Ctx) -> Drawing:
    """⏻: a circle open at the top with a line through the gap."""
    t = icon_stroke(ctx)
    cy = CAP * 0.44
    r = cy - t / 2
    t = min(t, 0.4 * r)
    cx = r + t / 2
    return icon(2 * cx, [arc(cx, cy, r, 125, 415, t), stroke([(cx, cy), (cx, CAP)], t)])


def menu(ctx: Ctx) -> Drawing:
    """☰"""
    t = icon_stroke(ctx, CAP * 0.18)
    w = CAP * 0.95
    return icon(w, [rect(0, y - t / 2, w, y + t / 2) for y in (CAP * 0.15, CAP / 2, CAP * 0.85)])


def midline_ellipsis(ctx: Ctx) -> Drawing:
    """⋯: the ellipsis raised to the math axis."""
    contours = ctx.outline("ellipsis")
    _, y0, _, y1 = bbox(contours)
    return Drawing(ctx.width("ellipsis"), move(contours, 0, axis(ctx) - (y0 + y1) / 2))


def star(ctx: Ctx, filled: bool) -> Drawing:
    """★ and ☆: five points, the inner radius 45% of the outer."""
    r = CAP * 0.54
    cx, cy = r, CAP / 2 - r * (1 - math.cos(math.radians(36))) / 2
    points = [
        (cx + rad * math.cos(math.radians(90 + 36 * i)), cy + rad * math.sin(math.radians(90 + 36 * i)))
        for i in range(10)
        for rad in [r if i % 2 == 0 else r * 0.45]
    ]
    return icon(2 * r, [polygon(points)] if filled else hollow(points, icon_stroke(ctx, CAP * 0.09)))


# Math sign widths ---------------------------------------------------------------

MATH_WIDTH_GLYPHS = ("minus", "equal", "notequal", "multiply", "divide", "less", "greater")
"""Drawn math signs set to the advance of the plus, so they line up in tables.
The generated ones (± ¬ ≈ ≤ ≥) take their width from these."""


def equal_math_widths(ctx: Ctx) -> None:
    width = ctx.width("plus")
    for name in MATH_WIDTH_GLYPHS:
        if not ctx.font.glyphs[name]:
            continue
        layer = master_layer(ctx.font.glyphs[name], ctx.master.id)
        dx = round((width - layer.width) / 2)
        for path in layer.paths:
            for node in path.nodes:
                node.position = Point(node.position.x + dx, node.position.y)
        for component in layer.components:
            component.transform = (*component.transform[:4], component.transform[4] + dx, component.transform[5])
        for anchor in layer.anchors:
            anchor.position = Point(anchor.position.x + dx, anchor.position.y)
        layer.width = width


# Accents and combining marks ---------------------------------------------------

ASCENDER = 699


def add_anchors(ctx: Ctx) -> None:
    """Give every drawn letter a top and bottom anchor it lacks, so accented
    composites and the mark feature can place marks on it. The top anchor sits
    over the highest ink (the stem of J and h, the middle of O), at cap height,
    x-height or the top of the ascender; the bottom one under the middle of the
    baseline ink."""
    for glyph in ctx.font.glyphs:
        layer = master_layer(glyph, ctx.master.id)
        if not (glyph.export and layer.paths and get_glyph(glyph.name.split(".")[0]).category == "Letter"):
            continue
        have = {a.name for a in layer.anchors}
        points = [s[-1] for c in ctx.outline(glyph.name) for s in c]
        top, bottom = max(p[1] for p in points), min(p[1] for p in points)
        for name in [n for n in ("top", "bottom") if n not in have]:
            if name == "top":
                xs = [x for x, y in points if y >= top - 1]
                y = CAP if glyph.name[0].isupper() else XHEIGHT if top < 600 else top
            else:
                xs = [x for x, y in points if abs(y) <= 1] or [x for x, y in points if y <= bottom + 1]
                y = 0
            x = (min(xs) + max(xs)) / 2
            layer.anchors.append(GSAnchor(name, Point(round(x + y * ctx.slant), round(y))))


def mark_anchor(ctx: Ctx, mark: str, side: str) -> Pt:
    """Where a mark attaches (its _top or _bottom anchor). A mark drawn without
    one gets it from a composite that already places it on the same side."""
    if found := ctx.anchor(mark, f"_{side}"):
        return found
    for glyph in ctx.font.glyphs:
        components = master_layer(glyph, ctx.master.id).components
        uses = [c for c in components if c.name == mark]
        if len(components) != 2 or not uses or (uses[0].transform[5] > 0) == (side == "bottom"):
            continue
        base = next(c.name for c in components if c.name != mark)
        if at := ctx.anchor(base, side):
            tx, ty = uses[0].transform[4] - uses[0].transform[5] * ctx.slant, uses[0].transform[5]
            return at[0] - tx, at[1] - ty
    raise ValueError(f"no {side} anchor for {mark}")


def accented(ctx: Ctx, base: str, mark: str, side: str = "top") -> Drawing:
    """Base plus mark, anchor on anchor."""
    (bx, by), (mx, my) = ctx.anchor(base, side), mark_anchor(ctx, mark, side)
    return Drawing(ctx.width(base), components=[(base, 0, 0), (mark, bx - mx, by - my)])


def combining(ctx: Ctx, accent: str, side: str) -> Drawing:
    """The spacing accent as a zero-width mark centred on its anchor, with a top
    anchor of its own so another mark can stack on it (mkmk)."""
    ax, ay = mark_anchor(ctx, accent, side)
    anchors = [(f"_{side}", 0, ay)]
    if side == "top" and (top := ctx.anchor(accent, "top")):
        anchors.append(("top", top[0] - ax, top[1]))
    return Drawing(0, components=[(accent, -ax, 0)], anchors=anchors)


COMBINING = {
    "gravecomb": ("grave", "0300", "top"),
    "acutecomb": ("acute", "0301", "top"),
    "circumflexcomb": ("circumflex", "0302", "top"),
    "tildecomb": ("tilde", "0303", "top"),
    "macroncomb": ("macron", "0304", "top"),
    "brevecomb": ("breve", "0306", "top"),
    "dieresiscomb": ("dieresis", "0308", "top"),
    "ringcomb": ("ring", "030A", "top"),
    "hungarumlautcomb": ("hungarumlaut", "030B", "top"),
    "caroncomb": ("caron", "030C", "top"),
    "cedillacomb": ("cedilla", "0327", "bottom"),
    "ogonekcomb": ("ogonek", "0328", "bottom"),
}
"""Combining marks U+0300 to U+0328, made from the spacing accents (the comma
below, U+0326, is drawn). With them, decomposed text (as in macOS file names)
composes to the accented letters."""

COMMA = "commaaccentcomb"
ACCENTED = [
    ("Ccircumflex", "C", "circumflex", "0108"), ("ccircumflex", "c", "circumflex", "0109"),
    ("Cdotaccent", "C", "dotaccent", "010A"), ("cdotaccent", "c", "dotaccent", "010B"),
    ("Ebreve", "E", "breve", "0114"), ("ebreve", "e", "breve", "0115"),
    ("Gcircumflex", "G", "circumflex", "011C"), ("gcircumflex", "g", "circumflex", "011D"),
    ("Gdotaccent", "G", "dotaccent", "0120"), ("gdotaccent", "g", "dotaccent", "0121"),
    ("Hcircumflex", "H", "circumflex", "0124"), ("hcircumflex", "h", "circumflex", "0125"),
    ("Itilde", "I", "tilde", "0128"), ("itilde", "idotless", "tilde", "0129"),
    ("Ibreve", "I", "breve", "012C"), ("ibreve", "idotless", "breve", "012D"),
    ("Jcircumflex", "J", "circumflex", "0134"), ("jcircumflex", "jdotless", "circumflex", "0135"),
    ("Lcommaaccent", "L", COMMA, "013B"), ("lcommaaccent", "l", COMMA, "013C"),
    ("Obreve", "O", "breve", "014E"), ("obreve", "o", "breve", "014F"),
    ("Scircumflex", "S", "circumflex", "015C"), ("scircumflex", "s", "circumflex", "015D"),
    ("Utilde", "U", "tilde", "0168"), ("utilde", "u", "tilde", "0169"),
    ("Ubreve", "U", "breve", "016C"), ("ubreve", "u", "breve", "016D"),
    ("Scommaaccent", "S", COMMA, "0218"), ("scommaaccent", "s", COMMA, "0219"),
    ("Tcommaaccent", "T", COMMA, "021A"), ("tcommaaccent", "t", COMMA, "021B"),
    # Dutch IJ with acute (locl NLD), no code points of their own
    ("Jacute", "J", "acute", None), ("jacute", "jdotless", "acute", None),
]
BELOW = {COMMA, "cedilla", "ogonek"}


def accented_spec(name: str, base: str, mark: str, unicode: str | None) -> Spec:
    side = "bottom" if mark in BELOW else "top"
    return Spec(name, lambda c: accented(c, base, mark, side), (unicode,) if unicode else (), kern_like=(base, base))


# Extended Latin ------------------------------------------------------------------


def crossbar(ctx: Ctx) -> tuple[float, float]:
    """How far the crossbar of f reaches past its stem, left and right."""
    stem, bar = sorted(ctx.outline("f"), key=lambda c: abs(area(c)), reverse=True)[:2]
    bx0, _, bx1, _ = bbox([bar])
    xs = [p[0] for p in ends(stem) if abs(p[1]) <= 1]
    return min(xs) - bx0, bx1 - max(xs)


def stem_at_baseline(ctx: Ctx, name: str, right: bool = False) -> tuple[float, float]:
    """x range of the leftmost (or rightmost) stem where it stands on the baseline."""
    xs = sorted(p[0] for c in ctx.outline(name) for p in ends(c) if abs(p[1]) <= 1)
    edge = xs[-1] if right else xs[0]
    return (edge - ctx.V, edge) if right else (edge, edge + ctx.V)


def barred(ctx: Ctx, base: str, y: float, left: float, right: float, pad: tuple[float, float] = (0, 0)) -> Drawing:
    """Base crossed by a horizontal bar centred at `y`, from `left` to `right`,
    with `pad` added to the left and right side, so the bar keeps clear of the neighbours."""
    bar = rect(left + pad[0], y - ctx.H / 2, right + pad[0], y + ctx.H / 2)
    return Drawing(ctx.width(base) + sum(pad), [bar], components=[(base, pad[0], 0)])


def h_bar(ctx: Ctx, capital: bool) -> Drawing:
    """Ħ with a bar across both stems above the crossbar, ħ with an f crossbar
    on its ascender."""
    base = "H" if capital else "h"
    x0, _, x1, top = bbox(ctx.outline(base))
    if capital:
        reach = CAP * 0.05
        return barred(ctx, base, CAP * 0.78, x0 - reach, x1 + reach, (reach, reach))
    left, right = crossbar(ctx)
    y = (XHEIGHT + top) / 2 + ctx.H / 2
    return barred(ctx, base, y, x0 - left, x0 + ctx.V + right, (max(0, left - x0 + 30), 0))


def t_bar(ctx: Ctx, capital: bool) -> Drawing:
    """Ŧ with a bar across the stem at half the cap height, ŧ with a second
    crossbar under its own."""
    if capital:
        s0, s1 = stem_at_baseline(ctx, "T")
        reach = CAP * 0.17
        return barred(ctx, "T", CAP * 0.45, s0 - reach, s1 + reach)
    bar = min(ctx.outline("t"), key=lambda c: abs(area(c)))
    return Drawing(ctx.width("t"), move([bar], 0, -XHEIGHT * 0.38), components=[("t", 0, 0)])


def l_dot(ctx: Ctx, capital: bool) -> Drawing:
    """Ŀ with the middle dot inside the L at cap centre, ŀ with the dot after the l."""
    dot = "periodcentered.case" if capital else "periodcentered"
    d0, _, d1, _ = bbox(ctx.outline(dot))
    if capital:
        s0, s1 = stem_at_baseline(ctx, "L")
        return Drawing(ctx.width("L"), components=[("L", 0, 0), (dot, s1 + (d1 - d0) * 0.7 - d0, 0)])
    tighten = d0 * 0.3
    width = ctx.width("l") + ctx.width(dot) - 2 * tighten
    return Drawing(width, components=[("l", 0, 0), (dot, ctx.width("l") - tighten, 0)])


def catalan_dot(ctx: Ctx, case: bool) -> Drawing:
    """The middle dot of l·l, with tighter sides so the pair stays together."""
    dot = "periodcentered.case" if case else "periodcentered"
    d0, _, d1, _ = bbox(ctx.outline(dot))
    side = d0 * 0.35
    return Drawing(d1 - d0 + 2 * side, components=[(dot, side - d0, 0)])


def pair(ctx: Ctx, first: str, second: str) -> Drawing:
    """Two glyphs set side by side as one: IJ, ij, ŉ."""
    return Drawing(ctx.width(first) + ctx.width(second), components=[(first, 0, 0), (second, ctx.width(first), 0)])


def eng(ctx: Ctx, base: str) -> Drawing:
    """Ŋ and ŋ: the right stem runs down into the hook of the j. The j is cut
    off well inside the stem, so its flat top does not show."""
    hook = ctx.outline("jdotless")
    stub = XHEIGHT * 0.4
    hook = transform(hook, lambda p: (p[0], stub if p[1] >= XHEIGHT - 1 else p[1]))
    j_right = max(p[0] for c in ctx.outline("jdotless") for p in ends(c) if p[1] >= XHEIGHT - 1)
    _, right = stem_at_baseline(ctx, base, right=True)
    return Drawing(ctx.width(base), move(hook, right - j_right), components=[(base, 0, 0)])


def long_s(ctx: Ctx) -> Drawing:
    """ſ: the f without its crossbar."""
    return Drawing(ctx.width("f"), [max(ctx.outline("f"), key=lambda c: abs(area(c)))])


def kra(ctx: Ctx) -> Drawing:
    """ĸ: the small cap K, whose stems already match the lowercase."""
    return Drawing(ctx.width("k.sc"), components=[("k.sc", 0, 0)])


def cap_sharp_s(ctx: Ctx) -> Drawing:
    """ẞ: a stem with a flat top, a diagonal down to the waist and a bowl below
    it, open towards the stem at the baseline. As wide as the B."""
    x0, _, x1, _ = bbox(ctx.outline("B"))
    w, V, H = x1 - x0, ctx.V, ctx.H
    waist = CAP * 0.56
    top_end = x0 + w * 0.8
    bowl_x = max(x0 + w * 0.42, x0 + V * 2.3)  # the open foot needs room beside the stem
    foot = x0 + V + max(V * 0.6, 40)
    waist_x = max(x0 + w * 0.3, x0 + V * 1.3)  # where the diagonal meets the bowl
    extra = max(0, bowl_x + V + CAP * 0.12 - x1)  # keep the bowl's counter open
    x1 += extra
    run = top_end - waist_x
    slope = math.hypot(run, CAP - waist) / (CAP - waist)
    thick = (V + H) / 2 * slope  # horizontal thickness of the diagonal
    return Drawing(ctx.width("B") + extra, [
        rect(x0, 0, x0 + V, CAP),
        rect(x0, CAP - H, top_end, CAP),
        polygon([(top_end - thick, CAP), (top_end, CAP), (waist_x + thick, waist), (waist_x, waist)]),
        rect(waist_x, waist - H, bowl_x + 1, waist),
        ring_arc(bowl_x, waist / 2, x1 - bowl_x, waist / 2, -90, 90, V, H),
        rect(foot, 0, bowl_x + 1, H),
    ])


# Greek, math and letterlike symbols -------------------------------------------------


def omega(ctx: Ctx) -> Drawing:
    """Ω: a ring open at the bottom, standing on two feet."""
    x0, _, x1, _ = bbox(ctx.outline("O"))
    cx = (x0 + x1) / 2
    top = max(p[1] for c in ctx.outline("O") for p in ends(c))
    rx, cy = (x1 - x0) / 2 * 0.92, CAP * 0.56
    ry = top - cy
    a = 62  # the ring ends this many degrees below its centre line
    out = [ring_arc(cx, cy, rx, ry, -a, 180 + a, ctx.V, ctx.H)]
    end_y = cy - ry * math.sin(math.radians(a))
    foot = (x1 - x0) * 0.2
    for side in (-1, 1):
        outer = cx + side * rx * math.cos(math.radians(a))
        inner = cx + side * (rx - ctx.V) * math.cos(math.radians(a))
        lo, hi = sorted((outer + side * foot, inner))
        out.append(rect(lo, 0, hi, ctx.H))
        out.append(rect(min(outer, inner), 0, max(outer, inner), end_y + ctx.H))
    return Drawing(ctx.width("O"), out)


def pi(ctx: Ctx) -> Drawing:
    """π: two stems under a bar at x-height, as wide as the n."""
    x0, _, x1, _ = bbox(ctx.outline("n"))
    inset = (x1 - x0) * 0.12
    return Drawing(ctx.width("n"), [
        rect(x0 - inset * 0.5, XHEIGHT - ctx.H, x1 + inset * 0.5, XHEIGHT),
        rect(x0 + inset, 0, x0 + inset + ctx.V, XHEIGHT),
        rect(x1 - inset - ctx.V, 0, x1 - inset, XHEIGHT),
    ])


def flipped(ctx: Ctx, base: str) -> Drawing:
    """The glyph flipped top to bottom around its x-height centre: λ from y."""
    flip = transform(ctx.outline(base), lambda p: (p[0], XHEIGHT - p[1]))
    return Drawing(ctx.width(base), [reverse(c) for c in flip])


def integral(ctx: Ctx) -> Drawing:
    """∫: a stem from below the baseline to above cap height, hooked at both ends."""
    t = (ctx.V + ctx.H) / 2
    r = max(CAP * 0.12, t * 1.1)
    bottom, top = -150, CAP + 60
    xs = 70 + r + t / 2
    return Drawing(2 * xs, [
        rect(xs - t / 2, bottom + r, xs + t / 2, top - r),
        arc(xs + r, top - r - t / 2, r, 20, 180, t),
        arc(xs - r, bottom + r + t / 2, r, 200, 360, t),
    ])


def estimated(ctx: Ctx) -> Drawing:
    """℮: a round e as tall as the capitals, its bar across the whole bowl."""
    r = CAP / 2
    cx, cy = 70 + r, CAP / 2
    return Drawing(2 * r + 140, [
        ring_arc(cx, cy, r, r, 0, 325, ctx.V, ctx.H),
        rect(cx - r + ctx.V / 2, cy - ctx.H / 2, cx + r, cy + ctx.H / 2),
    ])


def litre(ctx: Ctx) -> Drawing:
    """ℓ: a narrow loop on a stem that turns right at the foot."""
    V, H = ctx.V, ctx.H
    # The loop's counter keeps at least 9% and 13% of the cap height open in Black.
    rx, ry = max(CAP * 0.15, V + CAP * 0.09), max(CAP * 0.26, H + CAP * 0.13)
    rf = max(CAP * 0.18, V * 1.15)
    xs = 50 + rx  # stem centre
    loop_bottom = ASCENDER - 2 * ry
    fx = xs - V / 2 + rf
    return Drawing(fx + rf * 0.5 + 50, [
        ellipse(xs, ASCENDER - ry, rx, ry),
        ellipse(xs, ASCENDER - ry, rx - V, ry - H, filled=False),
        rect(xs - V / 2, rf - SEAM, xs + V / 2, loop_bottom + H / 2),
        ring_arc(fx, rf, rf, rf, 180, 300, V, H),
    ])


def figure_dash(ctx: Ctx) -> Drawing:
    """‒ as wide as the tabular figures."""
    width, side = tabular_metrics(ctx)
    _, y0, _, y1 = bbox(ctx.outline("endash"))
    return Drawing(width, [rect(side, y0, width - side, y1)])


def bullet_operator(ctx: Ctx) -> Drawing:
    _, y0, _, y1 = bbox(ctx.outline("periodcentered"))
    return Drawing(ctx.width("periodcentered"), components=[("periodcentered", 0, axis(ctx) - (y0 + y1) / 2)])


def lozenge(ctx: Ctx) -> Drawing:
    """◊: an outlined diamond, taller than wide."""
    r = CAP * 0.33
    cx, cy = 70 + r * 0.75, CAP / 2
    points = [(cx, cy - r * 1.3), (cx + r * 0.75, cy), (cx, cy + r * 1.3), (cx - r * 0.75, cy)]
    return Drawing(r * 1.5 + 140, hollow(points, ring_stroke(ctx, r * 0.75)))


# Currency ----------------------------------------------------------------------------


def ruble(ctx: Ctx) -> Drawing:
    """₽: the P with its bowl line run out to the left and a bar under the bowl."""
    contours = ctx.outline("P")
    x0, _, x1, _ = bbox(contours)
    bowl_bottom = min(p[1] for c in contours for p in ends(c) if p[0] > x0 + ctx.V + 5)
    reach = CAP * 0.13
    pad = max(0, reach + 40 - x0)
    y = CAP * 0.2
    return Drawing(ctx.width("P") + pad, [
        rect(x0 - reach + pad, bowl_bottom, x0 + ctx.V + pad, bowl_bottom + ctx.H),
        rect(x0 - reach + pad, y, x0 + (x1 - x0) * 0.62 + pad, y + ctx.H),
    ], components=[("P", pad, 0)])


def won(ctx: Ctx) -> Drawing:
    """₩: the W with two bars."""
    x0, _, x1, _ = bbox(ctx.outline("W"))
    reach = CAP * 0.03
    bars = [rect(x0, y - ctx.H / 2, x1 + 2 * reach, y + ctx.H / 2) for y in (CAP * 0.4, CAP * 0.62)]
    return Drawing(ctx.width("W") + 2 * reach, bars, components=[("W", reach, 0)])


def dong(ctx: Ctx) -> Drawing:
    """₫: đ over a line."""
    x0, _, x1, _ = bbox(ctx.outline("dcroat"))
    return Drawing(ctx.width("dcroat"), [rect(x0, -110 - ctx.H, x1, -110)], components=[("dcroat", 0, 0)])


def lira(ctx: Ctx) -> Drawing:
    """₺: a stem crossed by two rising bars, its foot running right and up into a curve."""
    V, H = ctx.V, ctx.H
    x0, w = 60, CAP * 0.6 + V * 1.2  # wider with the stem, so the curve stays open
    xs = x0 + w * 0.2
    r = min(CAP * 0.46, x0 + w - xs - V)
    cx = x0 + w - r
    rise = CAP * 0.06
    out = [
        rect(xs, 0, xs + V, CAP),
        rect(xs, 0, cx + 1, H),
        ring_arc(cx, r, r, r, -90, 0, V, H),
    ]
    for y in (CAP * 0.36, CAP * 0.57):
        out.append(stroke([(xs - w * 0.18, y - rise), (xs + V + w * 0.3, y + rise)], H))
    return Drawing(w + 2 * x0, out)


def rupee(ctx: Ctx) -> Drawing:
    """₹: two bars across the top, a bowl hanging from the first, and a leg
    from the bowl's foot down to the right."""
    V, H = ctx.V, ctx.H
    x0, w = 50, CAP * 0.66 + V * 1.2
    x1 = x0 + w
    low = CAP * 0.4
    r = (CAP - low) / 2
    cx = x1 - r
    leg = V * 1.15
    start = x0 + w * 0.18
    return Drawing(w + 2 * x0, [
        rect(x0, CAP - H, x1, CAP),
        rect(x0, CAP * 0.72 - H, x1, CAP * 0.72),
        ring_arc(cx, low + r, r, r, -90, 90, V, H),
        rect(x0, low, cx + 1, low + H),
        polygon([(start, low + H), (start + leg, low + H), (x1, 0), (x1 - leg, 0)]),
    ])


CASE_GLYPHS = [
    "hyphen", "uni2010", "endash", "emdash", "parenleft", "parenright", "bracketleft", "bracketright",
    "braceleft", "braceright", "guilsinglleft", "guilsinglright", "guillemetleft", "guillemetright",
    "bullet", "periodcentered", "at",
]
CONTEXT_CASE_GLYPHS = [*CASE_GLYPHS, "colon", "asterisk"]
"""Glyphs calt switches to their case form beside capitals and lining figures."""


def case_form(ctx: Ctx, base: str) -> Drawing:
    """The glyph moved to centre on cap height instead of the lowercase."""
    _, y0, _, y1 = bbox(ctx.outline(base))
    return Drawing(ctx.width(base), components=[(base, 0, round(CAP / 2 - (y0 + y1) / 2))])


SUPERIOR_UNICODES = ["2070", "00B9", "00B2", "00B3", "2074", "2075", "2076", "2077", "2078", "2079"]

SPECS: list[Spec] = [
    *(Spec(f"{f}.tf", lambda c, f=f: tabular(c, f"{f}.tf", f)) for f in FIGURES),
    Spec("zero.zero.tf", lambda c: tabular(c, "zero.zero.tf", "zero.zero"), italic=False),
    *(Spec(f"{f}.osf", lambda c, f=f: oldstyle(c, f)) for f in FIGURES),
    Spec("zero.zero.osf", lambda c: oldstyle(c, "zero.zero"), italic=False),
    *(Spec(f"{f}.tosf", lambda c, f=f: tabular(c, f"{f}.tosf", f"{f}.osf")) for f in FIGURES),
    Spec("zero.zero.tosf", lambda c: tabular(c, "zero.zero.tosf", "zero.zero.osf"), italic=False),
    # Latin-1 and punctuation
    Spec("uni2010", lambda c: shifted(c, "hyphen", 0), ("2010",)),
    *(Spec(f"{f}superior", lambda c, f=f: small(c, f, SUPERIOR_BASELINE), (u,)) for f, u in zip(FIGURES, SUPERIOR_UNICODES)),
    *(Spec(f"{f}inferior", lambda c, f=f: shifted(c, f"{f}superior", INFERIOR_BASELINE - SUPERIOR_BASELINE), (f"208{i}",)) for i, f in enumerate(FIGURES)),
    *(Spec(f"{f}.numr", lambda c, f=f: shifted(c, f"{f}superior", 0)) for f in FIGURES),
    *(Spec(f"{f}.dnom", lambda c, f=f: shifted(c, f"{f}superior", -SUPERIOR_BASELINE)) for f in FIGURES),
    *(Spec(f"{n}.sc", lambda c, n=n: small(c, n, 0, scale=SC_SCALE, stem=1, pad=SC_PAD)) for n in SC_EXTRAS),
    Spec("zero.zero.sc", lambda c: small(c, "zero.zero", 0, scale=SC_SCALE, stem=1, pad=SC_PAD), italic=False),
    Spec("fraction", fraction_slash, ("2044",)),
    Spec("onequarter", lambda c: vulgar(c, "one", "four"), ("00BC",)),
    Spec("onehalf", lambda c: vulgar(c, "one", "two"), ("00BD",)),
    Spec("threequarters", lambda c: vulgar(c, "three", "four"), ("00BE",)),
    Spec("ordfeminine", lambda c: ordinal(c, "a"), ("00AA",)),
    Spec("ordmasculine", lambda c: ordinal(c, "o"), ("00BA",)),
    Spec("plusminus", plusminus, ("00B1",)),
    Spec("logicalnot", logicalnot, ("00AC",)),
    Spec("currency", currency, ("00A4",)),
    Spec("mu", micro, ("00B5", "03BC")),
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
    Spec("increment", increment, ("2206", "0394")),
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
    Spec("uni2196", lambda c: arrow(c, 135), ("2196",)),
    Spec("uni2197", lambda c: arrow(c, 45), ("2197",)),
    Spec("uni2198", lambda c: arrow(c, 315), ("2198",)),
    Spec("uni2199", lambda c: arrow(c, 225), ("2199",)),
    # UI and Mac key symbols
    Spec("uni2318", command, ("2318",)),
    Spec("uni2325", option, ("2325",)),
    Spec("uni21E7", shift, ("21E7",)),
    Spec("uni21EA", lambda c: shift(c, caps_lock=True), ("21EA",)),
    Spec("uni2303", lambda c: chevron(c, up=True), ("2303",)),
    Spec("uni2304", lambda c: chevron(c, up=False), ("2304",)),
    Spec("uni238B", escape, ("238B",)),
    Spec("uni23CE", lambda c: return_key(c, hooked=False), ("23CE",)),
    Spec("uni21A9", lambda c: return_key(c, hooked=True), ("21A9",)),
    Spec("uni232B", lambda c: delete_key(c, forward=False), ("232B",)),
    Spec("uni2326", lambda c: delete_key(c, forward=True), ("2326",)),
    Spec("uni21E5", lambda c: tab(c, left=False), ("21E5",)),
    Spec("uni21E4", lambda c: tab(c, left=True), ("21E4",)),
    Spec("uni23CF", eject, ("23CF",)),
    Spec("uni21DE", lambda c: page(c, up=True), ("21DE",)),
    Spec("uni21DF", lambda c: page(c, up=False), ("21DF",)),
    Spec("uni23FB", power, ("23FB",)),
    Spec("uni2630", menu, ("2630",)),
    Spec("uni22EF", midline_ellipsis, ("22EF",)),
    Spec("uni2605", lambda c: star(c, filled=True), ("2605",)),
    Spec("uni2606", lambda c: star(c, filled=False), ("2606",)),
    # Contextual forms
    Spec("colon.case", lambda c: case_form(c, "colon")),
    Spec("asterisk.case", lambda c: case_form(c, "asterisk")),
    *(Spec(f"{n}.lc", lambda c, n=n: x_centred(c, n), italic=n != "notequal") for n in MATH_OPS),  # the italic has no ≠
    *(Spec(ligature_name(parts), lambda c, parts=parts: arrow_ligature(c, parts)) for parts in ARROW_LIGATURES),
    # Combining marks and accented letters
    *(Spec(n, lambda c, a=a, side=side: combining(c, a, side), (u,)) for n, (a, u, side) in COMBINING.items()),
    *(accented_spec(*entry) for entry in ACCENTED),
    # Extended Latin
    Spec("Hbar", lambda c: h_bar(c, capital=True), ("0126",), kern_like=("H", "H")),
    Spec("hbar", lambda c: h_bar(c, capital=False), ("0127",), kern_like=("h", "h")),
    Spec("Tbar", lambda c: t_bar(c, capital=True), ("0166",), kern_like=("T", "T")),
    Spec("tbar", lambda c: t_bar(c, capital=False), ("0167",), kern_like=("t", "t")),
    Spec("Ldot", lambda c: l_dot(c, capital=True), ("013F",), kern_like=("L", "L")),
    Spec("ldot", lambda c: l_dot(c, capital=False), ("0140",), kern_like=("l", "periodcentered")),
    Spec("periodcentered.loclCAT", lambda c: catalan_dot(c, case=False)),
    Spec("periodcentered.loclCAT.case", lambda c: catalan_dot(c, case=True)),
    Spec("IJ", lambda c: pair(c, "I", "J"), ("0132",), kern_like=("I", "J")),
    Spec("ij", lambda c: pair(c, "i", "j"), ("0133",), kern_like=("i", "j")),
    Spec("napostrophe", lambda c: pair(c, "quoteright", "n"), ("0149",), kern_like=("quoteright", "n")),
    Spec("Eng", lambda c: eng(c, "N"), ("014A",), kern_like=("N", "N")),
    Spec("eng", lambda c: eng(c, "n"), ("014B",), kern_like=("n", "n")),
    Spec("longs", long_s, ("017F",), kern_like=("f", "f")),
    Spec("Germandbls", cap_sharp_s, ("1E9E",), kern_like=("B", "B")),
    Spec("i.loclTRK", lambda c: Drawing(c.width("i"), components=[("i", 0, 0)]), kern_like=("i", "i")),
    # Greek, math and letterlike symbols
    Spec("Omega", omega, ("03A9", "2126"), kern_like=("O", "O")),
    Spec("pi", pi, ("03C0",)),
    Spec("lambda", lambda c: flipped(c, "y"), ("03BB",), italic=False, kern_like=("y", "y")),  # the italic has no Λ either
    Spec("integral", integral, ("222B",)),
    Spec("divisionslash", lambda c: shifted(c, "slash", 0), ("2215",)),
    Spec("bulletoperator", bullet_operator, ("2219",)),
    Spec("lozenge", lozenge, ("25CA",)),
    Spec("numero", lambda c: pair(c, "N", "ordmasculine"), ("2116",)),
    Spec("estimated", estimated, ("212E",)),
    Spec("uni2113", litre, ("2113",)),
    *(Spec(n, lambda c, a=a, b=b: vulgar(c, a, b), (u,)) for n, a, b, u in [
        ("onethird", "one", "three", "2153"), ("twothirds", "two", "three", "2154"),
        ("oneeighth", "one", "eight", "215B"), ("threeeighths", "three", "eight", "215C"),
        ("fiveeighths", "five", "eight", "215D"), ("seveneighths", "seven", "eight", "215E"),
    ]),
    # Currency
    Spec("ruble", ruble, ("20BD",)),
    Spec("won", won, ("20A9",)),
    Spec("dong", dong, ("20AB",)),
    Spec("liraTurkish", lira, ("20BA",)),
    Spec("rupeeIndian", rupee, ("20B9",)),
    # Punctuation and spaces
    Spec("uni2011", lambda c: shifted(c, "hyphen", 0), ("2011",)),
    Spec("figuredash", figure_dash, ("2012",)),
    Spec("uni2015", lambda c: shifted(c, "emdash", 0), ("2015",)),
    Spec("apostrophemod", lambda c: shifted(c, "quoteright", 0), ("02BC",)),
    Spec("figurespace", lambda c: Drawing(tabular_metrics(c)[0]), ("2007",)),
    Spec("punctuationspace", lambda c: Drawing(c.width("period")), ("2008",)),
    Spec("thinspace", lambda c: Drawing(200), ("2009",)),  # a fifth of the em; the hair space a tenth
    Spec("hairspace", lambda c: Drawing(100), ("200A",)),
    Spec("zerowidthspace", lambda c: Drawing(0), ("200B",)),
]

LATE_SPECS: list[Spec] = [
    Spec("kgreenlandic", kra, ("0138",), kern_like=("k.sc", "k.sc")),
]
"""Glyphs built from the small caps, so they are written after them."""

ALTERNATE_FEATURES = [
    "locl", "smcp", "c2sc", "ss01", "ss02", "ss03", "ss04", "cv01", "cv02", "cv03", "cv04", "cv05",
    "zero", "tnum", "onum", "lnum", "case", "sups", "subs", "numr", "dnom",
]
"""Features whose single substitutions aalt collects, for the glyph alternates panel of design apps."""


def cls(names: list[str], suffix: str = "") -> str:
    return "[" + " ".join(n + suffix for n in names) + "]"


SUPERIORS = [f"{f}superior" for f in FIGURES]
INFERIORS = [f"{f}inferior" for f in FIGURES]


def features(font: GSFont, italic: bool) -> dict[str, list[str]]:
    """Features this script owns. A line is kept only when every glyph it names
    is in the source, so the italic simply leaves out what it has no glyphs for."""
    alts = lambda first: [g.name[:-4] for g in font.glyphs if g.name.endswith(".alt") and g.name[0] == first and g.export]
    caps = capitals(font)
    lower = {sc[:-3]: sc for sc in caps.values() if font.glyphs[sc[:-3]]}
    lower |= {"idotless": "i.sc", "jdotless": "j.sc", "i.loclTRK": "idotaccent.sc"}
    lower.pop("germandbls", None)  # ß becomes SS in small caps, below
    # smcp and c2sc run before the stylistic sets (see FIRST), which then swap the
    # small caps for their alternates. Alternates set some other way get the plain small cap.
    with_alts = lambda m: {f"{n}.alt": sc for n, sc in m.items() if font.glyphs[f"{n}.alt"]} | m
    sub_map = lambda m: [f"sub {n} by {sc};" for n, sc in with_alts(m).items()]
    def alternates(bases: list[str]) -> list[str]:
        return [f"sub {b} by {b}.alt;" for b in bases] + [f"sub {caps[b]} by {caps[b + '.alt']};" for b in bases if b + ".alt" in caps]
    def variant(label: str, bases: list[str]) -> list[str]:
        return [f'cvParameters {{ FeatUILabelNameID {{ name "{label}"; }}; }};', *alternates(bases)]
    def stylistic_set(label: str, bases: list[str]) -> list[str]:
        return [f'featureNames {{\nname "{label}";\n}};', *alternates(bases)]
    a_label = "Double-story a" if italic else "Single-story a"
    lining = [f for f in [*FIGURES, "zero.zero"] if font.glyphs[f]]
    top_marks = ["dotaccentcomb", *(n for n, (_, _, side) in COMBINING.items() if side == "top")]
    return {
        "ccmp": [
            "lookup ccmp_soft_dot {",
            f"@CombiningTopAccents = {cls(top_marks)};",
            "lookupflag UseMarkFilteringSet @CombiningTopAccents;",
            "sub i' @CombiningTopAccents by idotless;",
            "sub j' @CombiningTopAccents by jdotless;",
            "} ccmp_soft_dot;",
        ],
        "locl": [
            "script latn;",
            *(line for lang in ("ROM", "MOL") for line in (
                f"language {lang};",
                "sub [Scedilla scedilla Tcedilla tcedilla] by [Scommaaccent scommaaccent Tcommaaccent tcommaaccent];",
            )),
            "language CAT;",
            "sub l periodcentered' l by periodcentered.loclCAT;",
            "sub L periodcentered' L by periodcentered.loclCAT.case;",
            "language NLD;",
            "sub iacute j' by jacute;",
            "sub Iacute J' by Jacute;",
            # Turkish i keeps its dot in small caps (smcp maps i.loclTRK to the İ small cap).
            *(line for lang in ("TRK", "AZE", "CRT") for line in (f"language {lang};", "sub i by i.loclTRK;")),
        ],
        "lnum": [
            f"sub {cls(lining, '.osf')} by {cls(lining)};",
            f"sub {cls(lining, '.tosf')} by {cls(lining, '.tf')};",
        ],
        "ss01": stylistic_set(a_label, alts("a")),
        "ss02": stylistic_set("Alternate W", ["W"]),
        "ss03": stylistic_set("Alternate B and G", ["B", "G"]),
        "ss04": stylistic_set("A without crossbar", alts("A")),
        "zero": ["sub zero by zero.zero;", "sub zero.tf by zero.zero.tf;", "sub zero.sc by zero.zero.sc;"],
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
        "onum": [
            f"sub {cls(FIGURES)} by {cls(FIGURES, '.osf')};",
            f"sub {cls(FIGURES, '.tf')} by {cls(FIGURES, '.tosf')};",
            "sub zero.zero by zero.zero.osf;",
            "sub zero.zero.tf by zero.zero.tosf;",
        ],
        "smcp": sub_map(lower) + ["sub germandbls by s.sc s.sc;"],
        "c2sc": sub_map(caps) + [f"sub {cls(SC_EXTRAS)} by {cls(SC_EXTRAS, '.sc')};"],
        "calt": contextual(font, caps),
        "cv01": variant(a_label, alts("a")),
        "cv02": variant("Alternate W", ["W"]),
        "cv03": variant("Alternate B", ["B"]),
        "cv04": variant("Alternate G", ["G"]),
        "cv05": variant("A without crossbar", alts("A")),
    }


def contextual(font: GSFont, caps: dict[str, str]) -> list[str]:
    """calt, in lookups that run in this order:

    1. Arrows: -> --> --->, => ==> ===>, <- <-- <---, <-> <--> <---> become one
       ligature glyph each, as wide as the characters they replace.
    2. Beside capitals and lining figures, with no lowercase neighbour, dashes,
       brackets, @, bullets, : and * take their case form: (SEMI) S@N 12:34 3*9 3-8.
    3. A math sign, or a run of them, before lowercase moves to the x-height
       centre: +8 but +x, and both signs of x<=y.
    """
    exists = lambda names: [n for n in names if font.glyphs[n]]
    letter = lambda n: get_glyph(n.split(".")[0]).category == "Letter"
    x_height = {"sc", "osf", "tosf"}
    lower = [
        g.name for g in font.glyphs
        if g.export and (g.name[0].islower() and letter(g.name) or x_height & set(g.name.split(".")[1:]))
    ]
    upper = exists([*caps, *FIGURES, *(f"{f}.tf" for f in FIGURES), "zero.zero", "zero.zero.tf"])
    case = exists(CONTEXT_CASE_GLYPHS)
    dash = "[hyphen hyphen.case]"
    return [
        f"@calt_upper = {cls(upper)};",
        f"@calt_lower = {cls(lower)};",
        "lookup calt_arrows {",
        # Longest first, so --> is not taken as - and ->.
        *(
            f"sub {' '.join(dash if p == 'hyphen' else p for p in parts)} by {ligature_name(parts)};"
            for parts in sorted(ARROW_LIGATURES, key=len, reverse=True)
        ),
        "} calt_arrows;",
        "lookup calt_case {",
        f"ignore sub @calt_lower {cls(case)}';",
        f"ignore sub {cls(case)}' @calt_lower;",
        f"sub @calt_upper {cls(case)}' by {cls(case, '.case')};",
        f"sub {cls(case)}' @calt_upper by {cls(case, '.case')};",
        "} calt_case;",
        "lookup calt_math {",
        # Right to left, so a run like <= before a letter moves as one.
        f"rsub {cls(exists(MATH_OPS))}' [@calt_lower {' '.join(f'{n}.lc' for n in exists(MATH_OPS))}] by {cls(exists(MATH_OPS), '.lc')};",
        "} calt_math;",
    ]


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
    for name, x, y in drawing.anchors:
        layer.anchors.append(GSAnchor(name, Point(round(x + y * slant), round(y))))
    glyph.layers.append(layer)


LANGUAGES = ("ROM", "MOL", "CAT", "NLD", "TRK", "AZE", "CRT")
"""Languages with their own forms in locl."""
LABELS = ("featureNames", "cvParameters", "lookup ", "} ", "script ", "language ", "lookupflag ")
"""Lines kept without checking glyph names: UI labels, lookup brackets and the
script and language statements of locl."""
FIRST = ("aalt", "ccmp", "locl", "smcp", "c2sc")
"""Features that must come first, in this order: aalt by the spec, locl before
smcp so Turkish i finds its small cap, and the stylistic sets and character
variants act on small caps only if those exist by then."""
LAST = ("calt",)
"""calt reads what the figure features made, so it runs after onum."""


def set_features(font: GSFont, italic: bool) -> None:
    keywords = {"sub", "rsub", "by", "ignore", "lookup"}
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
    systems = ["DFLT dflt", "latn dflt", *(f"latn {lang}" for lang in LANGUAGES)]
    prefix = next(p for p in font.featurePrefixes if p.name == "Languagesystems")
    prefix.code = "\n".join(f"languagesystem {s};" for s in systems)
    present = {f.name for f in font.features}
    aalt = "\n".join(f"feature {tag};" for tag in ALTERNATE_FEATURES if tag in present)
    if existing := next((f for f in font.features if f.name == "aalt"), None):
        existing.code = aalt
    else:
        font.features.append(GSFeature(name="aalt", code=aalt))
    first = [f for tag in FIRST for f in font.features if f.name == tag]
    last = [f for tag in LAST for f in font.features if f.name == tag]
    font.features = first + [f for f in font.features if f.name not in FIRST + LAST] + last


def group_kerning(font: GSFont, masters: list[GSFontMaster]) -> None:
    """Kern every glyph that has no kerning group on that side through a group of
    its own, and drop group pairs under KERN_MIN in every master. A pair of a group and a
    lone glyph compiles to one pair per member of the group; a pair of two groups
    to one class pair, which is what keeps GPOS small."""
    attr = {"L": "rightKerningGroup", "R": "leftKerningGroup"}
    for side in attr:
        taken = {getattr(g, attr[side]) for g in font.glyphs}
        keys = {k for table in font.kerning.values() for k in (table if side == "L" else (r for row in table.values() for r in row))}
        for name in keys - taken:
            if (glyph := font.glyphs[name]) and not getattr(glyph, attr[side]):
                setattr(glyph, attr[side], name)
    size = {side: Counter(getattr(g, attr[side]) for g in font.glyphs) for side in attr}

    def key(name: str, side: str) -> str:
        """A glyph alone in a group named after it is kerned through that group."""
        glyph = font.glyphs[name]
        if glyph and getattr(glyph, attr[side]) == name and size[side][name] == 1:
            return f"@MMK_{side}_{name}"
        return name

    for mid in list(font.kerning):
        font.kerning[mid] = {
            key(left, "L"): {key(right, "R"): value for right, value in row.items()}
            for left, row in font.kerning[mid].items()
        }
    # Only group pairs: a small exception still overrides a larger group value.
    tables = [font.kerning.get(m.id, {}) for m in masters]
    pairs = {(l, r) for t in tables for l, row in t.items() for r in row if l[0] == r[0] == "@"}
    for left, right in pairs:
        if all(abs(t.get(left, {}).get(right, 0)) < KERN_MIN for t in tables):
            for t in tables:
                t.get(left, {}).pop(right, None)
    for t in tables:
        for left in [l for l, row in t.items() if not row]:
            del t[left]


KERN_MIN = 5
"""Kerning values below this, in every master, are noise and get dropped."""


def generate(font: GSFont, specs: list[Spec], masters: list[GSFontMaster], make_ctx: Callable[[GSFontMaster], Ctx]) -> list[GSGlyph]:
    """Add the glyphs of `specs` and draw them in every master."""
    glyphs = {}
    for spec in specs:
        glyph = GSGlyph(spec.name)
        glyph.export = True
        if spec.unicodes:
            glyph.unicodes = list(spec.unicodes)
        if spec.groups:
            glyph.leftKerningGroup, glyph.rightKerningGroup = spec.groups
        if spec.kern_like:
            glyph.leftKerningGroup = font.glyphs[spec.kern_like[0]].leftKerningGroup
            glyph.rightKerningGroup = font.glyphs[spec.kern_like[1]].rightKerningGroup
        font.glyphs.append(glyph)
        glyphs[spec.name] = glyph
    for m in masters:
        ctx = make_ctx(m)
        for spec in specs:
            write_layer(ctx, glyphs[spec.name], spec.draw(ctx))
    return list(glyphs.values())


def main() -> None:
    for path in map(Path, sys.argv[1:]):
        font = glyphsLib.GSFont(path)
        italic = bool(font.masters[0].italicAngle)
        keep = lambda specs: [s for s in specs if s.italic or not italic]
        old_small_caps = small_cap_specs(font)
        for name in {s.name for s in SPECS + LATE_SPECS + old_small_caps}:
            if font.glyphs[name]:
                del font.glyphs[name]
        normal = [m for m in font.masters if is_source(m)]
        group_kerning(font, normal)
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
        make_ctx = lambda m: Ctx(font, m, model, stems, hstems)
        for m in normal:
            add_anchors(make_ctx(m))
            equal_math_widths(make_ctx(m))
        # In three passes: small caps need the capitals drawn first, and ĸ the small caps.
        passes = [keep(SPECS), lambda: small_cap_specs(font), keep(LATE_SPECS)]
        generated: list[GSGlyph] = []
        for specs in passes:
            generated += generate(font, specs() if callable(specs) else specs, normal, make_ctx)
        # Glyphs in the derived masters are rebuilt by derive_masters.py; drop stale layers.
        normal_ids = {m.id for m in normal}
        for glyph in generated:
            glyph.layers = [l for l in glyph.layers if l.layerId in normal_ids]
        small_cap_kerning(font, normal, list(capitals(font)))
        set_features(font, italic)
        save(font, path)
        print(f"{path}: {len(generated)} glyphs")


if __name__ == "__main__":
    main()
