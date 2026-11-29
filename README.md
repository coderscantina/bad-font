# Bad

Bad is a geometric sans by Michael Wallner, an interpretation of Metropolis.

## Axes

- `wght` 100 to 900, Thin to Black
- `wdth` 50 to 150, UltraCondensed to ExtraExpanded, with named styles at every OS/2 width class (50, 62.5, 75, 87.5, 100, 112.5, 125, 150), which are also the CSS `font-stretch` keywords

Upright and italic are separate variable fonts, linked through the STAT table.

## Layout

- `sources/Bad.glyphs`, `sources/Bad-Italic.glyphs`: the Glyphs sources, upright and italic
- `docs/design.md`: design rules settled in rating rounds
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

## Stylistic sets

- `ss01` the other a: single-story in the upright, double-story in the italic
- `ss02` alternate W
- `ss03` alternate B and G
- `ss04` A without crossbar
- `zero` slashed zero (upright only)

## Width masters

The masters at width 50, 75 and 150 were generated from the normal ones with `scripts/derive_width.py`. Vertical stems and overall width hit set targets, and all vertical metrics and horizontal stems stay as they were. Condensed rounds get a little more curve tension, and dense glyphs (%, ‰, @, ©, ®, Œ, œ) condense less to keep their counters open. They are a starting point. Edit them in Glyphs like any other master. Running the script again with `--replace` throws those edits away.

## License

Bad is an interpretation of Metropolis, which is released under the [Unlicense](https://unlicense.org).
