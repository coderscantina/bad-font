"""Derive condensed masters from the normal-width masters of a Glyphs source.

    uv run scripts/derive_width.py sources/Bad.glyphs sources/Bad-Italic.glyphs

For every normal master this adds a condensed master at the same weight, plus
SemiCondensed and Condensed instances. Plain horizontal scaling would thin the
vertical stems and leave the horizontals alone, so each condensed glyph mixes
two interpolations of the existing masters:

- x coordinates come from a heavier (or lighter) weight, then get scaled down,
  chosen so that after scaling both the vertical stems and the overall width
  hit their targets
- y coordinates come from the master's own weight, so horizontal stems and all
  vertical metrics stay untouched

Italic masters are deslanted before the mix and slanted back afterwards, so the
slant angle survives. Afterwards each condensed outline gets two clean-ups:
smooth nodes whose tangent the mix bent get their handles realigned, and
handles at curve extremes grow by CURVE_TENSION so rounds get straighter sides.
Dense glyphs listed in GLYPH_WIDTH_RATIO condense less, so their counters stay
open.

This is a starting point for the condensed design, not the finished thing. Look
at it by eye and edit it in Glyphs. Running it again only works with --replace,
which throws away the condensed masters, including any manual edits to them.
"""

import argparse
import copy
import math
import uuid
from bisect import bisect_right
from pathlib import Path

import glyphsLib
from glyphsLib.classes import GSFont, GSFontMaster, GSInstance, GSLayer
from glyphsLib.types import Point

CONDENSED = 75
SEMICONDENSED = 87.5
NORMAL = 100

WIDTH_RATIO = 0.78
"""Average lowercase advance of a condensed master relative to its normal master."""

CURVE_TENSION = 1.12
"""Handle lengths at curve extremes grow by this factor, so condensed rounds get
straighter sides instead of reading as squeezed ovals."""

GLYPH_WIDTH_RATIO = {name: 0.86 for name in ("percent", "perthousand", "at", "copyright", "registered", "OE", "oe")}
"""Dense glyphs whose counters close up at the full ratio; they condense less."""

STEM_KEEP = {100: 0.97, 400: 0.93, 900: 0.85}
"""Condensed vertical stem relative to normal, per master weight. Heavier
condensed weights get thinner verticals to keep their counters open."""

WIDTH_NAMES = {CONDENSED: "Condensed", SEMICONDENSED: "SemiCondensed"}


class WeightModel:
    """Piecewise-linear interpolation across the normal masters by weight,
    extrapolating past the first and last master."""

    def __init__(self, font: GSFont, masters: list[GSFontMaster]):
        self.font = font
        self.masters = sorted(masters, key=lambda m: m.axes[0])
        self.weights = [m.axes[0] for m in self.masters]

    def factors(self, weight: float) -> dict[str, float]:
        """Master id -> interpolation factor for a weight."""
        i = min(max(bisect_right(self.weights, weight) - 1, 0), len(self.weights) - 2)
        lo, hi = self.weights[i], self.weights[i + 1]
        t = (weight - lo) / (hi - lo)
        return {self.masters[i].id: 1 - t, self.masters[i + 1].id: t}

    def value(self, weight: float, of: dict[str, float]) -> float:
        return sum(f * of[mid] for mid, f in self.factors(weight).items())


def master_layer(glyph, master_id: str) -> GSLayer:
    return next(l for l in glyph.layers if l.layerId == master_id)


def stem(font: GSFont, master: GSFontMaster, slant: float) -> float:
    """Vertical stem width, measured on the deslanted l."""
    layer = master_layer(font.glyphs["l"], master.id)
    xs = [n.position.x - n.position.y * slant for p in layer.paths for n in p.nodes]
    return max(xs) - min(xs)


def lowercase_advance(font: GSFont, master_id: str) -> float:
    return sum(master_layer(font.glyphs[c], master_id).width for c in "abcdefghijklmnopqrstuvwxyz") / 26


def solve(model: WeightModel, weight: float, stems: dict[str, float], advances: dict[str, float], width_ratio: float) -> tuple[float, float]:
    """Find the x weight and x scale so both stem and width land on target."""
    target_stem = model.value(weight, stems) * STEM_KEEP[weight]
    target_advance = model.value(weight, advances) * width_ratio
    goal = target_stem / target_advance
    ratio = lambda w: model.value(w, stems) / model.value(w, advances)
    lo, hi = min(model.weights) - 1000, max(model.weights) + 1000
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if ratio(mid) < goal else (lo, mid)
    x_weight = (lo + hi) / 2
    return x_weight, target_stem / model.value(x_weight, stems)


