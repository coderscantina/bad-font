"""Derive the width and optical size masters from the source masters of a Glyphs file.

    uv run scripts/derive_masters.py --replace sources/Bad.glyphs sources/Bad-Italic.glyphs

The source masters are the normal-width display masters (Thin, Regular, Black).
Everything else is derived from them and replaced on every run.

Width: for every source master this adds one master per entry in MASTER_WIDTHS at
the same weight, plus a named instance for every width in INSTANCE_WIDTHS. Plain
horizontal scaling would change the vertical stems and leave the horizontals
alone, so each derived glyph mixes two interpolations of the existing masters:

- x coordinates come from a heavier weight scaled down (condensed) or a lighter
  weight scaled up (expanded), chosen so that after scaling both the vertical
  stems and the overall width hit their targets
- y coordinates come from the master's own weight, so horizontal stems and all
  vertical metrics stay untouched

Italic masters are deslanted before the mix and slanted back afterwards, so the
slant angle survives. Afterwards each derived outline gets two clean-ups:
smooth nodes whose tangent the mix bent get their handles realigned, and in
condensed masters handles at curve extremes grow (see curve_tension) so rounds
get straighter sides. DENSE_GLYPHS condense less, so their counters stay open.

Optical size: every display master (source and width) gets a text twin at
opsz TEXT, drawn from a slightly heavier weight of the same width (TEXT_WEIGHT_GAIN),
so light weights keep their stems at small sizes. Its lowercase, small caps and
old-style figures are TEXT_XHEIGHT taller between baseline and x-height, with
ascenders, descenders and capitals unchanged, marks above the lowercase moved up
to match, and every spacing glyph gets TEXT_SPACING more on each side.
Browsers pick the text master for small sizes on their own (font-optical-sizing).

This is a starting point, not the finished thing. Look at it by eye and edit it
in Glyphs. Running it again only works with --replace, which throws away the
derived masters, including any manual edits to them.
"""

import argparse
import copy
import math
import uuid
from bisect import bisect_right
from pathlib import Path

import glyphsLib
from glyphsLib.classes import GSFont, GSFontMaster, GSInstance, GSLayer
from glyphsLib.glyphdata import get_glyph
from glyphsLib.types import Point

NORMAL = 100
DISPLAY, TEXT = 32, 14
"""opsz of the source design and of its text twin, in CSS px."""
AXES = [{"Name": "Weight", "Tag": "wght"}, {"Name": "Width", "Tag": "wdth"}, {"Name": "Optical Size", "Tag": "opsz"}]

TEXT_XHEIGHT = 1.08
"""x-height of the text master relative to display: 517 becomes 558."""
TEXT_SPACING = 20
"""Units added to each side of every spacing glyph in the text master at normal width."""
TEXT_WEIGHT_GAIN = {100: 40, 400: 20, 900: 0}
"""Weight added to the text twin of each source weight. Thin gains the most, about
15% more stem; Black gains nothing, so its counters stay open."""
XHEIGHT_TOP = 529  # x-height with overshoot
ASCENT_REF = 760  # above this, lowercase stays where it is

MASTER_WIDTHS = {50: 0.55, 150: 1.45}
"""wdth of each derived master -> its average lowercase advance relative to normal.
Widths between interpolate; a master at 75 moved outlines by a median of 3 units
and cost 17% of the web font."""

INSTANCE_WIDTHS = {
    50: "UltraCondensed", 62.5: "ExtraCondensed", 75: "Condensed", 87.5: "SemiCondensed",
    112.5: "SemiExpanded", 125: "Expanded", 150: "ExtraExpanded",
}
"""Named widths: the OS/2 width classes, which are also the CSS font-stretch keywords."""

STEM_KEEP = {
    50: {100: 0.94, 400: 0.82, 900: 0.58},
    150: {100: 1.03, 400: 1.07, 900: 1.15},
}
"""Derived vertical stem relative to normal, per master width and weight.
Condensed weights thin out, the heavier the more, so their counters stay open;
expanded ones get slightly heavier verticals."""

DENSE_GLYPHS = ("percent", "perthousand", "at", "copyright", "registered", "OE", "oe")
DENSE_RESPONSE = 0.64
"""Dense glyphs close up at the full ratio, so they condense only this share of it."""


def curve_tension(ratio: float) -> float:
    """Handle growth at curve extremes: condensed rounds get straighter sides
    instead of reading as squeezed ovals. Expanded rounds stay as they are."""
    return 1 + min(0.2, 0.55 * (1 - ratio)) if ratio < 1 else 1.0


def glyph_ratio(name: str, ratio: float) -> float:
    return 1 - (1 - ratio) * DENSE_RESPONSE if name in DENSE_GLYPHS and ratio < 1 else ratio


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


def solve(model: WeightModel, weight: float, stems: dict[str, float], advances: dict[str, float], width_ratio: float, keep: float) -> tuple[float, float]:
    """Find the x weight and x scale so both stem and width land on target."""
    target_stem = model.value(weight, stems) * keep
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


