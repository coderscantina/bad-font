# Design rules

Rules settled by rating rounds. Each names the date, the rule, and the versions that lost.

## Rings in @, © and 🄯 follow the stem (2026-11-29)

The ring of `@`, `©` and `🄯` is 60% of the vertical stem, and never thinner than it was in the original drawing (36 units at Thin). It grows half inward and half outward around its centre line. The letter inside keeps a gap of at least 55% of the ring and shrinks to keep it when needed (about 0.9 at Black). In `@`, the ring end is shortened by as much as the stroke grows, so the opening at the lower right keeps its width.

Rejected in round 1, scored on upright, italic and running text:

- Lighter ring, 60% (this rule): 9, 9, 8
- Even ring, 90%: 7, 7, 6. Black turns into a dark blob, and the inner a has to shrink to 77%
- Compact, the even ring scaled to sit between baseline and cap height: 5, 5, 4. Too small in running text, and the inner a gets tiny in Black

## Small caps are scaled capitals with lowercase stems (2026-11-29)

Small caps (`smcp`, `c2sc`) are the capitals scaled to 0.77, so their flat tops sit at 529 (the x-height overshoot), drawn from a heavier weight so their stems match the lowercase. Each side gets 18 units more than the scaled capital. Accented small caps use the lowercase accents at lowercase height. Kerning is the capital kerning scaled by 0.77. The heavier weight stops at 1000, because extrapolating further closes the counters of A, B, G, K, Q, R and S, so Black small caps are about 13% lighter than the Black lowercase. That was accepted.

Scored in round 1 against the browser's fake small caps: alphabet 8, accents 8, running text 8, beside lowercase in Thin to Black 8, italic 9, kerning 9.

## Old-style figures: 3 to 9 move, 0 1 2 shrink at 88% stem (2026-11-29)

In `onum`, 6 and 8 are the lining figures unchanged, and 3 4 5 7 9 are the lining figures moved down 170 units, so their tops meet the x-height. 0 1 2 are scaled to x-height (0.75) and drawn from a heavier weight at 88% of the stem, at every weight. Black may extrapolate up to weight 1100 for these three, which keep their shape there. With `tnum`, they centre on the tabular width, and the 1 keeps its foot.

Scored 9 on the set, running text, Thin to Black, italic and tabular in round 2.

Rejected in round 1:

- 0 1 2 at full stem: 5 on Thin to Black, "too different weights for 1, 2, 0". Full stem looked heavier than the other figures in Thin and Regular, and the cap at weight 1000 left Black 15% light

## Small caps reach the alternates, figures and punctuation (2026-11-29)

W, B, G and the crossbarless A have small caps, and the stylistic sets and character variants switch small caps the way they switch capitals, so smcp and c2sc run before them. c2sc also brings the figures and & ! ¡ ? ¿ % ‰ to small cap size. An accent beside a capital instead of above it, like the caron of Ľ, scales with the small cap. Rated all good on 2026-11-29.

## The playground's anchors view (2026-11-29)

The glyph inspector has a Glyph / Anchors switch. Anchors draws the outline at the current axes and style: square on-curve points, round off-curve handles, handle lines and dashed sidebearings, in the accent ink. Implied on-curve points between two handles are hidden. Rated all good on 2026-11-29.

## Contextual alternates (2026-11-29)

calt runs last, after the figure features, in three steps:

- Typed arrows are one glyph each, as wide as the characters they replace, so the length follows the count: `->` `-->` `--->`, `=>` `==>` `===>`, `<-` `<--` `<---`, `<->` `<-->` `<--->`. Heads have a 70 unit sidebearing, and the shaft runs into the head past its inner corner. The double arrow head grows to embrace both bars
- Beside capitals and lining figures, with no lowercase neighbour, dashes, brackets, guillemets, `@`, `•`, `·`, `:` and `*` take their case form: `(SEMI)`, `S@N`, `•Smile`, `12:34`, `3*9`, `3–8`. `s@n`, `T-shirt` and `:-)` stay as they are
- A math sign, or a run of them, before lowercase moves from the figure centre (334) to the x-height centre (258): `+8` but `+x`, both signs of `x<=y`

Scored 9 on every item in round 1.

Rejected while building, before the rating:

- Arrows of any length built from shaft segments: browsers drew hairline seams at the joins, and overlapping the segments left darker ticks instead

## Mac key and UI symbols (2026-11-29)

⌘ ⌥ ⇧ ⇪ ⌃ ⌄ ⎋ ⏎ ↩ ⌫ ⌦ ⇥ ⇤ ⏏ ⇞ ⇟ ⏻ ☰ ★ ☆ are centred on cap height, with 70 units each side, and slant in the italic. Their stroke follows the weight up to 20% of cap height. Shapes make room as the stroke grows instead of clogging: ⌘ grows so its loops stay open, ⇥ ⇤ widen, ⇧ widens its stem, and the heads of ⏎ ↩ ⇥ ⇤ grow with the stroke. ⇪ (13%) and ⇞ ⇟ (15%) stay lighter in Black, which has no room for arrow plus box or bars at full stroke. ⎋ follows Apple's drawing: the circle opens at the upper left, and the arrowhead sits in the gap, outside the ring. ⇪ has a hollow box as wide as the stem and a flatter head than ⇧.

Scored in round 2: Mac keys 8, arrows and UI symbols 9, shortcuts in text 9, at text size 9.

Rejected in round 1:

- Strokes capped at 14% of cap height, symbols upright in the italic, ⎋ with its head inside the ring, ⇪ with a box too short to stay hollow: Mac keys 6, "Shift, caps lock, quit issue"; shortcuts in text 5, "Quit got worse, no italics, Mac not weighted, shift too thin"
