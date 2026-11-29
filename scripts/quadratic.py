"""Cubic to quadratic conversion that measures the error the eye sees.

fontTools' cu2qu splits a cubic into n quadratic pieces and accepts the smallest n
whose pieces stay within the tolerance of the cubic at the same curve parameter.
That check also counts sliding along the curve, which changes nothing on screen,
so a quarter circle of radius 270 gets four quadratic pieces where two stay
within 0.9 units of the outline.

This module builds the same splines as cu2qu, but accepts the smallest n whose
spline stays within the tolerance of the cubic as a shape, measured both ways:
every point of the spline lies near the cubic and every point of the cubic near
the spline. For an interpolatable set of curves (one per master) the n is shared,
so the masters stay compatible.

`patch()` installs it into fontTools for the rest of the process, so a fontmake
run in the same process uses it.
"""

from collections.abc import Sequence

from fontTools.cu2qu import curve_to_quadratic as cu2qu_curve
from fontTools.cu2qu import curves_to_quadratic as cu2qu_curves

Point = tuple[float, float]
SAMPLES = 16
"""Samples per quadratic piece. The error between samples is a few percent of the peak at most."""


def _cubic(c: Sequence[complex], t: float) -> complex:
    u = 1 - t
    return u * u * u * c[0] + 3 * u * u * t * c[1] + 3 * u * t * t * c[2] + t * t * t * c[3]


def _cubic_d(c: Sequence[complex], t: float) -> tuple[complex, complex]:
    u = 1 - t
    d1 = 3 * (u * u * (c[1] - c[0]) + 2 * u * t * (c[2] - c[1]) + t * t * (c[3] - c[2]))
    d2 = 6 * (u * (c[2] - 2 * c[1] + c[0]) + t * (c[3] - 2 * c[2] + c[1]))
    return d1, d2


def _quad(q: Sequence[complex], t: float) -> complex:
    u = 1 - t
    return u * u * q[0] + 2 * u * t * q[1] + t * t * q[2]


def _quad_d(q: Sequence[complex], t: float) -> tuple[complex, complex]:
    return 2 * ((1 - t) * (q[1] - q[0]) + t * (q[2] - q[1])), 2 * (q[2] - 2 * q[1] + q[0])


def _nearest(point: complex, curve, at, deriv, t: float) -> float:
    """Distance from point to a curve, by Newton's method from parameter t."""
    for _ in range(6):
        d1, d2 = deriv(curve, t)
        diff = at(curve, t) - point
        num = (diff.conjugate() * d1).real
        den = abs(d1) ** 2 + (diff.conjugate() * d2).real
        if den <= 0:
            break
        t = min(1.0, max(0.0, t - num / den))
    return abs(at(curve, t) - point)


def _pieces(spline: Sequence[complex]) -> list[tuple[complex, complex, complex]]:
    """The quadratic pieces of a TrueType spline, with implied on-curve points."""
    offs = spline[1:-1]
    ons = [spline[0], *((a + b) / 2 for a, b in zip(offs, offs[1:])), spline[-1]]
    return [(ons[i], offs[i], ons[i + 1]) for i in range(len(offs))]


def shape_error(cubic: Sequence[complex], spline: Sequence[complex]) -> float:
    """Largest distance between the two outlines, sampled both ways."""
    pieces = _pieces(spline)
    n = len(pieces)
    worst = 0.0
    for i, piece in enumerate(pieces):
        for k in range(1, SAMPLES):
            s = k / SAMPLES
            t = (i + s) / n
            worst = max(worst, _nearest(_quad(piece, s), cubic, _cubic, _cubic_d, t))
            # The other way: the cubic point at the same parameter against the nearby pieces.
            p = _cubic(cubic, t)
            near = min(_nearest(p, pieces[j], _quad, _quad_d, s if j == i else (1.0 if j < i else 0.0)) for j in range(max(0, i - 1), min(n, i + 2)))
            worst = max(worst, near)
    return worst


def _split(c: Sequence[complex], n: int) -> list[tuple[complex, complex, complex, complex]]:
    """The cubic cut into n pieces of equal parameter length."""
    out = []
    for i in range(n):
        t0, t1 = i / n, (i + 1) / n
        p0, p3 = _cubic(c, t0), _cubic(c, t1)
        d0, _ = _cubic_d(c, t0)
        d1, _ = _cubic_d(c, t1)
        out.append((p0, p0 + d0 * (t1 - t0) / 3, p3 - d1 * (t1 - t0) / 3, p3))
    return out


def _intersect(a: complex, b: complex, c: complex, d: complex) -> complex | None:
    """Where line a-b meets line c-d."""
    ab, cd = b - a, d - c
    den = (ab.conjugate() * cd * 1j).real
    if abs(den) < 1e-9:
        return None
    h = ((a - c).conjugate() * cd * 1j).real / den
    return a + ab * h


def spline(cubic: Sequence[complex], n: int) -> list[complex] | None:
    """cu2qu's spline of n pieces: off-curve points placed so the implied on-curve
    points fall between them. None when n is 1 and the end tangents are parallel."""
    if n == 1:
        q1 = _intersect(cubic[0], cubic[1], cubic[2], cubic[3])
        return None if q1 is None else [cubic[0], q1, cubic[3]]
    offs = []
    for i, (p0, p1, p2, p3) in enumerate(_split(cubic, n)):
        a, b = p0 + (p1 - p0) * 1.5, p3 + (p2 - p3) * 1.5
        offs.append(a + (b - a) * (i / (n - 1)))
    return [cubic[0], *offs, cubic[3]]


def curves_to_quadratic(curves: Sequence[Sequence[Point]], max_errors, all_quadratic: bool = True):
    """Drop-in for fontTools.cu2qu.curves_to_quadratic: one spline per curve, all
    with the same number of pieces, each within its tolerance as a shape."""
    if isinstance(max_errors, (int, float)):
        max_errors = [max_errors] * len(curves)
    # cu2qu's answer is a safe upper bound; search below it.
    fallback = cu2qu_curves(curves, max_errors, all_quadratic)
    limit = len(fallback[0]) - 2
    cubics = [[complex(*p) for p in curve] for curve in curves]
    for n in range(1, limit):
        splines = []
        for cubic, err in zip(cubics, max_errors):
            s = spline(cubic, n)
            if s is None or shape_error(cubic, s) > err:
                break
            splines.append(s)
        else:
            return [[(p.real, p.imag) for p in s] for s in splines]
    return fallback


def curve_to_quadratic(curve: Sequence[Point], max_err: float, all_quadratic: bool = True):
    """Drop-in for fontTools.cu2qu.curve_to_quadratic."""
    if not all_quadratic:
        return cu2qu_curve(curve, max_err, all_quadratic)
    return curves_to_quadratic([curve], [max_err])[0]


def patch() -> None:
    import fontTools.cu2qu.ufo
    import fontTools.pens.cu2quPen

    fontTools.cu2qu.ufo.curves_to_quadratic = curves_to_quadratic
    fontTools.pens.cu2quPen.curves_to_quadratic = curves_to_quadratic
    fontTools.pens.cu2quPen.curve_to_quadratic = curve_to_quadratic
