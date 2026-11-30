# Bad

Bad is a geometric sans by Michael Wallner, an interpretation of Metropolis.

## Axes

- `wght` 100 to 900, Thin to Black
- `wdth` 50 to 150, UltraCondensed to ExtraExpanded, with named styles at every OS/2 width class (50, 62.5, 75, 87.5, 100, 112.5, 125, 150), which are also the CSS `font-stretch` keywords
- `opsz` 14 to 32, Text to Display. The default is Display, today's design. Text has an 8% taller lowercase, looser spacing and heavier light weights (Thin gains about 15% stem) for small sizes. Browsers set it from the font size on their own (`font-optical-sizing: auto`)

Upright and italic are separate variable fonts, linked through the STAT table. Line height is 1.0 on every platform (typo and hhea metrics 795/-205, USE_TYPO_METRICS set); the win metrics are derived at build time so nothing clips on Windows.

## OpenType features

- `kern`, with every pair between kerning groups. A glyph kerned on its own gets a group of its own, so the compiler writes class pairs instead of one pair per group member
- `mark` and `mkmk` place the combining accents U+0300 to U+0328 on any letter and on each other. Decomposed text, as in macOS file names, composes to the accented letters
- `locl`: comma below for Romanian and Moldovan (`Ş` becomes `Ș`), a tight `l·l` for Catalan, `íj` with both accents for Dutch, and a dotted small cap `i` for Turkish, Azerbaijani and Crimean Tatar
- `aalt` collects the alternates for the glyph panels of design apps
- `calt`: `->` `-->` `--->`, `=>` `==>` `===>`, `<-` `<--` `<---` and `<->` `<-->` `<--->` become arrows as long as the characters they replace. Beside capitals and lining figures, dashes, brackets, `@ • · : *` take their case form (`(SEMI)`, `S@N`, `12:34`, `3*9`), and math signs before lowercase move to the x-height centre (`+8` but `+x`, both signs of `x<=y`)
- `tnum` tabular figures, `onum` old-style figures (both together give tabular old-style), `lnum` back to lining, `zero` slashed zero (upright only)
- `smcp` small caps, `c2sc` capitals, figures and `& ! ¡ ? ¿ % ‰` to small caps, kerned like the capitals. The stylistic sets and character variants apply to small caps too
- `case` punctuation centred on capitals
- `frac`, `sups`, `subs`/`sinf`, `numr`, `dnom`, `ordn`
- `ss01` the other a (single-story upright, double-story italic), `ss02` alternate W, `ss03` alternate B and G, `ss04` A without crossbar
- `cv01` to `cv05` the same alternates one letter at a time: a, W, B, G, A

## Layout

