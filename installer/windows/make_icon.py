"""Draws theseus.ico from the logo in theseus/style.py: two overlapping blocks, the old version
(ink) and the new one (orange), on a paper tile so it reads on dark and light taskbars.
Run: python make_icon.py"""
from PIL import Image, ImageDraw

S = 1024  # drawn large, then scaled down per size for clean edges
INK, ORANGE, PAPER = (27, 36, 51, 255), (232, 118, 44, 255), (246, 244, 238, 255)
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((32, 32, S - 32, S - 32), radius=200, fill=PAPER)
d.rounded_rectangle((170, 170, 650, 650), radius=90, fill=INK)
d.rounded_rectangle((374 - 28, 374 - 28, 854 + 28, 854 + 28), radius=110, fill=PAPER)  # the gap between blocks
d.rounded_rectangle((374, 374, 854, 854), radius=90, fill=ORANGE)
img.save("theseus.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
img.resize((256, 256), Image.LANCZOS).save("work/icon-preview.png")
