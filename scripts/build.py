"""Build Bad from the Glyphs sources.

    uv run scripts/build.py            # variable fonts + woff2
    uv run scripts/build.py --static   # also every named instance as static ttf

Writes to fonts/variable, fonts/webfonts and (with --static) fonts/static, and
refreshes playground/fonts.js, which embeds the webfonts for the playground page.

fontmake runs in this process with the cubic to quadratic conversion of
quadratic.py, which measures the error as a distance between shapes.
"""

import argparse
import base64
import io
import json
import shutil
import tempfile
from itertools import product
from pathlib import Path

from fontTools.otlLib.builder import buildStatTable
from fontTools.ttLib import TTFont, newTable, woff2
from fontTools.ttLib.tables import ttProgram
from fontTools.varLib.instancer import instantiateVariableFont
from fontmake.__main__ import main as fontmake_main

import quadratic

ROOT = Path(__file__).resolve().parent.parent
SOURCES = {"Bad": ROOT / "sources/Bad.glyphs", "Bad-Italic": ROOT / "sources/Bad-Italic.glyphs"}
FONTS = ROOT / "fonts"
PLAYGROUND_DATA = ROOT / "playground/fonts.js"

WEIGHTS = {
    100: "Thin", 200: "ExtraLight", 300: "Light", 400: "Regular", 500: "Medium",
    600: "SemiBold", 700: "Bold", 800: "ExtraBold", 900: "Black",
}
WIDTHS = {
    50: "UltraCondensed", 62.5: "ExtraCondensed", 75: "Condensed", 87.5: "SemiCondensed", 100: "Normal",
    112.5: "SemiExpanded", 125: "Expanded", 150: "ExtraExpanded",
}


CONVERSION_ERROR = 0.0007
"""Largest distance between drawn cubic and built quadratic outlines, in em. Measured
against a cubic CFF2 build over the design space, 0.7 units keeps the worst and the
99th percentile deviation below fontmake's default conversion at 1 unit, with about
6% fewer points (the o has 32 instead of 40)."""


def fontmake(*args: str) -> None:
    quadratic.patch()
    fontmake_main([*args, "-e", str(CONVERSION_ERROR), "--flatten-components", "--verbose", "WARNING"])


def finish(font: TTFont) -> None:
    """Fixes every built font needs: what the Glyphs app export did on its own,
    and what an unhinted TrueType font should carry."""
    space = font.getBestCmap()[0x20]
    for table in font["cmap"].tables:
        if table.isUnicode():
            table.cmap.setdefault(0xA0, space)
    font["name"].removeNames(platformID=1)
    # Smart dropout control, so unhinted outlines don't lose thin parts at small sizes.
    if "prep" not in font:
        font["prep"] = newTable("prep")
        font["prep"].program = ttProgram.Program()
        font["prep"].program.fromAssembly(["PUSHW[]", "511", "SCANCTRL[]", "PUSHB[]", "4", "SCANTYPE[]"])
    if "gasp" not in font:
        font["gasp"] = newTable("gasp")
        font["gasp"].gaspRange = {0xFFFF: 0x000F}


def win_metrics(variable_fonts: list[Path]) -> tuple[int, int]:
    """winAscent and winDescent that clear every glyph at every corner of the
    design space, in both styles, so Windows never clips."""
    top, bottom = 0, 0
    for path in variable_fonts:
        font = TTFont(path)
        axes = [(a.axisTag, (a.minValue, a.maxValue)) for a in font["fvar"].axes]
        for corner in product(*(values for _, values in axes)):
            instance = instantiateVariableFont(TTFont(path), dict(zip((t for t, _ in axes), corner)))
            glyf = instance["glyf"]
            for name in instance.getGlyphOrder():
                g = glyf[name]
                g.recalcBounds(glyf)
                if g.numberOfContours:
                    top, bottom = max(top, g.yMax), min(bottom, g.yMin)
    return top, -bottom


def set_line_metrics(font: TTFont, win: tuple[int, int]) -> None:
    """Typo metrics drive line height everywhere (bit 7, USE_TYPO_METRICS); the
    win values only prevent clipping."""
    os2 = font["OS/2"]
    os2.usWinAscent, os2.usWinDescent = win
    os2.fsSelection |= 1 << 7
    if os2.version < 4:
        os2.version = 4


def labels(names: dict[float, str], lo: float, hi: float, default: float) -> list[dict]:
    """STAT labels for the named stops inside the axis range; the default stop is elidable."""
    return [
        {"value": v, "name": n, "flags": 0x2 if v == default else 0}
        for v, n in names.items()
        if lo <= v <= hi
    ]


def add_stat(font: TTFont, italic: bool) -> None:
    ranges = {a.axisTag: (a.minValue, a.maxValue) for a in font["fvar"].axes}
    weights = labels(WEIGHTS, *ranges["wght"], 400)
    for label in weights:
        if label["value"] == 400:
            label["linkedValue"] = 700
    axes = [{"tag": "wght", "name": "Weight", "values": weights}]
    if "wdth" in ranges:
        axes.append({"tag": "wdth", "name": "Width", "values": labels(WIDTHS, *ranges["wdth"], 100)})
    if "opsz" in ranges:
        # Both elidable: optical size is picked automatically, and naming it would push
        # styles like "ExtraLight UltraCondensed Text" past the 31-character Windows limit.
        sizes = [label | {"flags": 0x2} for label in labels(OPTICAL_SIZES, *ranges["opsz"], 32)]
        axes.append({"tag": "opsz", "name": "Optical Size", "values": sizes})
    ital = {"value": 1, "name": "Italic"} if italic else {"value": 0, "name": "Roman", "flags": 0x2, "linkedValue": 1}
    axes.append({"tag": "ital", "name": "Italic", "values": [ital]})
    buildStatTable(font, axes, elidedFallbackName="Regular", macNames=False)


