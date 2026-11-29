# Bad

Bad is a geometric sans by Michael Wallner, an interpretation of Metropolis.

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

## License

Bad is an interpretation of Metropolis, which is released under the [Unlicense](https://unlicense.org).
