"""Text on images, in any language and with emoji.

The bot's image comes with Pillow and the Noto fonts. No single one of those
covers everything, and Pillow does not look any further than the font it is
given: a name with an emoji or a Japanese character in it comes out as boxes.
``draw_text`` picks a font for each part of the text instead.
"""

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

FONT_ROOT = Path("/usr/share/fonts")

# The only size this font has; anything else is scaled from it.
_EMOJI_SIZE = 109

_FLAG = "[\U0001F1E6-\U0001F1FF]"
_JOINED = "(?:[\U0001F3FB-\U0001F3FF]|\uFE0F)?\u20E3?[\U000E0020-\U000E007F]*"
_CLUSTER = re.compile(f"{_FLAG}{_FLAG}|.{_JOINED}(?:\u200D.{_JOINED})*", re.DOTALL)

_RIGHT_TO_LEFT = re.compile("[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFC\U00010800-\U00010FFF\U0001E800-\U0001EFFF]")


@dataclass(frozen=True, eq=False)
class _Face:
    path: Path
    characters: frozenset[int]

    def at(self, size: int, bold: bool) -> ImageFont.FreeTypeFont:
        path = self.path
        if bold:
            heavier = path.with_name(path.name.replace("-Regular.", "-Bold."))
            path = heavier if heavier.is_file() else path
        return _load(path, size)


@lru_cache(maxsize=64)
def _load(path: Path, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(path), size)


@lru_cache(maxsize=1)
def _faces() -> tuple[tuple[_Face, ...], _Face | None]:
    """The text fonts in order of preference, and the emoji font."""
    noto = FONT_ROOT / "truetype" / "noto"
    paths = [
        noto / "NotoSans-Regular.ttf",
        *sorted(noto.glob("NotoSans?*-Regular.ttf")),
        FONT_ROOT / "opentype" / "noto" / "NotoSansCJK-Regular.ttc",
        # Scripts that only have a serif font, such as Tibetan.
        *sorted(noto.glob("NotoSerif*-Regular.ttf")),
    ]
    faces = tuple(_read(path) for path in dict.fromkeys(paths) if path.is_file())
    emoji = noto / "NotoColorEmoji.ttf"
    return faces, _read(emoji) if emoji.is_file() else None


def _read(path: Path) -> _Face:
    with TTFont(path, fontNumber=0, lazy=True) as font:
        return _Face(path, frozenset(font.getBestCmap()))


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    """The main font, for drawing with Pillow directly. Has no emoji."""
    faces, _ = _faces()
    # Without the Noto fonts, as when running outside Docker, Pillow's own.
    return faces[0].at(size, bold) if faces else ImageFont.load_default(size)


def _clusters(text: str) -> list[str]:
    """Split into what belongs together, so an emoji sequence stays whole."""
    return _CLUSTER.findall(re.sub(r"\s", " ", text))


def _is_emoji(cluster: str, faces: tuple[_Face, ...], emoji: _Face | None) -> bool:
    if emoji is None or ord(cluster[0]) not in emoji.characters or "\uFE0E" in cluster:
        return False
    # Digits, © and the like are ordinary characters unless asked for as emoji.
    return "\uFE0F" in cluster or "\u20E3" in cluster or not faces or ord(cluster[0]) not in faces[0].characters


def _runs(clusters: list[str]) -> list[tuple[str, _Face | None]]:
    """Neighbouring text that one font can draw, from left to right."""
    faces, emoji = _faces()
    runs: list[tuple[str, _Face | None]] = []
    for cluster in clusters:
        previous = runs[-1][1] if runs else None
        if _is_emoji(cluster, faces, emoji):
            face = emoji
        else:
            first = ord(cluster[0])
            # Staying in one font keeps accents, joined letters and the spaces
            # between words of the same language together.
            if previous is not None and previous is not emoji and first in previous.characters and (
                previous is faces[0] or not cluster.isascii() or cluster == " "
            ):
                face = previous
            else:
                face = next((f for f in faces if first in f.characters), faces[0] if faces else None)
        if runs and runs[-1][1] is face:
            runs[-1] = (runs[-1][0] + cluster, face)
        else:
            runs.append((cluster, face))

    letter = next((c for cluster in clusters for c in cluster if c.isalpha()), "")
    if not _RIGHT_TO_LEFT.match(letter):
        return runs
    # A left-to-right part keeps its direction, but what was before it is now after it.
    return [
        (run if _RIGHT_TO_LEFT.search(run) else
         run[len(run.rstrip(" ")):] + run.strip(" ") + run[:len(run) - len(run.lstrip(" "))] if run.strip(" ") else run,
         face)
        for run, face in reversed(runs)
    ]


