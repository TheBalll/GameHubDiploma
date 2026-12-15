from colorsys import hsv_to_rgb
from random import Random

from PIL import Image, ImageDraw


def palette(index):
    hue = (index * 0.618) % 1
    return tuple(tuple(round(channel * 255) for channel in hsv_to_rgb(hue, saturation, light))
                 for saturation, light in ((0.60, 0.37), (0.50, 0.66), (0.35, 0.93)))


def road(draw, width, height, ink, light, rng):
    horizon = int(height * 0.42)
    bend = rng.randrange(width // 3, 2 * width // 3)
    draw.polygon(((bend - 14, horizon), (bend + 20, horizon), (width, height), (22, height)), fill=ink)
    draw.line([(bend, horizon), (width // 2, height)], fill=light, width=3)
    for step in range(1, 6):
        y = horizon + step * step * 5
        length = step * 23
        draw.line((bend - length, y, bend + length, y), fill=light, width=2)


def landscape(draw, width, height, ink, light, rng):
    for layer in range(2):
        baseline = height // 2 + layer * 40
        peaks = [(x, baseline - rng.randrange(16, 95)) for x in range(0, width + 100, 65)]
        draw.polygon([*peaks, (width, height), (0, height)], fill=light if layer == 0 else ink)
    draw.ellipse((width * 0.66, 22, width * 0.80, 85), fill=light)


def constellations(draw, width, height, ink, light, rng):
    nodes = [(rng.randrange(12, width - 12), rng.randrange(12, height - 38)) for _ in range(28)]
    for x, y in nodes:
        draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=light)
    for key in range(0, len(nodes) - 4, 4):
        draw.line(nodes[key:key + 4], fill=light, width=1)
    draw.arc((width // 2 - 80, 45, width // 2 + 95, 205), 14, 333, fill=ink, width=8)


def towers(draw, width, height, ink, light, rng):
    for x in range(-5, width, 43):
        top = rng.randrange(30, height - 55)
        draw.rectangle((x, top, x + 35, height), fill=ink)
        for row in range(top + 10, height - 35, 16):
            if rng.randrange(3):
                draw.line((x + 8, row, x + 24, row), fill=light, width=3)


def tiles(draw, width, height, ink, light, rng):
    for x in range(10, width, 48):
        for y in range(10, height - 35, 48):
            if rng.randrange(3):
                draw.rounded_rectangle((x, y, x + 36, y + 36), radius=8, outline=light, width=2)
                if rng.randrange(2):
                    draw.ellipse((x + 10, y + 10, x + 26, y + 26), fill=ink)


SCENES = {
    "Racing": road, "Adventure": landscape, "Sandbox": landscape, "RPG": landscape, "Platformer": landscape,
    "Strategy": towers, "Action": towers, "Stealth": towers, "Simulation": constellations,
    "Puzzle": tiles, "Co-op": tiles, "Rhythm": tiles,
}


def demo_cover(directory, slug, label, genre, index, *, banner=False):
    width, height = (720, 280) if banner else (440, 250)
    background, ink, light = palette(index)
    image = Image.new("RGB", (width, height), background)
    draw = ImageDraw.Draw(image)
    scene = next((SCENES[tag.strip()] for tag in genre.split(",") if tag.strip() in SCENES), landscape)
    scene(draw, width, height, ink, light, Random(index * 103 + banner))
    draw.rectangle((0, height - 49, width, height), fill="#171626")
    draw.text((18, height - 39), label, fill="#ffffff", font_size=25)
    path = directory / f"{slug}.png"
    image.save(path)
    return "/games-demo-assets/" + path.name
