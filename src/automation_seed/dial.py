"""Small analog dial for V3 props. XY is the face, +Z points at the driver.

The pivot is (0, 0, 0). The needle starts at the lower left, so clockwise
motion requires a negative Z rotation in this coordinate system. Dimensions
below are in millimetres and the returned triangle vertices are in metres.
"""

from math import cos, hypot, radians, sin


Vertex = tuple[float, float, float]
Point = tuple[float, float]
SWEEP_DEG = 240
SPEED_DEG_PER_MPS = SWEEP_DEG * 3.6 / 240
TACH_DEG_PER_RPM = SWEEP_DEG / 12000

# Seven segments in clockwise order starting at the top, then the middle bar.
_BARS = (
    (0, 2, 1, 2),
    (1, 2, 1, 1),
    (1, 1, 1, 0),
    (1, 0, 0, 0),
    (0, 0, 0, 1),
    (0, 1, 0, 2),
    (0, 1, 1, 1),
)
_DIGITS = (
    "abcdef",
    "bc",
    "abdeg",
    "abcdg",
    "bcfg",
    "acdfg",
    "acdefg",
    "abc",
    "abcdefg",
    "abcdfg",
)
_GLYPHS = {
    str(n): tuple(_BARS[ord(c) - ord("a")] for c in bars)
    for n, bars in enumerate(_DIGITS)
}
_GLYPHS.update(
    {
        "K": ((0, 0, 0, 2), (0, 1, 1, 2), (0, 1, 1, 0)),
        "M": ((0, 0, 0, 2), (0, 2, 0.5, 1), (0.5, 1, 1, 2), (1, 2, 1, 0)),
        "/": ((0, 0, 1, 2),),
        "H": ((0, 0, 0, 2), (0, 1, 1, 1), (1, 2, 1, 0)),
        "X": ((0, 0, 1, 2), (0, 2, 1, 0)),
        "R": ((0, 0, 0, 2), (0, 2, 1, 2), (1, 2, 1, 1), (0, 1, 1, 1), (0, 1, 1, 0)),
        "P": ((0, 0, 0, 2), (0, 2, 1, 2), (1, 2, 1, 1), (0, 1, 1, 1)),
    }
)


def _polar(angle: float, radius: float) -> Point:
    return radius * sin(radians(angle)), radius * cos(radians(angle))


def dial(style: str, variant: int, tach: bool = False, *, rpm_scale: int = 12000) -> dict[str, list[Vertex]]:
    """Build a 134 mm instrument with one independently rotatable needle."""
    mesh: dict[str, list[Vertex]] = {"face": [], "marks": [], "needle": []}

    def triangle(part: str, z: float, *points: Point) -> None:
        mesh[part].extend((x / 1000, y / 1000, z / 1000) for x, y in points)

    def disc(part: str, z: float, radius: float, segments: int) -> None:
        step = 360 / segments
        for i in range(segments):
            triangle(
                part,
                z,
                (0, 0),
                _polar((i + 1) * step, radius),
                _polar(i * step, radius),
            )

    def stroke(a: Point, b: Point, width: float) -> None:
        dx, dy = b[0] - a[0], b[1] - a[1]
        scale = width / (2 * hypot(dx, dy))
        x, y = -dy * scale, dx * scale
        p, q = (a[0] - x, a[1] - y), (b[0] - x, b[1] - y)
        r, s = (b[0] + x, b[1] + y), (a[0] + x, a[1] + y)
        triangle("marks", 0.8, p, q, r)
        triangle("marks", 0.8, p, r, s)

    def label(text: str, center: Point, size: float) -> None:
        x = center[0] - ((len(text) - 1) * 1.6 + 1) * size / 2
        y = center[1] - size
        for char in text:
            for u, v, w, t in _GLYPHS[char]:
                stroke(
                    (x + size * u, y + size * v),
                    (x + size * w, y + size * t),
                    size * 0.29,
                )
            x += 1.6 * size

    disc("face", 0, 67, 80)
    bold = style in {
        "commercial",
        "utility",
        "offroad",
        "rally",
        "sport",
        "street_tuner",
    }
    for i in range(25):
        angle = -120 + i * 10
        major = i % 4 == 0
        inner = 55 if major else 58 if i % 2 == 0 else 61
        stroke(
            _polar(angle, inner),
            _polar(angle, 64),
            (3 if bold else 2.4) if major else 1.4,
        )
        if major:
            label(str(i * rpm_scale // 24000 if tach else i * 10), _polar(angle, 41), 5.6)

    if tach:
        label("RPM", (0, -18), 4)
        label("X1000", (0, -30), 3.5)
    else:
        label("KM/H", (0, -21), 4.3)

    width = 2.3 + 0.3 * (variant % 3)
    triangle("needle", 2.5, _polar(-120, 60), _polar(150, width), _polar(-30, width))
    disc("needle", 3, 6 if bold else 5, 20)
    return mesh
