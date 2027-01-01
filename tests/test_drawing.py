"""Text on images. The tests of other languages need the Noto fonts, which the
bot's Docker image has:

    python -m unittest discover tests
"""

import sys
import unittest
import unittest.mock
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dopplerbot.plugins import drawing  # noqa: E402

FAMILY = "👨‍👩‍👧‍👦"


class ImagesTest(unittest.TestCase):
    def test_emoji_sequences_stay_whole(self):
        for emoji in (FAMILY, "🇮🇳", "👋🏽", "❤️", "1️⃣", "🏴󠁧󠁢󠁥󠁮󠁧󠁿"):
            self.assertEqual(drawing._clusters(f"a{emoji}b"), ["a", emoji, "b"])
        self.assertEqual(drawing._clusters("a\nb"), ["a", " ", "b"])

    def test_without_the_fonts(self):
        drawing._faces.cache_clear()
        self.addCleanup(drawing._faces.cache_clear)
        with unittest.mock.patch.object(drawing, "FONT_ROOT", Path("/nowhere")):
            image = Image.new("RGB", (200, 40))
            self.assertGreater(drawing.draw_text(image, (0, 0), "Hello 🎉", 20), 0)
            self.assertIsNotNone(image.getbbox())

    def test_too_long(self):
        image = Image.new("RGBA", (300, 60))
        self.assertLessEqual(drawing.draw_text(image, (0, 0), "A long name " * 9, 24, max_width=120), 120)
        self.assertLessEqual(image.getbbox()[2], 124)
        self.assertEqual(drawing.draw_text(image, (0, 0), "", 24), 0)

    def test_anchors(self):
        for anchor, (x, y) in {"la": (0, 0), "rd": (300, 100), "mm": (150, 50), "ls": (0, 50)}.items():
            image = Image.new("L", (300, 100))
            drawing.draw_text(image, (x, y), "Hxp", 40, 255, anchor=anchor)
            left, top, right, bottom = image.getbbox()
            self.assertTrue(right - left > 40 and bottom - top > 25, anchor)
        with self.assertRaises(ValueError):
            drawing.draw_text(image, (0, 0), "x", 40, anchor="zz")

    @unittest.skipUnless(drawing._faces()[1] and len(drawing._faces()[0]) > 50, "needs the Noto fonts")
    def test_every_part_gets_a_font_that_has_it(self):
        def fonts(text):
            return [(run, face.path.name) for run, face in drawing._runs(drawing._clusters(text))]

        self.assertEqual(fonts("Hira 🎉"), [("Hira ", "NotoSans-Regular.ttf"), ("🎉", "NotoColorEmoji.ttf")])
        self.assertEqual(fonts("©1 ❤️"), [("©1 ", "NotoSans-Regular.ttf"), ("❤️", "NotoColorEmoji.ttf")])
        self.assertEqual(fonts("ਸਤ ਸ੍ਰੀ"), [("ਸਤ ਸ੍ਰੀ", "NotoSansGurmukhi-Regular.ttf")])
        self.assertEqual(fonts("日本"), [("日本", "NotoSansCJK-Regular.ttc")])
        self.assertEqual(fonts("مرحبا Hi"), [("Hi", "NotoSans-Regular.ttf"), ("مرحبا ", "NotoSansArabic-Regular.ttf")])

        # One picture for the whole family, not four people.
        self.assertLess(drawing.text_width(FAMILY, 40), 60)

    @unittest.skipUnless(drawing._faces()[1], "needs the emoji font")
    def test_emoji_in_colour_on_a_transparent_image(self):
        image = Image.new("RGBA", (60, 60))
        drawing.draw_text(image, (-5, 0), "🔴", 40)
        self.assertEqual(image.getpixel((59, 59)), (0, 0, 0, 0))
        red, green, blue, alpha = image.getpixel((18, 24))
        self.assertTrue(red > 150 and green < 100 and alpha == 255)


if __name__ == "__main__":
    unittest.main()
