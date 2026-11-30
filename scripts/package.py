"""Package a release zip, laid out like Inter's.

    uv run scripts/build.py --static
    uv run scripts/package.py          # dist/Bad-<version>.zip

Bad-<version>/
    BadVariable.ttf, BadVariable-Italic.ttf   variable fonts with every axis
    Bad.ttc                                    the hinted static fonts in one collection
    web/                                       woff2 files and bad.css from fonts/webfonts
    extras/ttf/                                hinted static TrueType fonts
    extras/otf/                                static CFF fonts
    extras/woff-hinted/                        hinted static woff2
    help.txt, LICENSE.txt

Builds the OTF statics itself; everything else comes from fonts/.
"""

import shutil
import tempfile
import zipfile
from pathlib import Path

from fontTools.ttLib import TTFont
from fontTools.ttLib.ttCollection import TTCollection

from build import FONTS, ROOT, SOURCES, add_static_stat, finish, fontmake, set_line_metrics, win_metrics, write_woff2

DIST = ROOT / "dist"


def version() -> str:
    return f"{TTFont(FONTS / 'variable/Bad[opsz,wdth,wght].ttf')['head'].fontRevision:.3f}"


def build_otf(out: Path, win: tuple[int, int]) -> None:
    for source in SOURCES.values():
        with tempfile.TemporaryDirectory() as tmp:
            fontmake("-g", str(source), "-o", "otf", "-i", "--overlaps-backend", "pathops", "--output-dir", tmp)
            for path in Path(tmp).glob("*.otf"):
                font = TTFont(path)
                finish(font)
                set_line_metrics(font, win)
                add_static_stat(font)
                font.save(out / path.name)


def main() -> None:
    statics = sorted((FONTS / "static").glob("*.ttf"))
    if not statics:
        raise SystemExit("no static fonts in fonts/static, run scripts/build.py --static first")
    variable = sorted((FONTS / "variable").glob("*.ttf"))

    name = f"Bad-{version()}"
    root = DIST / name
    shutil.rmtree(root, ignore_errors=True)
    extras = {d: root / "extras" / d for d in ("ttf", "otf", "woff-hinted")}
    for d in extras.values():
        d.mkdir(parents=True)

    for path in variable:
        shutil.copy(path, root / ("BadVariable-Italic.ttf" if "Italic" in path.name else "BadVariable.ttf"))
    shutil.copytree(FONTS / "webfonts", root / "web")
    for path in statics:
        shutil.copy(path, extras["ttf"])
        write_woff2(TTFont(path), extras["woff-hinted"] / path.with_suffix(".woff2").name)

    collection = TTCollection()
    collection.fonts = [TTFont(path) for path in statics]
    collection.save(root / "Bad.ttc")

    build_otf(extras["otf"], win_metrics(variable))
    shutil.copy(ROOT / "OFL.txt", root / "LICENSE.txt")
    shutil.copy(ROOT / "scripts/help.txt", root / "help.txt")

    archive = DIST / f"{name}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                z.write(path, path.relative_to(DIST))
    print(f"{archive.stat().st_size:>11,}  {archive.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
