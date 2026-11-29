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


SPECS: list[Spec] = [
    *(Spec(f"{f}.tf", lambda c, f=f: tabular(c, f"{f}.tf", f)) for f in FIGURES),
    Spec("zero.zero.tf", lambda c: tabular(c, "zero.zero.tf", "zero.zero"), italic=False),
]

FEATURES: dict[str, list[str]] = {
    "zero": ["sub zero by zero.zero;", "sub zero.tf by zero.zero.tf;"],
    "tnum": [
        "sub [zero one two three four five six seven eight nine] by "
        "[zero.tf one.tf two.tf three.tf four.tf five.tf six.tf seven.tf eight.tf nine.tf];",
        "sub zero.zero by zero.zero.tf;",
    ],
}
"""Features this script owns. A line is kept only when every glyph it names is in
the source, so the italic simply leaves out what it has no glyphs for."""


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


def set_features(font: GSFont) -> None:
    keywords = {"sub", "by", "ignore", "lookup", "featureNames", "name"}
    for tag, lines in FEATURES.items():
        kept = []
        for line in lines:
            names = set(re.findall(r"(?<![@\w.\"])[A-Za-z][\w.]*", line.split('"')[0])) - keywords
            if line.startswith("featureNames") or all(font.glyphs[n] for n in names):
                kept.append(line)
        existing = next((f for f in font.features if f.name == tag), None)
        body = "\n".join(kept)
        if not any(not l.startswith("featureNames") for l in kept):
            if existing:
                font.features.remove(existing)
        elif existing:
            existing.code = body
        else:
            font.features.append(GSFeature(name=tag, code=body))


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
        set_features(font)
        save(font, path)
        print(f"{path}: {len(specs)} glyphs")


if __name__ == "__main__":
    main()