OPTICAL_SIZES = {14: "Text", 32: "Display"}
WIDTH_CLASSES = {1: 50, 2: 62.5, 3: 75, 4: 87.5, 5: 100, 6: 112.5, 7: 125, 8: 150}


def add_static_stat(font: TTFont) -> None:
    """A static font's STAT names its own spot on each axis, so apps can group
    the statics like the variable font."""
    os2 = font["OS/2"]
    weight, width, italic = os2.usWeightClass, WIDTH_CLASSES[os2.usWidthClass], bool(os2.fsSelection & 1)
    axes = [
        {"tag": "wght", "name": "Weight", "values": labels({weight: WEIGHTS[weight]}, weight, weight, 400)},
        {"tag": "wdth", "name": "Width", "values": labels({width: WIDTHS[width]}, width, width, 100)},
        {"tag": "ital", "name": "Italic", "values": [{"value": 1, "name": "Italic"} if italic else {"value": 0, "name": "Roman", "flags": 0x2}]},
    ]
    buildStatTable(font, axes, elidedFallbackName="Regular", macNames=False)


def build_variable(name: str, source: Path, out: Path) -> Path:
    tmp = out / f"{name}.tmp.ttf"
    fontmake("-g", str(source), "-o", "variable", "--output-path", str(tmp))
    font = TTFont(tmp)
    add_stat(font, italic=name.endswith("Italic"))
    finish(font)
    tags = ",".join(sorted(a.axisTag for a in font["fvar"].axes))
    final = out / f"{name}[{tags}].ttf"
    font.save(final)
    tmp.unlink()
    return final


def to_woff2(ttf: Path, out: Path) -> Path:
    """The web font: no glyph names (browsers never read them, the TTF keeps them),
    and the optional hmtx transform on top of the usual glyf and loca ones."""
    font = TTFont(ttf)
    font["post"].formatType = 3.0
    plain = io.BytesIO()
    font.save(plain)
    plain.seek(0)
    path = out / ttf.with_suffix(".woff2").name
    with path.open("wb") as f:
        woff2.compress(plain, f, transform_tables={"glyf", "loca", "hmtx"})
    return path


def playground_entry(ttf: Path, web: Path) -> dict:
    """What the playground needs to know about one variable font."""
    font = TTFont(ttf)
    names = font["name"]
    os2 = font["OS/2"]
    records = [record for table in ("GSUB", "GPOS") if table in font for record in font[table].table.FeatureList.FeatureRecord]
    features = {record.FeatureTag for record in records}
    feature_names = {
        record.FeatureTag: names.getDebugName(name_id)
        for record in records
        if (name_id := getattr(record.Feature.FeatureParams, "UINameID", None)
            or getattr(record.Feature.FeatureParams, "FeatUILabelNameID", None))
    }
    return {
        "file": ttf.name,
        "italic": bool(font["post"].italicAngle),
        "axes": [
            {"tag": a.axisTag, "name": names.getDebugName(a.axisNameID), "min": a.minValue, "default": a.defaultValue, "max": a.maxValue}
            for a in font["fvar"].axes
        ],
        "instances": [
            {"name": names.getDebugName(i.subfamilyNameID), "coords": i.coordinates} for i in font["fvar"].instances
        ],
        "features": sorted(features),
        "featureNames": feature_names,
        "metrics": {
            "upm": font["head"].unitsPerEm,
            "ascender": os2.sTypoAscender,
            "descender": os2.sTypoDescender,
            "capHeight": os2.sCapHeight,
            "xHeight": os2.sxHeight,
        },
        "glyphs": [[cp, name] for cp, name in sorted(font.getBestCmap().items())],
        "src": "data:font/woff2;base64," + base64.b64encode(web.read_bytes()).decode(),
    }


def write_playground_data(entries: list[dict]) -> None:
    PLAYGROUND_DATA.write_text(
        "// Generated by scripts/build.py. Do not edit.\n"
        f"window.BAD_FONTS = {json.dumps(entries, separators=(',', ':'))};\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--static", action="store_true", help="also build static instances")
    args = parser.parse_args()

    dirs = {d: FONTS / d for d in ("variable", "webfonts")}
    if args.static:
        dirs["static"] = FONTS / "static"
    for d in dirs.values():
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)

    variable = {name: build_variable(name, source, dirs["variable"]) for name, source in SOURCES.items()}
    win = win_metrics(list(variable.values()))
    print(f"winAscent {win[0]}, winDescent {win[1]}")

    entries = []
    for name, source in SOURCES.items():
        ttf = variable[name]
        font = TTFont(ttf)
        set_line_metrics(font, win)
        font.save(ttf)
        entries.append(playground_entry(ttf, to_woff2(ttf, dirs["webfonts"])))
        print(f"built {ttf.relative_to(ROOT)}")
        if args.static:
            with tempfile.TemporaryDirectory() as tmp:
                fontmake("-g", str(source), "-o", "ttf", "-i", "--overlaps-backend", "pathops", "--output-dir", tmp)
                for f in Path(tmp).glob("*.ttf"):
                    static = TTFont(f)
                    finish(static)
                    set_line_metrics(static, win)
                    add_static_stat(static)
                    static.save(dirs["static"] / f.name)

    write_playground_data(entries)

    if args.static:
        print(f"built {len(list(dirs['static'].glob('*.ttf')))} static fonts in fonts/static")


if __name__ == "__main__":
    main()
