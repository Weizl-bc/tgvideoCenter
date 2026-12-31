"""仅使用临时合成素材的本机验收入口。"""

import argparse
import asyncio
import errno
import math
import os
import random
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageColor

BACKEND = Path(__file__).resolve().parent
FRONTEND = BACKEND.parent / "front"
TEMP_PARENT = "/private/tmp" if sys.platform == "darwin" else "/tmp"
PORT = 8765
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


@dataclass(frozen=True)
class Scene:
    name: str
    kind: str
    palette: tuple[str, ...]
    portrait: bool = False


SCENES = (
    Scene("雪峰晨湖", "mountain", ("18294f", "ee8290", "ffe4a1", "496e9d", "203d68", "142d49")),
    Scene("珊瑚拱廊", "arcade", ("542e70", "fa8068", "ffdb9a", "ce5064", "863d76", "402b62"), True),
    Scene("翡翠群岛", "islands", ("1878aa", "72dce0", "ffe0a0", "29b4ac", "08788d", "11466d")),
    Scene("紫霞峡谷", "canyon", ("302760", "bd67ad", "ffd2ab", "a25289", "713c81", "402e64"), True),
    Scene("琥珀庭院", "courtyard", ("283c76", "e28a64", "ffe3a3", "db8454", "a64d47", "57334d")),
    Scene("金色沙丘", "dunes", ("405298", "f39085", "ffe4a0", "df8c4c", "ad5b47", "713c4c"), True),
    Scene("极光群峰", "aurora", ("0b1740", "18496a", "77ebba", "355894", "203569", "111e40")),
    Scene("玻璃花园", "glass", ("25386d", "54c3c3", "b4f1d7", "428ea2", "516bb1", "303961"), True),
    Scene("云海山谷", "mist", ("32598a", "9dd0d8", "fff0bf", "6896ad", "426b88", "234663")),
    Scene("玫瑰庭台", "terraces", ("614080", "f29aaf", "ffe3bd", "dc7794", "a4568c", "543e78"), True),
)


def color(value):
    return ImageColor.getrgb("#" + value)


def mix(a, b, amount):
    return tuple(round(x + (y - x) * amount) for x, y in zip(a, b))


def gradient(size, stops):
    width, height = size
    image = Image.new("RGB", size)
    draw = ImageDraw.Draw(image)
    for y in range(height):
        position = y / max(1, height - 1)
        for (start, first), (end, second) in zip(stops, stops[1:]):
            if position <= end:
                shade = mix(first, second, max(0, (position - start) / (end - start)))
                draw.line((0, y, width, y), fill=shade)
                break
    return image