- `sources/Bad.glyphs`, `sources/Bad-Italic.glyphs`: the Glyphs sources, upright and italic
- `docs/design.md`: design rules settled in rating rounds
- `fonts/variable/`: variable TTFs, named by their axes
- `fonts/webfonts/`: the same fonts as woff2, without glyph names, plus `bad.css` (see Web fonts)
- `fonts/static/`: one TTF per named instance (display size), autohinted with ttfautohint, built on demand and not committed. The variable fonts stay unhinted
- `site/index.html`: the public specimen page at [coderscantina.com/bad-font](https://www.coderscantina.com/bad-font/), see Specimen site
- `playground/index.html`: the working specimen for drawing and review. Alphabets, weights, widths, optical size, running text, every OpenType feature off and on, then the type tester, styles, waterfall, glyph inspector (whose Anchors view draws the outline and its points at the current axes) and CSS usage. Open it straight from disk after a build: `fonts.js` next to it embeds the full woff2 files, is written by `scripts/build.py` and is not committed. Without it the page says so The Anchors view loads fontkit from jsDelivr, so it needs a connection

## Web fonts

`fonts/webfonts/bad.css` declares two families. Both are variable in weight (100 to 900) and optical size, with `font-display: swap`.

- `Bad` loads the split files by `unicode-range`: `Bad-Core[opsz,wght].woff2` (Latin text, about 52k upright) and `Bad-Extended[opsz,wght].woff2` (every other character, about 35k). Width is pinned to 100, so there is no `font-stretch`
- `Bad Variable` is the full file with the width axis (`font-stretch: 50% 150%`), about 190k

OpenType features like `smcp`, `onum` and `frac` only fully work in the full file. Core keeps just `kern`, `ccmp`, `mark`, `mkmk`, `calt`, `case`, `tnum`, `lnum` and `locl`, and Extended only holds the glyphs for its own characters, so a feature cannot reach across the two files. Use `Bad Variable` for pages that want those or the widths.

## Working on the sources

Draw in the source masters only: the normal-width display masters Thin, Regular and Black. Everything else is generated:

```sh
uv run scripts/generate_glyphs.py sources/Bad.glyphs sources/Bad-Italic.glyphs
uv run scripts/derive_masters.py --replace sources/Bad.glyphs sources/Bad-Italic.glyphs
uv run scripts/build.py            # variable fonts + woff2 + playground data
uv run scripts/build.py --static   # also the hinted static instances
uv run scripts/build.py --check    # also run fontbakery on the variable fonts (exit 1 on FAIL)
```

Needs [uv](https://docs.astral.sh/uv/). It installs Python 3.12 and the font tools on first run.

- `generate_glyphs.py` builds glyphs from Bad's own parts: the accented letters Latin Extended-A was missing and Romanian Ș ș Ț ț, Ħ ħ Ŧ ŧ Ŀ ŀ Ĳ ĳ Ŋ ŋ ĸ ŉ ſ ẞ, combining accents, Ω π λ ∫ ◊ № ℮ ℓ, ⅓ to ⅞, ₹ ₺ ₽ ₩ ₫, figure, thin and hair spaces, tabular and old-style figures, small caps, superiors and inferiors, fractions, case forms, ± ¬ ¤ µ ª º ′ ″ † ‡, arrows, math signs, ✓ ✗, geometric shapes, and Mac key and UI symbols (⌘ ⌥ ⇧ ⇪ ⌃ ⌄ ⎋ ⏎ ↩ ⌫ ⌦ ⇥ ⇤ ⏏ ⇞ ⇟ ↖ ↗ ↘ ↙ ⏻ ☰ ⋯ ★ ☆). It also writes the features that use them, adds a top and bottom anchor to every letter that lacks one, and moves kerning onto groups (see `kern` above). Change a figure and run it again, and the derived glyphs follow
- `derive_masters.py` makes the width masters (50 and 150; the widths between interpolate) and a text-size twin for every display master, where small caps and old-style figures grow with the lowercase. Vertical stems and overall width hit set targets, condensed rounds get a little more curve tension, and dense glyphs (%, ‰, @, ©, ®, Œ, œ) condense less to keep their counters open
- `build.py` lets `gvar` drop deltas that are off by up to 1 unit (fontmake keeps 0.5), builds the web fonts and `bad.css`, and hints the statics. It converts the cubic outlines to TrueType quadratics with `quadratic.py`. It measures the error as the distance between the two shapes instead of cu2qu's same-parameter check, so it needs fewer points: at 0.7 units the worst and 99th percentile deviation from the drawing stay below cu2qu's at 1 unit, with about 6% fewer points (the o has 32 instead of 40)

The generated masters are a starting point. Edit them in Glyphs like any other master, but know that `--replace` throws those edits away.

## Releases

A release is one zip on GitHub, laid out like Inter's:

- `BadVariable.ttf`, `BadVariable-Italic.ttf`: the variable fonts
- `Bad.ttc`: the 144 hinted static styles in one collection
- `web/`: the woff2 files and `bad.css` from `fonts/webfonts`
- `extras/ttf`, `extras/otf`, `extras/woff-hinted`: the static styles as hinted TTF, CFF and hinted woff2
- `help.txt` (from `scripts/help.txt`) and `LICENSE.txt`

To release, set the version in both Glyphs sources (Font Info, Version), rebuild and commit, then push a tag that matches it, `v14.000` for version 14.000. `.github/workflows/release.yml` builds every format, fails on a fontbakery FAIL, runs `scripts/package.py` and publishes `Bad-<version>.zip`. A tag that doesn't match the font version fails the run. To build the zip locally:

```sh
uv run scripts/build.py --static
uv run scripts/package.py          # dist/Bad-<version>.zip
```

## Specimen site

`site/index.html` is the public specimen. `scripts/site.py` assembles it in `dist/site` with the web fonts, a favicon drawn from the font and `data.js` (version, download link, character set). Preview it from `dist/` with any static server, since browsers don't load fonts from `file://`:

```sh
uv run scripts/site.py
python3 -m http.server -d dist 8741   # http://localhost:8741/site/
scripts/deploy_site.sh                # needs the coderscantina AWS profile
```

`deploy_site.sh` syncs `dist/site` to the `bad-font/` prefix of the `coderscantina-website` bucket and invalidates `/bad-font*` on the website's CloudFront distribution, which serves S3 first and falls back to the Nuxt app. Its download buttons point at the GitHub release of the font version, so cut the release before deploying a new version.

## License

Bad is released under the [SIL Open Font License 1.1](OFL.txt).
