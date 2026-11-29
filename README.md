# Bad

Bad is a geometric sans by Michael Wallner, an interpretation of Metropolis.

## Axes

- `wght` 100 to 900, Thin to Black
- `wdth` 75 to 100, Condensed to Normal, with named SemiCondensed (87.5) and Condensed (75) styles

Upright and italic are separate variable fonts, linked through the STAT table.

## Layout

- `sources/Bad.glyphs`, `sources/Bad-Italic.glyphs`: the Glyphs sources, upright and italic
- `fonts/variable/`: variable TTFs, named by their axes
- `fonts/webfonts/`: the same fonts as woff2
- `fonts/static/`: one TTF per named instance, built on demand and not committed
- `playground/index.html`: type tester, styles, waterfall and glyph inspector. Open it straight from disk; `fonts.js` next to it is written by the build

## Building

Needs [uv](https://docs.astral.sh/uv/). It installs Python 3.12 and the font tools on first run.

```sh
uv run scripts/build.py            # variable fonts + woff2
uv run scripts/build.py --static   # also the static instances
```

## Condensed masters

The condensed masters were generated from the normal ones with `scripts/derive_width.py`. Vertical stems and overall width hit set targets, and all vertical metrics and horizontal stems stay as they were. Rounds get a little more curve tension, and dense glyphs (%, ‰, @, ©, ®, Œ, œ) condense less to keep their counters open. They are a starting point. Edit them in Glyphs like any other master. Running the script again with `--replace` throws those edits away.

## License

Bad is an interpretation of Metropolis, which is released under the [Unlicense](https://unlicense.org).
