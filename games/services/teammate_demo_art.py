"""Original pixel landscapes for the temporary, offline Teammates catalog."""

from random import Random

from PIL import Image, ImageColor, ImageDraw


# Zenith, horizon, sun, distant hills, near hills, foreground.
PALETTES = (
    ("#30205e", "#ff8669", "#ffdc97", "#a34778", "#612c6b", "#251850"),
    ("#162974", "#44e2e1", "#d0ffea", "#357ac1", "#21418c", "#121c56"),
    ("#411294", "#fb74bb", "#ffdb80", "#9851cc", "#5230a0", "#241958"),
    ("#08456f", "#83f3bc", "#fff2ad", "#348fa1", "#166578", "#0a344e"),
    ("#651952", "#ffae6e", "#fff9ad", "#c64c65", "#762455", "#301735"),
    ("#101350", "#8583ff", "#affffa", "#4645be", "#2b2880", "#17114e"),
)


def skyline(draw, rng, shade, light):
    for x in range(-4, 320, 16):
        top = rng.randint(55, 105)
        draw.rectangle((x, top, x + 14, 146), fill=shade)
        draw.rectangle((x + 4, top - 4, x + 10, top), fill=shade)
        if top < 79:
            draw.line((x + 7, top - 15, x + 7, top), fill=shade)
            draw.point((x + 7, top - 16), fill=light)
        for y in range(top + 3, 135, 5):
            for col in (2, 6, 10):
                if rng.randrange(4) == 0:
                    draw.line((x + col, y, x + col + 1, y), fill=light)


def highway(draw, center, dark, light, horizon):
    draw.polygon([(center, 91), (370, 160), (-50, 160)], fill=dark)
    for edge in (-46, -26, 100, 220, 346, 366):
        draw.line((center, 91, edge, 160), fill=light if edge in (-26, 346) else horizon, width=2)
    for y in (95, 102, 117, 143):
        x = center + (160 - center) * (y - 91) / 69
        draw.line((x, y, x, y + (y - 90) // 4), fill=light, width=2)


def forest(draw, rng, shade):
    for x in range(0, 330, 7):
        height = rng.randint(14, 45) + abs(160 - x) // 4
        for y in (0, 10, 20):
            tip = 145 - height + y
            draw.polygon([(x, tip), (x - 9, tip + height // 2), (x + 9, tip + height // 2)], fill=shade)


def game_cover(directory, slug, label, genre, index):
    rng = Random(label)
    top, horizon, light, far, near, dark = PALETTES[index % len(PALETTES)]
    image = Image.new("RGB", (320, 160), dark)
    sky = Image.new("RGB", (1, 2), top)
    sky.putpixel((0, 1), ImageColor.getrgb(horizon))
    image.paste(sky.resize((320, 116), Image.Resampling.BILINEAR))
    draw = ImageDraw.Draw(image)
    for _ in range(90):
        x, y = rng.randrange(320), rng.randrange(74)
        draw.point((x, y), fill=light)
        if rng.randrange(12) == 0:
            draw.line((x - 1, y, x + 1, y), fill=light)
            draw.line((x, y - 2, x, y + 2), fill=light)

    center = rng.randint(92, 206)
    draw.ellipse((center - 32, 27, center + 32, 91), fill=light)
    if genre in {"Simulation", "Puzzle", "Strategy"}:
        draw.ellipse((center - 56, 49, center + 56, 69), outline=light, width=2)
        draw.arc((center - 56, 49, center + 56, 69), 58, 122, fill=far, width=2)
        draw.ellipse((center + 44, 34, center + 51, 41), fill=horizon)
    else:
        for y in range(62, 88, 6):
            draw.line((center - 32, y, center + 32, y), fill=horizon, width=(y - 55) // 7)
    for base, shade in ((73, far), (96, near), (123, dark)):
        ridge = [(x, base + rng.randint(-16, 15) - abs(x - center) // 6) for x in range(0, 341, 20)]
        draw.polygon([*ridge, (340, 160), (0, 160)], fill=shade)

    if genre == "Rhythm":
        for x in range(0, 320, 8):
            height = rng.randint(2, 8) + abs(center - x) // 22
            for step in range(height):
                y = 154 - step * 5
                draw.rectangle((x, y, x + 5, y + 2), fill=light if step == height - 1 else horizon)
    elif genre in {"Strategy", "Stealth", "Action"}:
        skyline(draw, rng, dark, light)
    elif genre in {"Racing", "Platformer"}:
        highway(draw, center, dark, light, horizon)
    elif genre == "Simulation":
        for _ in range(7):
            x, y = rng.randrange(320), rng.randrange(65)
            draw.line((x, y, x + 32, y + 15), fill=far)
            draw.ellipse((x + 30, y + 13, x + 33, y + 16), fill=light)
    elif genre == "Puzzle":
        for x, y in ((66, 77), (232, 90), (200, 113)):
            draw.polygon([(x, y - 13), (x + 7, y), (x, y + 10), (x - 7, y)], fill=light)
            draw.polygon([(x, y - 13), (x + 7, y), (x, y + 10)], fill=horizon)
    else:
        forest(draw, rng, dark)
    path = directory / f"{slug}.png"
    image.resize((640, 320), Image.Resampling.NEAREST).save(path)
    return "/games-demo-assets/" + path.name