def glow(image, x, y, radius, tint):
    width, height = image.size
    mask = Image.new("L", (max(1, width // 5), max(1, height // 5)))
    draw = ImageDraw.Draw(mask)
    cx, cy, r = x * mask.width, y * mask.height, radius * min(mask.size)
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=160)
    mask = mask.filter(ImageFilter.GaussianBlur(max(1, r * 0.7))).resize(image.size, Image.Resampling.BICUBIC)
    return Image.composite(Image.new("RGB", image.size, tint), image, mask)


def polygon(draw, points, shade):
    draw.polygon(points, fill=shade)


def shaded_polygon(image, points, light, dark):
    """在多边形内铺渐变，保留清晰的轮廓。"""
    left = max(0, int(min(p[0] for p in points)))
    top = max(0, int(min(p[1] for p in points)))
    right = min(image.width, int(max(p[0] for p in points)) + 1)
    bottom = min(image.height, int(max(p[1] for p in points)) + 1)
    if left >= right or top >= bottom:
        return
    size = right - left, bottom - top
    mask = Image.new("L", size)
    ImageDraw.Draw(mask).polygon([(x - left, y - top) for x, y in points], fill=255)
    fill = gradient(size, [(0, light), (1, dark)])
    image.paste(fill, (left, top), mask)


def sky_details(image, rng, stars=False):
    width, height = image.size
    draw = ImageDraw.Draw(image)
    if stars:
        for _ in range(190):
            x, y = rng.randrange(width), rng.randrange(max(1, int(height * .52)))
            r = rng.choice((1, 1, 1, 2))
            draw.ellipse((x, y, x + r, y + r), fill=(193, 227, 244))
    else:
        overlay = Image.new("RGBA", image.size)
        clouds = ImageDraw.Draw(overlay)
        for _ in range(15):
            x, y = rng.uniform(-.1, .95) * width, rng.uniform(.08, .4) * height
            length, thickness = rng.uniform(.06, .23) * width, rng.uniform(.003, .014) * height
            clouds.ellipse((x, y, x + length, y + thickness), fill=(255, 231, 218, rng.randint(22, 65)))
        overlay = overlay.filter(ImageFilter.GaussianBlur(max(1, width / 270)))
        image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
    return image


def mountain_scene(image, palette, rng, aurora=False, mist=False):
    width, height = image.size
    draw = ImageDraw.Draw(image)
    for layer in range(4):
        baseline = (.46, .55, .64, .72)[layer]
        amplitude = (.14, .12, .10, .07)[layer]
        phases = [rng.random() * math.tau for _ in range(3)]
        ridge = []
        for i in range(101):
            x = i / 100
            value = (.55 * math.sin(x * 10 + phases[0]) + .28 * math.sin(x * 23 + phases[1])
                     + .17 * math.sin(x * 49 + phases[2]))
            ridge.append((x * width, (baseline + amplitude * value) * height))
        shade = mix(palette[3], palette[5], layer / 3)
        shaded_polygon(image, ridge + [(width, height), (0, height)],
                       mix(shade, palette[2], .12 if layer < 2 else .02), shade)
        if layer == 0 and not aurora:
            for i in range(2, 99):
                if ridge[i][1] < ridge[i - 1][1] and ridge[i][1] < ridge[i + 1][1]:
                    x, y = ridge[i]
                    polygon(draw, [(x, y), ridge[max(0, i - 3)], (x - width * .012, y + height * .035),
                                   (x + width * .008, y + height * .027),
                                   (x + width * .026, y + height * .055), ridge[min(100, i + 3)]],
                            mix(shade, (246, 238, 223), .83))
        for i in range(3, 98, 3):
            x, y = ridge[i]
            polygon(draw, [(x, y), ridge[i + 2], (x + width * .035, min(height, y + height * .10))],
                    mix(shade, palette[2] if i % 2 else palette[5], .08 if layer > 1 else .16))
        if mist and layer in (0, 1):
            clouds = Image.new("RGBA", image.size)
            cloud_draw = ImageDraw.Draw(clouds)
            for _ in range(70):
                x = rng.uniform(-.1, 1) * width
                y = (.51 + layer * .10 + rng.uniform(-.025, .025)) * height
                rx, ry = rng.uniform(.025, .13) * width, rng.uniform(.006, .026) * height
                cloud_draw.ellipse((x - rx, y - ry, x + rx, y + ry), fill=(*palette[2], 95))
            clouds = clouds.filter(ImageFilter.GaussianBlur(max(2, height * .012)))
            image.paste(clouds, (0, 0), clouds.getchannel("A"))
    reflection = image.crop((0, int(height * .55), width, int(height * .77)))
    reflection = reflection.transpose(Image.Transpose.FLIP_TOP_BOTTOM).resize((width, int(height * .23)))
    water = gradient((width, max(1, int(height * .23))),
                     [(0, mix(palette[4], palette[2], .34)), (1, palette[5])])
    water = Image.blend(water, reflection, .35)
    image.paste(water, (0, int(height * .77)))
    draw = ImageDraw.Draw(image)
    for _ in range(150):
        y = rng.uniform(.78, 1) * height
        x = rng.uniform(0, width)
        length = rng.uniform(.004, .065) * width * (y / height)
        draw.line((x, y, x + length, y), fill=mix(palette[5], palette[2], rng.uniform(.12, .42)),
                  width=max(1, int(height / 950)))
    shore = [(i * width / 100, height * (.86 + .18 * (i / 100) ** .45)) for i in range(41)]
    polygon(draw, [(0, height)] + shore + [(width * .40, height)], mix(palette[5], (10, 31, 40), .42))
    for _ in range(95):
        x = rng.uniform(0, .36) * width
        edge = .86 + .18 * (x / width) ** .45
        base = rng.uniform(edge, min(1.03, edge + .11)) * height
        size = rng.uniform(.018, .070) * height
        tree(draw, x, base, size, mix(palette[5], (9, 27, 36), .5), mix(palette[4], (29, 82, 70), .40))


def tree(draw, x, base, size, dark, light):
    draw.line((x, base - size * .6, x, base), fill=dark, width=max(1, int(size / 25)))
    for tier in range(5):
        top = base - size + tier * size * .15
        half = size * (.07 + tier * .034)
        bottom = top + size * .32
        polygon(draw, [(x, top), (x - half, bottom), (x - half * .15, bottom - size * .03),
                       (x + half, bottom)], dark)
        polygon(draw, [(x, top), (x - half, bottom), (x - half * .12, bottom - size * .035)],
                mix(dark, light, .65))


def dunes_scene(image, palette, rng):
    width, height = image.size
    draw = ImageDraw.Draw(image)
    for layer in range(5):
        phase = rng.random() * math.tau
        baseline = .43 + .12 * layer
        amplitude = .10 - .009 * layer
        ridge = [(i * width / 100, height * (baseline + amplitude * math.sin(i / 100 * 5 + phase)))
                 for i in range(101)]
        shade = mix(palette[3], palette[5], layer / 4)
        shaded_polygon(image, ridge + [(width, height), (0, height)],
                       mix(shade, palette[2], .26), mix(shade, palette[5], .3))
        for index in range(1, 26):
            offset = index * height * .005
            line = [(x, y + offset) for x, y in ridge if y + offset < height]
            if len(line) > 1:
                draw.line(line, fill=mix(shade, palette[2], .17), width=max(1, width // 900))
    return image


def island_scene(image, palette, rng):
    width, height = image.size
    water = gradient((width, max(1, int(height * .55))),
                     [(0, palette[3]), (.35, palette[4]), (1, palette[5])])
    image.paste(water, (0, int(height * .45)))
    draw = ImageDraw.Draw(image)
    for _ in range(520):
        x, y = rng.uniform(0, width), rng.uniform(.46, 1) * height
        draw.line((x, y, x + rng.uniform(.002, .035) * width, y),
                  fill=mix(palette[4], palette[2], rng.uniform(.12, .38)), width=max(1, width // 1000))
    for cx, cy, rx, ry in ((.18, .51, .12, .025), (.72, .57, .18, .045),
                            (.38, .77, .29, .105), (.92, .88, .12, .05)):
        phase = rng.random() * math.tau

        def coast(scale):
            points = []
            for i in range(120):
                a = i / 120 * math.tau
                radius = scale * (1 + .15 * math.sin(3 * a + phase) + .09 * math.sin(7 * a))
                points.append(((cx + rx * radius * math.cos(a)) * width,
                               (cy + ry * radius * math.sin(a)) * height))
            return points

        for scale, shade in ((1.32, mix(palette[3], palette[4], .38)),
                             (1.16, mix(palette[3], palette[2], .31)),
                             (1.03, mix(palette[2], (240, 197, 123), .42)),
                             (.92, (58, 121, 79))):
            polygon(draw, coast(scale), shade)
        for _ in range(320):
            a, r = rng.random() * math.tau, math.sqrt(rng.random()) * .77
            x = (cx + rx * r * math.cos(a)) * width
            y = (cy + ry * r * math.sin(a)) * height
            radius = rng.uniform(.0012, .004) * width
            shade = rng.choice(((50, 114, 72), (74, 145, 78), (101, 158, 84), (38, 101, 73)))
            draw.ellipse((x - radius, y - radius * .6, x + radius, y + radius * .7), fill=shade)
    for cx, cy in ((.77, .78), (.82, .83)):
        x, y = cx * width, cy * height
        draw.line((x - width * .045, y + height * .016, x, y), fill=palette[3], width=max(1, width // 500))
        polygon(draw, [(x - width * .012, y), (x + width * .012, y - height * .008),
                       (x + width * .003, y + height * .006)], (255, 242, 201))
    return image


def canyon_scene(image, palette, rng):
    width, height = image.size
    draw = ImageDraw.Draw(image)
    for layer in range(3):
        ridge = [(i * width / 80, height * (.40 + layer * .075 + .035 * math.sin(i / 80 * 10 + layer)
                                            + .012 * math.sin(i * .7))) for i in range(81)]
        shaded_polygon(image, ridge + [(width, height), (0, height)],
                       mix(palette[3], palette[2], .23 - layer * .05),
                       mix(palette[4], palette[5], layer / 3))
    river = []
    for i in range(61):
        t = i / 60
        center = .51 + .14 * math.sin(t * 7 - .7) * t
        river.append((center * width, (.57 + .43 * t) * height, (.004 + .15 * t * t) * width))
    polygon(draw, [(x - r, y) for x, y, r in river] + [(x + r, y) for x, y, r in reversed(river)],
            mix(palette[2], (80, 171, 185), .62))
    for side in (0, 1):
        edge = []
        for i in range(81):
            t = i / 80
            inset = (.12 + .32 * (1 - t) + .035 * math.sin(t * 21 + side)) * width
            edge.append((inset if not side else width - inset, (.24 + .76 * t) * height))
        outside = 0 if not side else width
        wall = [(outside, 0), (outside, height)] + list(reversed(edge)) + [(outside, .18 * height)]
        shaded_polygon(image, wall, mix(palette[3], palette[2], .30), palette[5])
        mask = Image.new("L", image.size)
        ImageDraw.Draw(mask).polygon(wall, fill=255)
        overlay = Image.new("RGBA", image.size)
        lines = ImageDraw.Draw(overlay)
        for n in range(42):
            y = (.20 + n * .021) * height
            points = [(i * width / 60, y + height * (.035 * math.sin(i / 60 * 5 + side)
                       + .006 * math.sin(i * .6 + n * .2))) for i in range(61)]
            lines.line(points, fill=(*mix(palette[2], palette[3], .55), 80 if n % 4 else 160),
                       width=max(1, width // (500 if n % 4 else 260)))
        overlay.putalpha(ImageChops.multiply(overlay.getchannel("A"), mask))
        image.paste(overlay, (0, 0), overlay)
    return image


def quad_point(quad, u, v):
    a, b, c, d = quad
    return tuple((1 - v) * ((1 - u) * a[i] + u * b[i]) + v * ((1 - u) * d[i] + u * c[i])
                 for i in (0, 1))


def arch_points(quad, center, radius, top, bottom):
    spring = top + radius * 1.55
    points = [(center - radius, bottom)]
    points += [(center + radius * math.cos(a), spring - radius * 1.55 * math.sin(a))
               for a in (math.pi - i * math.pi / 30 for i in range(31))]
    points.append((center + radius, bottom))
    return [quad_point(quad, u, v) for u, v in points]


def arcade_scene(image, palette, rng):
    w, h = image.size
    floor = gradient((w, int(h * .43)), [(0, palette[3]), (1, palette[5])])
    image.paste(floor, (0, int(h * .57)))
    draw = ImageDraw.Draw(image)
    for i in range(-9, 15):
        draw.line((w * (.82 + i * .022), h * .57, w * (.50 + i * .15), h),
                  fill=mix(palette[4], palette[2], .26), width=max(1, w // 800))
    for y in (.61, .66, .74, .85, .98):
        draw.line((0, h * y, w, h * y), fill=mix(palette[4], palette[2], .25))
    facade = [(w * .04, h * .18), (w * .89, h * .39), (w * .89, h * .69), (w * .04, h * .91)]
    shaded_polygon(image, facade, mix(palette[3], palette[2], .30), palette[4])
    roof = [facade[0], (w * .18, h * .13), (w * .98, h * .36), facade[1]]
    polygon(draw, roof, palette[2])
    for i in range(4):
        center = .14 + i * .23
        radius = .088
        shaded_polygon(image, arch_points(facade, center, radius + .025, .17, .96),
                       palette[2], mix(palette[3], palette[2], .3))
        shaded_polygon(image, arch_points(facade, center, radius, .20, .97),
                       palette[5], mix(palette[4], palette[3], .34))
        for offset in (-.018, .0, .018):
            a, b = quad_point(facade, center + radius + .031 + offset, .45), quad_point(
                facade, center + radius + .031 + offset, .93)
            draw.line((a, b), fill=mix(palette[3], palette[2], .36), width=max(1, w // 500))
    for v in (.08, .115, .965):
        draw.line((quad_point(facade, 0, v), quad_point(facade, 1, v)),
                  fill=palette[2], width=max(2, w // 220))
    return image


def courtyard_scene(image, palette, rng):
    w, h = image.size
    image.paste(gradient((w, int(h * .40)), [(0, palette[3]), (1, palette[5])]), (0, int(h * .60)))
    draw = ImageDraw.Draw(image)
    facade = [(w * .08, h * .35), (w * .90, h * .35), (w * .90, h * .68), (w * .08, h * .68)]
    shaded_polygon(image, facade, mix(palette[3], palette[2], .4), palette[4])
    for i in range(9):
        center = .065 + i * .108
        polygon(draw, arch_points(facade, center, .043, .22, .94), palette[5])
        draw.line((quad_point(facade, center - .047, .43), quad_point(facade, center - .047, .94)),
                  fill=palette[2], width=max(2, w // 350))
    draw.rectangle((w * .06, h * .33, w * .92, h * .36), fill=palette[2])
    for cx, radius in ((.25, .08), (.50, .13), (.75, .08)):
        x, y, r = cx * w, .33 * h, radius * w
        draw.pieslice((x - r, y - r * 1.14, x + r, y + r * .40), 180, 360,
                      fill=mix(palette[3], palette[2], .30))
        draw.line((x, y - r * .77, x, y - r * .97), fill=palette[2], width=max(2, w // 300))
        for j in range(-3, 4):
            x2 = x + r * j / 4
            draw.line((x, y - r * .75, x2, y), fill=mix(palette[2], palette[3], .45))
    pool = [(w * .33, h * .72), (w * .67, h * .72), (w * .91, h * .96), (w * .09, h * .96)]
    polygon(draw, pool, palette[2])
    inner = [quad_point(pool, u, v) for u, v in ((.025, .06), (.975, .06), (.975, .93), (.025, .93))]
    shaded_polygon(image, inner, (104, 194, 185), (35, 108, 132))
    for _ in range(55):
        x, y = rng.uniform(.30, .70) * w, rng.uniform(.77, .92) * h
        draw.line((x, y, x + w * .018, y), fill=(123, 191, 184))
    for x in (.10, .19, .81, .90):
        draw.ellipse(((x - .018) * w, .71 * h, (x + .018) * w, .735 * h), fill=palette[2])
        draw.line((x * w, .62 * h, x * w, .72 * h), fill=palette[5], width=max(2, w // 300))
        draw.ellipse(((x - .019) * w, .53 * h, (x + .019) * w, .68 * h), fill=(58, 115, 87))
    return image


def glass_scene(image, palette, rng):
    w, h = image.size
    image.paste(gradient((w, int(h * .38)), [(0, palette[3]), (1, palette[5])]), (0, int(h * .62)))
    draw = ImageDraw.Draw(image)
    for i in range(-8, 13):
        draw.line((w * (.48 + i * .018), h * .62, w * (.48 + i * .11), h),
                  fill=mix(palette[3], palette[2], .23))
    for cx, base, bw, bh in ((.22, .72, .23, .42), (.67, .74, .27, .55), (.43, .82, .20, .34)):
        x, y, bw, bh, depth = cx * w, base * h, bw * w, bh * h, w * .10
        front = [(x - bw / 2, y - bh), (x + bw / 2, y - bh + h * .025),
                 (x + bw / 2, y), (x - bw / 2, y - h * .025)]
        side = [front[1], (front[1][0] + depth, front[1][1] - h * .06),
                (front[2][0] + depth, front[2][1] - h * .06), front[2]]
        shaded_polygon(image, front, palette[2], palette[3])
        shaded_polygon(image, side, palette[3], palette[5])
        polygon(draw, [front[0], (front[0][0] + depth, front[0][1] - h * .06), side[1], front[1]],
                mix(palette[2], (255, 255, 255), .4))
        for quad in (front, side):
            for u in (i / 6 for i in range(1, 6)):
                draw.line((quad_point(quad, u, 0), quad_point(quad, u, 1)),
                          fill=mix(palette[2], palette[3], .50), width=max(1, w // 350))
            for v in (i / 12 for i in range(1, 12)):
                draw.line((quad_point(quad, 0, v), quad_point(quad, 1, v)),
                          fill=mix(palette[2], palette[4], .48), width=max(1, w // 350))
            polygon(draw, [quad_point(quad, u, v) for u, v in ((.08, .06), (.30, .06), (.78, .92), (.62, .92))],
                    mix(palette[2], palette[3], .40))
    return image


def terraces_scene(image, palette, rng):
    w, h = image.size
    image.paste(gradient((w, int(h * .46)), [(0, palette[1]), (1, palette[5])]), (0, int(h * .54)))
    draw = ImageDraw.Draw(image)
    for cx, cy, scale in ((.29, .56, .76), (.75, .63, .72), (.43, .81, 1.22)):
        x, y, s = cx * w, cy * h, scale * w
        for layer in range(4):
            radius = s * (.25 - layer * .038)
            base = y - layer * h * .036
            top = [(x - radius, base), (x, base - radius * .40), (x + radius, base),
                   (x, base + radius * .40)]
            left = [top[0], top[3], (x, base + radius * .40 + h * .04), (x - radius, base + h * .04)]
            right = [top[3], top[2], (x + radius, base + h * .04), (x, base + radius * .40 + h * .04)]
            shaded_polygon(image, left, palette[3], palette[4])
            shaded_polygon(image, right, palette[4], palette[5])
            shaded_polygon(image, top, palette[2], mix(palette[2], palette[3], .48))
        r = s * .037
        platform = y - h * .108
        top = platform - r * .85
        draw.ellipse((x - r, top - r, x + r, top + r), fill=palette[2])
        draw.ellipse((x - r * .74, top - r * .8, x + r * .82, top + r * .80), fill=palette[3])
        draw.ellipse((x - r * .41, top - r * .56, x - r * .08, top - r * .20), fill=palette[2])
        for offset in (-.08, .08):
            tx = x + offset * s
            draw.line((tx, platform, tx, platform - h * .035), fill=palette[5], width=max(1, w // 300))
            draw.ellipse((tx - s * .015, platform - h * .065, tx + s * .015, platform - h * .02),
                         fill=(88, 153, 130))
    return image


def render_scene(scene, index, size=None):
    size = size or ((810, 1440) if scene.portrait else (1440, 810))
    rng = random.Random(8701 + index * 101)
    palette = tuple(map(color, scene.palette))
    image = gradient(size, [(0, palette[0]), (.45, palette[1]), (.62, palette[2]), (1, palette[4])])
    if scene.kind == "aurora":
        image = glow(image, .55, .25, .42, palette[2])
        overlay = Image.new("RGBA", size)
        draw = ImageDraw.Draw(overlay)
        for i in range(400):
            x = i / 399
            y = .24 + .075 * math.sin(x * 8 - 1) + .035 * math.sin(x * 17)
            top = y - .07 - rng.random() * .13
            draw.line((x * size[0], top * size[1], x * size[0], (y + .025) * size[1]),
                      fill=(*palette[2], rng.randint(75, 145)), width=max(1, size[0] // 300))
        soft = overlay.filter(ImageFilter.GaussianBlur(max(2, size[0] / 220)))
        image = Image.alpha_composite(image.convert("RGBA"), soft).convert("RGB")
    else:
        sun_x, sun_y, sun_size = ((.69, .24, .053), (.78, .18, .07), (.27, .24, .045),
                                 (.67, .22, .04), (.22, .20, .06), (.72, .27, .09),
                                 (.55, .25, .05), (.15, .18, .035), (.35, .23, .06),
                                 (.72, .20, .09))[index]
        image = glow(image, sun_x, sun_y, sun_size * 3, palette[2])
        draw = ImageDraw.Draw(image)
        x, y, r = size[0] * sun_x, size[1] * sun_y, min(size) * sun_size
        draw.ellipse((x - r, y - r, x + r, y + r), fill=palette[2])
    image = sky_details(image, rng, scene.kind == "aurora")
    if scene.kind in ("mountain", "aurora", "mist"):
        mountain_scene(image, palette, rng, scene.kind == "aurora", scene.kind == "mist")
    elif scene.kind == "dunes":
        image = dunes_scene(image, palette, rng)
    elif scene.kind == "islands":
        image = island_scene(image, palette, rng)
    else:
        renderer = {"arcade": arcade_scene, "courtyard": courtyard_scene, "glass": glass_scene,
                    "terraces": terraces_scene, "canyon": canyon_scene}[scene.kind]
        image = renderer(image, palette, rng)
    # 细微颗粒可减少天空渐变的色带。
    tile = Image.frombytes("L", (256, 256), rng.randbytes(256 * 256)).point(lambda n: 124 + n // 32)
    grain = Image.new("L", size)
    for y in range(0, size[1], 256):
        for x in range(0, size[0], 256):
            grain.paste(tile, (x, y))
    return ImageChops.add(image, grain.convert("RGB"), offset=-128)


def clean_env(home):
    # 子进程不继承业务环境变量、代理或凭据。
    return {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", "HOME": str(home),
            "TMPDIR": str(home), "LANG": "en_US.UTF-8"}


def encode_video(source, target, portrait, root, seconds=4):
    width, height = (720, 1280) if portrait else (1280, 720)
    frames = seconds * 24
    zoom = f"1.04+0.045*on/{frames}"
    filters = (f"scale={width * 2}:{height * 2},zoompan=z='{zoom}':"
               f"x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=1:s={width}x{height}:fps=24,format=yuv420p")
    command = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-protocol_whitelist", "file,pipe",
               "-loop", "1", "-framerate", "24", "-i", str(source), "-filter_threads", "1",
               "-vf", filters, "-t", str(seconds), "-an", "-c:v", "libx264", "-threads", "2",
               "-preset", "veryfast", "-crf", "18", "-movflags", "+faststart", str(target)]
    subprocess.run(command, check=True, capture_output=True, env=clean_env(root), cwd=root)


@dataclass(frozen=True)
class Sample:
    info: dict
    path: Path


def generate_samples(root, size=None, seconds=4):
    root = Path(root).resolve()
    source = root / "synthetic_sources"
    media = root / "synthetic_media"
    source.mkdir()
    media.mkdir()
    photos, videos = [], []
    for index, scene in enumerate(SCENES):
        photo = source / f"模拟_{index + 1:02d}_{scene.name}.jpg"
        render_scene(scene, index, size).save(photo, "JPEG", quality=94, subsampling=0)
        photos.append(photo)
    for index in (0, 1, 2, 3, 8, 9):
        video = source / f"模拟_{SCENES[index].name}.mp4"
        encode_video(photos[index], video, SCENES[index].portrait, root, seconds)
        videos.append(video)

    samples = {}
    now = datetime(2026, 1, 20, 12, tzinfo=timezone.utc)
    for kind, paths, indexes, start in (("video", videos, (0, 4, 5), 1001),
                                        ("photo", photos, (0, 8, 9), 1101)):
        for offset, index in enumerate(indexes):
            path = paths[index]
            mid = str(start + offset)
            info = {"id": mid, "media_id": "99" + mid, "grouped_id": None, "kind": kind,
                    "name": path.name, "caption": f"【模拟】{path.stem.removeprefix('模拟_')}",
                    "sent_at": (now + timedelta(days=offset, hours=start - 1000)).isoformat(),
                    "expected_bytes": path.stat().st_size}
            samples[mid] = Sample(info, path)
    # 首条频道记录放在应用识别的模拟下载目录，其余本地素材独立展示。
    for mid in ("1001", "1101"):
        item = samples[mid]
        dest = media / "dashboard_downloads" / mid / ("media" + item.path.suffix)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(item.path, dest)
    for folder, paths in (("模拟视频", videos[1:4]), ("模拟照片", photos[1:8])):
        destination = media / folder
        destination.mkdir()
        for path in paths:
            shutil.copyfile(path, destination / path.name)
    return samples


class SyntheticBridge:
    def __init__(self, settings, store):
        self.owned = True

    def poll(self):
        pass

    def acquire(self):
        self.owned = True

    def release(self):
        self.owned = False

    def state(self):
        return {"owned": self.owned, "running": False, "url": None, "lastSeen": None, "task": None}


class SyntheticTelegram:
    channel_id = "99000001"
    title = "【模拟】隔离验收频道"

    def __init__(self, bridge, samples, root):
        if not bridge.owned:
            raise RuntimeError("模拟桥接未接管")
        self.samples = samples
        self.root = root.resolve()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def messages(self):
        for sample in reversed(tuple(self.samples.values())):
            yield sample.info.copy()

    async def fetch(self, mid):
        sample = self.samples.get(mid)
        return (sample, sample.info.copy()) if sample else (None, None)

    async def transfer(self, sample, handle, progress):
        if not sample or sample.path.parent != self.root or sample.path.name in ("", ".", ".."):
            raise RuntimeError("模拟源无效")
        directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(sample.path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        finally:
            os.close(directory)
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise RuntimeError("模拟源无效")
            received = 0
            total = sample.info["expected_bytes"]
            while chunk := source.read(64 * 1024):
                handle.write(chunk)
                received += len(chunk)
                progress(received, total)
                await asyncio.sleep(.025)


def build_frontend(root):
    """使用原有 Vite 配置构建，输出和环境文件目录均限制在临时目录。"""
    node = shutil.which("node", path=clean_env(root)["PATH"])
    if not node:
        raise RuntimeError("缺少 Node.js，请先安装新站前端所需的 Node.js")
    program = """
import {pathToFileURL} from 'node:url';
const [front, temp] = process.argv.slice(1);
const vite = await import(pathToFileURL(front + '/node_modules/vite/dist/node/index.js'));
const loaded = await vite.loadConfigFromFile({command:'build',mode:'production'},
  front + '/vite.config.ts', front, 'silent', undefined, 'runner');
await vite.build({...loaded.config, configFile:false, root:front, envDir:temp,
  cacheDir:temp + '/vite-cache', build:{outDir:temp + '/frontend',emptyOutDir:true}});
"""
    result = subprocess.run([node, "--input-type=module", "-e", program, str(FRONTEND), str(root)],
                            cwd=FRONTEND, env=clean_env(root), capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError("原站前端构建失败，请检查前端源码及已安装依赖。\n" + result.stderr[-3000:])
    return root / "frontend"


def create_demo_app(root, samples, frontend):
    # 延迟导入，入口进程使用干净环境。生产应用的默认实例不启动生命周期。
    from fastapi.responses import HTMLResponse, JSONResponse
    from fastapi.staticfiles import StaticFiles
    from localmedia.app import create_app
    from localmedia.config import Settings

    root = Path(root).resolve()
    settings = Settings(media_root=root / "synthetic_media", runtime=root / "runtime",
                        legacy_root=root / "unused", legacy_enabled=False, auto_scan=False,
                        cache_limit=256 * 1024 ** 2)
    factory = lambda bridge: SyntheticTelegram(bridge, samples, root / "synthetic_sources")
    app = create_app(settings=settings, bridge_factory=SyntheticBridge, telegram_factory=factory)
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with original_lifespan(application):
            _, _, library, _, jobs, _ = application.state.services
            await asyncio.to_thread(library.scan)
            jobs.submit("isolated-demo-initial-sync", "sync")
            await jobs.task
            latest = jobs.latest()
            if not latest or latest["status"] != "finished":
                raise RuntimeError("模拟频道初始化失败")
            for mid in ("1001", "1101"):
                sample = samples[mid]
                relative = f"dashboard_downloads/{mid}/media{sample.path.suffix}"
                await asyncio.to_thread(library.register, relative, sample.info, SyntheticTelegram.channel_id)
            yield

    app.router.lifespan_context = lifespan
    # 去掉应用工厂对原站静态目录的挂载和缺失构建占位。
    app.router.routes[:] = [route for route in app.router.routes
                            if getattr(route, "name", None) != "frontend"
                            and getattr(route, "path", None) != "/"]

    @app.middleware("http")
    async def prevent_local_actions(request, call_next):
        parts = request.url.path.strip("/").split("/")
        if (request.method == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "media"]
                and parts[4] in ("open", "reveal")):
            return JSONResponse({"code": "isolated", "message": "隔离演示已禁用本机打开与定位"}, status_code=403)
        return await call_next(request)

    frontend = Path(frontend).resolve()
    if not (frontend / "index.html").is_file():
        raise RuntimeError("隔离前端构建不存在")

    @app.get("/", response_class=HTMLResponse)
    @app.get("/index.html", response_class=HTMLResponse)
    def index():
        html = (frontend / "index.html").read_text(encoding="utf-8")
        banner = ('<div role="note" style="position:fixed;bottom:12px;right:14px;z-index:2147483647;'
                  'background:#9b291d;color:white;border:2px solid #fff;border-radius:20px;'
                  'padding:6px 14px;font:600 13px/1.5 sans-serif;box-shadow:0 2px 12px #0006;'
                  'pointer-events:none">隔离演示 · 全部为合成数据</div>')
        return HTMLResponse(html.replace("</body>", banner + "</body>"), headers={"Cache-Control": "no-store"})

    app.mount("/", StaticFiles(directory=frontend, html=True), name="isolated-frontend")
    return app


def main():
    if not sys.flags.isolated:
        os.execve(sys.executable, [sys.executable, "-I", "-B", str(Path(__file__).resolve()), *sys.argv[1:]],
                  clean_env(Path(TEMP_PARENT)))
    parser = argparse.ArgumentParser(description="隔离演示服务，仅监听 127.0.0.1:8765")
    parser.add_argument("--check-build", action="store_true", help="仅检查原站前端能否在临时目录构建")
    args = parser.parse_args()
    if sys.platform != "darwin":
        print("演示入口面向 macOS，测试可直接调用隔离工厂。", file=sys.stderr)
    with tempfile.TemporaryDirectory(prefix="tgvideo-isolated-", dir=TEMP_PARENT) as temporary:
        root = Path(temporary)
        frontend = build_frontend(root)
        if args.check_build:
            print("原站前端隔离构建成功。")
            return
        # 端口占用时直接停止，不探测或连接已有服务。
        try:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", PORT))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                raise RuntimeError("127.0.0.1:8765 已被占用，未连接或接管已有服务") from exc
            if exc.errno in (errno.EPERM, errno.EACCES):
                raise RuntimeError("当前环境不允许监听 127.0.0.1:8765") from exc
            raise
        print("正在生成合成素材，请稍候。", flush=True)
        samples = generate_samples(root)
        app = create_demo_app(root, samples, frontend)
        import uvicorn
        print("隔离演示地址 http://127.0.0.1:8765 ，按 Ctrl+C 停止。", flush=True)
        uvicorn.run(app, host="127.0.0.1", port=PORT, access_log=False, log_config=None)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"隔离演示启动失败：{exc}", file=sys.stderr)
        sys.exit(1)
