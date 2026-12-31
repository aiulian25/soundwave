#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../frontend/public"
python3 - <<'PY'
from pathlib import Path
from PIL import Image, ImageOps

icons = Path("img/icons")
with Image.open("img/logo.png") as source:
    logo = source.convert("RGBA")
icons.mkdir(parents=True, exist_ok=True)


def square(size, inset=0):
    side = size - 2 * inset
    fitted = ImageOps.contain(logo, (side, side), Image.Resampling.LANCZOS)
    image = Image.new("RGBA", (size, size))
    image.paste(fitted, ((size - fitted.width) // 2, (size - fitted.height) // 2))
    return image


for size in (72, 96, 128, 144, 152, 192, 384, 512):
    square(size).save(icons / f"icon-{size}x{size}.png")
for size in (192, 512):
    square(size, round(size / 10)).save(icons / f"icon-{size}x{size}-maskable.png")
square(180).save(icons / "apple-touch-icon.png")
favicon = Path("img/favicon.ico")
square(48).save(favicon, sizes=[(16, 16), (32, 32), (48, 48)])
Path("favicon.ico").write_bytes(favicon.read_bytes())
PY