def derive_layer(glyph, model: WeightModel, base: GSFontMaster, new_id: str, x_factors: dict, scale: float, slant: float, tension: float) -> GSLayer:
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
        others, x_factors = {base.id: source}, {base.id: 1.0}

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
        tighten_curves(path, slant, tension)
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


def tighten_curves(path, slant: float, tension: float) -> None:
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
            grow = min(tension, 0.95 * room / abs(dx if horizontal else dy))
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


def master_id(font: GSFont, master: GSFontMaster) -> str:
    """The same id on every run, so regenerating only changes what really changed."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"bad/{font.familyName}/{master.name}/{master.axes}")).upper()


def add_width_master(font: GSFont, model: WeightModel, base: GSFontMaster, width: float, stems: dict, advances: dict) -> GSFontMaster:
    weight = base.axes[0]
    ratio = MASTER_WIDTHS[width]
    slant = math.tan(math.radians(base.italicAngle or 0))
    mixes = {}
    for r in {ratio, glyph_ratio(DENSE_GLYPHS[0], ratio)}:
        x_weight, scale = solve(model, weight, stems, advances, r, STEM_KEEP[width][weight])
        mixes[r] = (model.factors(x_weight), scale)
        print(f"  {base.name} at {r:.0%} width: x from weight {x_weight:.0f}, scaled {scale:.3f}")
    x_factors, scale = mixes[ratio]

    master = copy.deepcopy(base, {id(font): font})
    master.axes = [weight, width, DISPLAY]
    master.name = f"{INSTANCE_WIDTHS[width]} {base.name}".replace(" Regular", "")
    master.id = master_id(font, master)
    stem_factor = scale * sum(f * stems[mid] for mid, f in x_factors.items()) / stems[base.id]
    master.verticalStems = [round(s * stem_factor) for s in base.verticalStems]
    master.userData = {}
    master.guides = []
    font.masters.append(master)

    for glyph in font.glyphs:
        glyph_factors, glyph_scale = mixes[glyph_ratio(glyph.name, ratio)]
        glyph.layers.append(
            derive_layer(glyph, model, base, master.id, glyph_factors, glyph_scale, slant, curve_tension(ratio))
        )
    font.kerning[master.id] = derive_kerning(font, x_factors, scale)
    return master


def add_width_instances(font: GSFont) -> None:
    normal = [i for i in font.instances if i.axes[1] == NORMAL]
    for width, prefix in INSTANCE_WIDTHS.items():
        for source in normal:
            instance = GSInstance()
            style = source.name
            weight_name = style.replace(" Italic", "").replace("Italic", "Regular")
            instance.name = f"{prefix} {style}".replace(" Regular", "")
            instance.axes = [source.axes[0], width, DISPLAY]
            instance.weight = source.weight
            instance.width = prefix
            instance.isItalic = source.isItalic
            instance.isBold = source.isBold
            instance.linkStyle = " ".join([prefix] + ([] if weight_name in ("Regular", "Bold") else [weight_name]))
            font.instances.append(instance)


def opsz(m) -> float:
    return m.axes[2] if len(m.axes) > 2 else DISPLAY


def is_source(m) -> bool:
    return m.axes[1] == NORMAL and opsz(m) == DISPLAY


def remove_derived(font: GSFont) -> None:
    ids = {m.id for m in font.masters if not is_source(m)}
    font.masters = [m for m in font.masters if m.id not in ids]
    for glyph in font.glyphs:
        glyph.layers = [l for l in glyph.layers if l.layerId not in ids and l.associatedMasterId not in ids]
    for mid in ids:
        font.kerning.pop(mid, None)
    font.instances = [i for i in font.instances if i.axes[1] == NORMAL]


X_HEIGHT_SUFFIXES = ("sc", "osf", "tosf", "lc")
"""Glyphs that follow the x-height like the lowercase: small caps, old-style figures
and the math signs centred on the x-height."""


def is_lowercase(name: str) -> bool:
    if set(name.split(".")[1:]) & set(X_HEIGHT_SUFFIXES):
        return True
    info = get_glyph(name.split(".")[0])
    return info.category == "Letter" and info.subCategory is None and bool(info.unicode) and chr(int(info.unicode, 16)).islower()


def is_mark(name: str) -> bool:
    return get_glyph(name.split(".")[0]).category == "Mark"


def text_y(y: float) -> float:
    """Raise the lowercase: scale up to the x-height, then ease back to ASCENT_REF."""
    if y <= 0:
        return y
    if y <= XHEIGHT_TOP:
        return y * TEXT_XHEIGHT
    if y <= ASCENT_REF:
        t = (y - XHEIGHT_TOP) / (ASCENT_REF - XHEIGHT_TOP)
        return XHEIGHT_TOP * TEXT_XHEIGHT + t * (ASCENT_REF - XHEIGHT_TOP * TEXT_XHEIGHT)
    return y


def blend_layer(glyph, source: GSLayer, factors: dict[str, float]) -> GSLayer:
    """A copy of source with its outline, anchors, components and width
    interpolated across the given masters."""
    layer = copy.deepcopy(source, {id(glyph): glyph, id(glyph.parent): glyph.parent})
    others = {mid: master_layer(glyph, mid) for mid in factors}
    if not all(compatible(source, other) for other in others.values()):
        return layer
    mix = lambda pick: tuple(sum(f * v for f, v in zip(factors.values(), values)) for values in zip(*(pick(l) for l in others.values())))
    for p, path in enumerate(layer.paths):
        for n, node in enumerate(path.nodes):
            node.position = Point(*mix(lambda l: l.paths[p].nodes[n].position))
    for anchor in layer.anchors:
        anchor.position = Point(*mix(lambda l: _anchor(l, anchor.name).position))
    for c, component in enumerate(layer.components):
        component.transform = (*component.transform[:4], *mix(lambda l: l.components[c].transform[4:6]))
    layer.width = mix(lambda l: (l.width,))[0]
    return layer


def text_weight(weight: float) -> float:
    """The weight a text twin is drawn from, interpolating TEXT_WEIGHT_GAIN."""
    stops = sorted(TEXT_WEIGHT_GAIN.items())
    i = min(max(bisect_right([w for w, _ in stops], weight) - 1, 0), len(stops) - 2)
    (w0, g0), (w1, g1) = stops[i], stops[i + 1]
    return weight + g0 + (g1 - g0) * (weight - w0) / (w1 - w0)


def add_text_master(font: GSFont, display: GSFontMaster) -> GSFontMaster:
    same_width = [m for m in font.masters if opsz(m) == DISPLAY and m.axes[1] == display.axes[1]]
    factors = WeightModel(font, same_width).factors(text_weight(display.axes[0]))
    master = copy.deepcopy(display, {id(font): font})
    master.axes = [display.axes[0], display.axes[1], TEXT]
    master.name = f"{display.name} Text"
    master.id = master_id(font, master)
    master.xHeight = round(display.xHeight * TEXT_XHEIGHT)
    font.masters.append(master)

    slant = math.tan(math.radians(display.italicAngle or 0))
    space = TEXT_SPACING * display.axes[1] / NORMAL
    lift = XHEIGHT_TOP * (TEXT_XHEIGHT - 1)
    for glyph in font.glyphs:
        source = master_layer(glyph, display.id)
        layer = blend_layer(glyph, source, factors)
        layer.layerId = layer.associatedMasterId = master.id
        layer._background = None
        layer.backgroundImage = None
        lower = is_lowercase(glyph.name)
        shift = 0 if is_mark(glyph.name) or not source.width else space

        def place(x, y):
            # Work deslanted so the italic keeps its angle.
            ny = text_y(y) if lower else y
            return round(x - y * slant + ny * slant + shift), round(ny)

        for path in layer.paths:
            for node in path.nodes:
                node.position = Point(*place(node.position.x, node.position.y))
        for anchor in layer.anchors:
            anchor.position = Point(*place(anchor.position.x, anchor.position.y))
        for component in layer.components:
            a, b, c, d, tx, ty = component.transform
            base_shift = 0 if is_mark(component.name) else space
            dy = 0
            if lower and is_mark(component.name):
                ys = [n.position.y for p in master_layer(font.glyphs[component.name], display.id).paths for n in p.nodes]
                if ys and min(ys) + ty > 300:
                    dy = lift
            dx = shift - a * base_shift
            component.transform = (a, b, c, d, round(tx + dx + dy * slant), round(ty - b * base_shift + dy))
        if source.width:
            layer.width = round(layer.width + 2 * shift)
        glyph.layers.append(layer)
    font.kerning[master.id] = copy.deepcopy(font.kerning.get(display.id, {}))
    return master


def save(font: GSFont, path: Path) -> None:
    font.save(path)
    # glyphsLib writes an empty crop for background images, which Glyphs reads as "show nothing".
    path.write_text(path.read_text().replace('crop = "{{0, 0}, {0, 0}}";\n', ""))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("sources", nargs="+", type=Path)
    parser.add_argument("--replace", action="store_true", help="drop existing derived masters first")
    args = parser.parse_args()

    for path in args.sources:
        font = glyphsLib.GSFont(path)
        if not all(is_source(m) for m in font.masters):
            if not args.replace:
                raise SystemExit(f"{path} already has derived masters; pass --replace to regenerate them")
            remove_derived(font)
        print(path)
        font.customParameters["Axes"] = AXES
        normal = list(font.masters)
        for m in normal:
            m.axes = [m.axes[0], NORMAL, DISPLAY]
        for i in font.instances:
            i.axes = [i.axes[0], i.axes[1], DISPLAY]
        model = WeightModel(font, normal)
        slant = math.tan(math.radians(normal[0].italicAngle or 0))
        stems = {m.id: stem(font, m, slant) for m in normal}
        advances = {m.id: lowercase_advance(font, m.id) for m in normal}
        for width in MASTER_WIDTHS:
            for base in normal:
                add_width_master(font, model, base, width, stems, advances)
        add_width_instances(font)
        for display in list(font.masters):
            add_text_master(font, display)
        save(font, path)


if __name__ == "__main__":
    main()