def mix_point(xs: dict[str, tuple[float, float]], y: float, x_factors: dict[str, float], scale: float, slant: float) -> tuple[float, float]:
    """x from the x weight (deslanted, scaled, reslanted on the final y), y as given."""
    x = sum(f * (xs[mid][0] - xs[mid][1] * slant) for mid, f in x_factors.items())
    return round(x * scale + y * slant), y


def derive_layer(glyph, model: WeightModel, base: GSFontMaster, new_id: str, x_factors: dict, scale: float, slant: float) -> GSLayer:
    source = master_layer(glyph, base.id)
    layer = copy.deepcopy(source, {id(glyph): glyph, id(model.font): model.font})
    layer.layerId = new_id
    layer.associatedMasterId = new_id
    layer._background = None
    layer.backgroundImage = None
    layer.guides = []
    others = {mid: master_layer(glyph, mid) for mid in x_factors}
    if not all(compatible(source, other) for other in others.values()):
        # Only non-exported helper glyphs are incompatible; a plain squeeze is enough for them.
        print(f"    {glyph.name}: masters are incompatible, squeezed instead")
        others, x_factors, scale = {base.id: source}, {base.id: 1.0}, WIDTH_RATIO

    for p, path in enumerate(layer.paths):
        for n, node in enumerate(path.nodes):
            xs = {mid: tuple(l.paths[p].nodes[n].position) for mid, l in others.items()}
            node.position = mix_point(xs, node.position.y, x_factors, scale, slant)
    for a, anchor in enumerate(layer.anchors):
        xs = {mid: tuple(_anchor(l, anchor.name).position) for mid, l in others.items()}
        anchor.position = Point(*mix_point(xs, anchor.position.y, x_factors, scale, slant))
    for c, component in enumerate(layer.components):
        xs = {mid: tuple(l.components[c].transform[4:6]) for mid, l in others.items()}
        tx, ty = mix_point(xs, component.transform[5], x_factors, scale, slant)
        component.transform = (*component.transform[:4], tx, ty)
    for path in layer.paths:
        smooth_corners(path)
        tighten_curves(path, slant)
    layer.width = round(scale * sum(f * l.width for mid, f in x_factors.items() for l in [others[mid]]))
    return layer


def smooth_corners(path) -> None:
    """Mixing x and y from different weights can bend the tangent at a smooth
    node. Put its handles back on one line, keeping their lengths."""
    nodes = path.nodes
    for i, node in enumerate(nodes):
        if not node.smooth or node.type == "offcurve":
            continue
        prev, next_ = nodes[i - 1], nodes[(i + 1) % len(nodes)]
        if prev.type == "offcurve" and next_.type == "offcurve":
            tangent = _unit(next_, node) - _unit(prev, node)
            _place(prev, node, -tangent)
            _place(next_, node, tangent)
        elif prev.type == "offcurve" or next_.type == "offcurve":
            # Curve meets line: the handle continues the line through the node.
            handle, line = (prev, next_) if prev.type == "offcurve" else (next_, prev)
            _place(handle, node, -_unit(line, node))


def tighten_curves(path, slant: float) -> None:
    """Lengthen handles that leave an on-curve point horizontally or (in the
    deslanted design) vertically."""
    nodes = path.nodes
    count = len(nodes)
    upright = lambda n: (n.position.x - n.position.y * slant, n.position.y)
    for i, node in enumerate(nodes):
        if node.type != "offcurve":
            continue
        for anchor_index in (i - 1, (i + 1) % count):
            anchor = nodes[anchor_index]
            if anchor.type == "offcurve":
                continue
            (hx, hy), (ax, ay) = upright(node), upright(anchor)
            dx, dy = hx - ax, hy - ay
            vertical, horizontal = abs(dx) < 1 and dy, abs(dy) < 1 and dx
            if not (vertical or horizontal):
                continue
            # The other handle of the same segment caps how far this one may grow.
            ox, oy = upright(nodes[(i + 1) % count] if anchor_index == i - 1 else nodes[i - 1])
            room = abs(ox - ax) if horizontal else abs(oy - ay)
            grow = min(CURVE_TENSION, 0.95 * room / abs(dx if horizontal else dy))
            if grow > 1:
                px, py = node.position.x - anchor.position.x, node.position.y - anchor.position.y
                node.position = Point(round(anchor.position.x + px * grow), round(anchor.position.y + py * grow))
            break


def _unit(point, origin) -> complex:
    d = complex(point.position.x - origin.position.x, point.position.y - origin.position.y)
    return d / abs(d) if d else 0j


def _place(handle, node, direction: complex) -> None:
    if not direction:
        return
    length = math.hypot(handle.position.x - node.position.x, handle.position.y - node.position.y)
    target = complex(node.position.x, node.position.y) + direction / abs(direction) * length
    handle.position = Point(round(target.real), round(target.imag))


