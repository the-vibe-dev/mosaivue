"""Render an optional transparent legacy label plane with the OS Pillow package."""
import json
import sys


def main() -> None:
    from PIL import Image, ImageDraw, ImageFont

    width, height, labels = json.load(sys.stdin)
    if width * height > 4096 * 2160:
        raise ValueError("Legacy label overlay exceeds supported resolution")
    image = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", max(14, height // 54))
    for x, y, w, h, text, position in labels:
        text = " ".join(text.split())[:100]
        while text and draw.textlength(text, font=font) + 16 > w:
            text = text[:-1]
        if not text or font.size + 12 > h:
            continue
        size = int(draw.textlength(text, font=font)) + 16
        left = x if "left" in position else x + w - size
        top = y if "top" in position else y + h - font.size - 12
        draw.rectangle((left, top, left + size - 1, top + font.size + 11), fill=(0, 0, 0, 190))
        draw.text((left + 8, top + 4), text, font=font, fill="white")
    image.save(sys.argv[1], compress_level=1)


if __name__ == "__main__":
    main()
