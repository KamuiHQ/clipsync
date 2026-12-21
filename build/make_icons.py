"""Рисует иконку ClipSync: icon.png (1024), icon.ico (Windows). На Mac .icns собирается из png в сборке."""
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

S = 1024
out = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
k = 4  # рисуем крупнее и уменьшаем — так края гладкие
W = S * k

def rr(d, box, r, **kw):
    d.rounded_rectangle([c * k for c in box], radius=r * k, **kw)

# фон: «сквиркл» с вертикальным градиентом
bg = Image.new("RGBA", (W, W), (0, 0, 0, 0))
grad = Image.new("RGBA", (W, W))
gd = ImageDraw.Draw(grad)
top, bot = (64, 140, 255), (22, 72, 230)
for y in range(W):
    t = y / W
    gd.line([(0, y), (W, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bot)) + (255,))
mask = Image.new("L", (W, W), 0)
rr(ImageDraw.Draw(mask), (100, 100, 924, 924), 185, fill=255)
bg.paste(grad, (0, 0), mask)

# мягкая тень под планшетом
sh = Image.new("RGBA", (W, W), (0, 0, 0, 0))
rr(ImageDraw.Draw(sh), (300, 270, 724, 800), 60, fill=(0, 20, 80, 110))
sh = sh.filter(ImageFilter.GaussianBlur(28 * k))
bg.alpha_composite(sh, (0, 14 * k))

d = ImageDraw.Draw(bg)
# планшет
rr(d, (300, 250, 724, 790), 60, fill=(255, 255, 255, 255))
# зажим
rr(d, (420, 210, 604, 300), 34, fill=(225, 234, 255, 255))
rr(d, (452, 236, 572, 272), 18, fill=(40, 100, 245, 255))
# строки текста
for i, w in enumerate([300, 240, 270]):
    y = 380 + i * 82
    rr(d, (362, y, 362 + w, y + 34), 17, fill=(196, 212, 245, 255))
# значок синхронизации — две стрелки по кругу в кружке
cx, cy, R = 668, 700, 132
d.ellipse([(cx - R) * k, (cy - R) * k, (cx + R) * k, (cy + R) * k], fill=(255, 159, 10, 255))
d.ellipse([(cx - R) * k, (cy - R) * k, (cx + R) * k, (cy + R) * k], outline=(255, 255, 255, 255), width=18 * k)
r = 62
lw = 22 * k
box = [(cx - r) * k, (cy - r) * k, (cx + r) * k, (cy + r) * k]
d.arc(box, 200, 330, fill=(255, 255, 255, 255), width=lw)
d.arc(box, 20, 150, fill=(255, 255, 255, 255), width=lw)
import math
def head(angle_deg, direction):
    a = math.radians(angle_deg)
    px, py = cx + r * math.cos(a), cy + r * math.sin(a)
    t = a + direction * math.pi / 2         # касательная
    L = 40
    p1 = (px + L * math.cos(t), py + L * math.sin(t))
    p2 = (px + L * 0.75 * math.cos(t + 2.3 * direction), py + L * 0.75 * math.sin(t + 2.3 * direction))
    p3 = (px + L * 0.75 * math.cos(t - 2.3 * direction), py + L * 0.75 * math.sin(t - 2.3 * direction))
    d.polygon([(x * k, y * k) for x, y in (p1, p2, p3)], fill=(255, 255, 255, 255))
head(330, 1)
head(150, 1)

icon = bg.resize((S, S), Image.LANCZOS)
out.mkdir(parents=True, exist_ok=True)
icon.save(out / "icon.png")
icon.save(out / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("ok", out)
