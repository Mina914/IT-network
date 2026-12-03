"""Draw netmon.ico (the dashboard's favicon: three linked switches). Needs Pillow; only for
changing the icon, the build uses the committed netmon.ico."""
from pathlib import Path

from PIL import Image, ImageDraw

S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle([0, 0, S - 1, S - 1], radius=S // 4, fill=(16, 18, 22, 255))
pts = [(512, 272), (256, 736), (768, 736)]
w = 70
for a, b in ((0, 1), (0, 2), (1, 2)):
    d.line([pts[a], pts[b]], fill=(56, 189, 248, 255), width=w)
for x, y in pts:
    r = 118
    d.ellipse([x - r, y - r, x + r, y + r], fill=(16, 18, 22, 255), outline=(236, 238, 241, 255), width=w)
img.save(Path(__file__).with_name("netmon.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
