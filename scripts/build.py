"""Build Bad from the Glyphs sources.

    uv run scripts/build.py            # variable fonts + woff2
    uv run scripts/build.py --static   # also every named instance as static ttf

Writes to fonts/variable, fonts/webfonts and (with --static) fonts/static.
"""

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

from fontTools.otlLib.builder import buildStatTable
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parent.parent
SOURCES = {"Bad": ROOT / "sources/Bad.glyphs", "Bad-Italic": ROOT / "sources/Bad-Italic.glyphs"}
FONTS = ROOT / "fonts"

WEIGHTS = {
    100: "Thin", 200: "ExtraLight", 300: "Light", 400: "Regular", 500: "Medium",
    600: "SemiBold", 700: "Bold", 800: "ExtraBold", 900: "Black",
}
WIDTHS = {75: "Condensed", 87.5: "SemiCondensed", 100: "Normal"}


def fontmake(*args: str) -> None:
    subprocess.run(["fontmake", *args, "--verbose", "WARNING"], check=True)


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
    ital = {"value": 1, "name": "Italic"} if italic else {"value": 0, "name": "Roman", "flags": 0x2, "linkedValue": 1}
    axes.append({"tag": "ital", "name": "Italic", "values": [ital]})
    buildStatTable(font, axes, elidedFallbackName="Regular")


def build_variable(name: str, source: Path, out: Path) -> Path:
    tmp = out / f"{name}.tmp.ttf"
    fontmake("-g", str(source), "-o", "variable", "--output-path", str(tmp))
    font = TTFont(tmp)
    add_stat(font, italic=name.endswith("Italic"))
    tags = ",".join(sorted(a.axisTag for a in font["fvar"].axes))
    final = out / f"{name}[{tags}].ttf"
    font.save(final)
    tmp.unlink()
    return final


def to_woff2(ttf: Path, out: Path) -> None:
    font = TTFont(ttf)
    font.flavor = "woff2"
    font.save(out / ttf.with_suffix(".woff2").name)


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

    for name, source in SOURCES.items():
        ttf = build_variable(name, source, dirs["variable"])
        to_woff2(ttf, dirs["webfonts"])
        print(f"built {ttf.relative_to(ROOT)}")
        if args.static:
            with tempfile.TemporaryDirectory() as tmp:
                fontmake("-g", str(source), "-o", "ttf", "-i", "--overlaps-backend", "pathops", "--output-dir", tmp)
                for f in Path(tmp).glob("*.ttf"):
                    shutil.move(f, dirs["static"] / f.name)

    if args.static:
        print(f"built {len(list(dirs['static'].glob('*.ttf')))} static fonts in fonts/static")


if __name__ == "__main__":
    main()