def compatible(a: GSLayer, b: GSLayer) -> bool:
    return (
        [len(p.nodes) for p in a.paths] == [len(p.nodes) for p in b.paths]
        and [c.name for c in a.components] == [c.name for c in b.components]
        and {x.name for x in a.anchors} == {x.name for x in b.anchors}
    )


def _anchor(layer: GSLayer, name: str):
    return next(a for a in layer.anchors if a.name == name)


def derive_kerning(font: GSFont, x_factors: dict[str, float], scale: float) -> dict:
    tables = {mid: font.kerning.get(mid, {}) for mid in x_factors}
    lefts = {left for t in tables.values() for left in t}
    kerning = {}
    for left in sorted(lefts):
        rights = {right for t in tables.values() for right in t.get(left, {})}
        row = {}
        for right in sorted(rights):
            value = scale * sum(f * tables[mid].get(left, {}).get(right, 0) for mid, f in x_factors.items())
            if round(value):
                row[right] = round(value)
        if row:
            kerning[left] = row
    return kerning


def add_condensed_master(font: GSFont, model: WeightModel, base: GSFontMaster, stems: dict, advances: dict) -> GSFontMaster:
    weight = base.axes[0]
    slant = math.tan(math.radians(base.italicAngle or 0))
    mixes = {}
    for ratio in {WIDTH_RATIO, *GLYPH_WIDTH_RATIO.values()}:
        x_weight, scale = solve(model, weight, stems, advances, ratio)
        mixes[ratio] = (model.factors(x_weight), scale)
        print(f"  {base.name} at {ratio:.0%} width: x from weight {x_weight:.0f}, scaled {scale:.3f}")
    x_factors, scale = mixes[WIDTH_RATIO]

    master = copy.deepcopy(base, {id(font): font})
    master.id = str(uuid.uuid4()).upper()
    master.axes = [weight, CONDENSED]
    master.name = f"Condensed {base.name}".replace(" Regular", "")
    stem_factor = scale * model.value(x_weight, stems) / stems[base.id]
    master.verticalStems = [round(s * stem_factor) for s in base.verticalStems]
    master.userData = {}
    master.guides = []
    font.masters.append(master)

    for glyph in font.glyphs:
        glyph_factors, glyph_scale = mixes[GLYPH_WIDTH_RATIO.get(glyph.name, WIDTH_RATIO)]
        glyph.layers.append(derive_layer(glyph, model, base, master.id, glyph_factors, glyph_scale, slant))
    font.kerning[master.id] = derive_kerning(font, x_factors, scale)
    return master


def add_width_instances(font: GSFont) -> None:
    normal = [i for i in font.instances if i.axes[1] == NORMAL]
    for width in (SEMICONDENSED, CONDENSED):
        prefix = WIDTH_NAMES[width]
        for source in normal:
            instance = GSInstance()
            style = source.name
            weight_name = style.replace(" Italic", "").replace("Italic", "Regular")
            instance.name = f"{prefix} {style}".replace(" Regular", "")
            instance.axes = [source.axes[0], width]
            instance.weight = source.weight
            instance.width = prefix
            instance.isItalic = source.isItalic
            instance.isBold = source.isBold
            instance.linkStyle = " ".join([prefix] + ([] if weight_name in ("Regular", "Bold") else [weight_name]))
            font.instances.append(instance)


def remove_condensed(font: GSFont) -> None:
    ids = {m.id for m in font.masters if m.axes[1] != NORMAL}
    font.masters = [m for m in font.masters if m.id not in ids]
    for glyph in font.glyphs:
        glyph.layers = [l for l in glyph.layers if l.layerId not in ids and l.associatedMasterId not in ids]
    for mid in ids:
        font.kerning.pop(mid, None)
    font.instances = [i for i in font.instances if i.axes[1] == NORMAL]


def save(font: GSFont, path: Path) -> None:
    font.save(path)
    # glyphsLib writes an empty crop for background images, which Glyphs reads as "show nothing".
    path.write_text(path.read_text().replace('crop = "{{0, 0}, {0, 0}}";\n', ""))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("sources", nargs="+", type=Path)
    parser.add_argument("--replace", action="store_true", help="drop existing condensed masters first")
    args = parser.parse_args()

    for path in args.sources:
        font = glyphsLib.GSFont(path)
        if any(m.axes[1] != NORMAL for m in font.masters):
            if not args.replace:
                raise SystemExit(f"{path} already has condensed masters; pass --replace to regenerate them")
            remove_condensed(font)
        print(path)
        normal = list(font.masters)
        model = WeightModel(font, normal)
        slant = math.tan(math.radians(normal[0].italicAngle or 0))
        stems = {m.id: stem(font, m, slant) for m in normal}
        advances = {m.id: lowercase_advance(font, m.id) for m in normal}
        for base in normal:
            add_condensed_master(font, model, base, stems, advances)
        add_width_instances(font)
        save(font, path)


if __name__ == "__main__":
    main()