def _run_font(face: _Face | None, size: int, bold: bool) -> tuple[ImageFont.FreeTypeFont, float]:
    """The font for a run, and how much its result has to be scaled."""
    if face is not None and face is _faces()[1]:
        return _load(face.path, _EMOJI_SIZE), size / _EMOJI_SIZE
    return (face.at(size, bold) if face else font(size, bold)), 1.0


def _width(clusters: list[str], size: int, bold: bool) -> float:
    total = 0.0
    for text, face in _runs(clusters):
        run_font, scale = _run_font(face, size, bold)
        total += run_font.getlength(text) * scale
    return total


def _fit(text: str, size: int, bold: bool, max_width: float | None) -> list[str]:
    clusters = _clusters(text)
    if max_width is None or _width(clusters, size, bold) <= max_width:
        return clusters
    fits, too_long = 0, len(clusters)
    while too_long - fits > 1:
        middle = (fits + too_long) // 2
        if _width([*clusters[:middle], "…"], size, bold) <= max_width:
            fits = middle
        else:
            too_long = middle
    return [*clusters[:fits], "…"]


def text_width(text: str, size: int, *, bold: bool = False) -> float:
    """How wide draw_text() would draw this, in pixels."""
    return _width(_clusters(text), size, bold)


def draw_text(
    image: Image.Image,
    xy: tuple[float, float],
    text: str,
    size: int,
    fill="white",
    *,
    bold: bool = False,
    anchor: str = "la",
    max_width: float | None = None,
) -> float:
    """Draw one line of text on an RGB or RGBA image. Returns its width.

    ``anchor`` works as in Pillow: ``l``, ``m`` or ``r`` for where ``xy`` is
    across the text, then ``a``, ``m``, ``s`` or ``d`` for the top, the middle,
    the baseline or the bottom. Text wider than ``max_width`` ends in "…".
    """
    if len(anchor) != 2 or anchor[0] not in "lmr" or anchor[1] not in "amsd":
        raise ValueError(f"Unknown anchor {anchor!r}")

    clusters = _fit(text, size, bold, max_width)
    width = _width(clusters, size, bold)
    ascent, descent = font(size, bold).getmetrics()
    x = xy[0] - {"l": 0, "m": width / 2, "r": width}[anchor[0]]
    baseline = xy[1] + {"a": ascent, "m": (ascent - descent) / 2, "s": 0, "d": -descent}[anchor[1]]

    draw = ImageDraw.Draw(image)
    for run, face in _runs(clusters):
        run_font, scale = _run_font(face, size, bold)
        length = run_font.getlength(run)
        if scale == 1.0:
            draw.text((x, baseline), run, font=run_font, fill=fill, anchor="ls")
        else:
            _draw_emoji(image, (x, baseline), run, run_font, scale, length)
        x += length * scale
    return width


def _draw_emoji(image, position, run, emoji_font, scale, length) -> None:
    left, top, right, bottom = emoji_font.getbbox(run, anchor="ls")
    left, right = min(left, 0), max(right, round(length))
    if right <= left or bottom <= top:
        return
    drawn = Image.new("RGBA", (right - left, bottom - top))
    ImageDraw.Draw(drawn).text((-left, -top), run, font=emoji_font, anchor="ls", embedded_color=True)
    drawn = drawn.resize(
        (max(1, round(drawn.width * scale)), max(1, round(drawn.height * scale))), Image.Resampling.LANCZOS
    )

    x, y = round(position[0] + left * scale), round(position[1] + top * scale)
    if image.mode == "RGBA":
        # Unlike paste(), this keeps a transparent background transparent.
        layer = Image.new("RGBA", drawn.size)
        layer.paste(image.crop((x, y, x + drawn.width, y + drawn.height)))
        image.paste(Image.alpha_composite(layer, drawn), (x, y))
    else:
        image.paste(drawn, (x, y), drawn)
