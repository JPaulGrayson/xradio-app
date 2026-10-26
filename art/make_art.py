#!/usr/bin/env python3
"""Cover art for the show: three concepts, drawn as SVG and rendered to 3000x3000 PNG with Chrome.

  python3 art/make_art.py [NAME]           the three concepts (default NAME is SNR)
  python3 art/make_art.py NAME --final     show art plus Part 1 and Part 2 episode art

Output goes to art/out/: cover-<concept>.png plus preview.png (all three, full size and thumbnail).
"""
import math
import os
import random
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

NAVY, INK = "#0b1220", "#05080f"
CYAN, ORANGE, WHITE, MUTED = "#4fd1ff", "#ff8a3d", "#f4f6fb", "#8a94a8"
FONT = "'DIN Alternate', 'Futura', 'Helvetica Neue', sans-serif"


def trace(x0, x1, y, amp, noisy_until, seed=7, steps=240):
    """A line that is static on the left and settles into a clean sine wave on the right."""
    rnd = random.Random(seed)
    pts = []
    for i in range(steps + 1):
        t = i / steps
        x = x0 + (x1 - x0) * t
        clean = math.sin(t * math.pi * 7) * amp
        noise = rnd.uniform(-1, 1) * amp * 1.6
        # Blend smoothly from noise to signal around noisy_until.
        k = 1 / (1 + math.exp(-(t - noisy_until) * 18))
        pts.append("%.1f,%.1f" % (x, y + noise * (1 - k) + clean * k))
    return " ".join(pts)


def gradient(id_, a, b):
    return ('<linearGradient id="%s" x1="0" x2="1" y1="0" y2="0">'
            '<stop offset="0" stop-color="%s"/><stop offset="0.45" stop-color="%s"/>'
            '<stop offset="0.6" stop-color="%s"/><stop offset="1" stop-color="%s"/></linearGradient>') % (id_, a, a, b, b)


def concept_trace(name):
    return """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000">
  <defs>%s<filter id="glow"><feGaussianBlur stdDeviation="6" result="b"/>
    <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>
  <rect width="1000" height="1000" fill="%s"/>
  <polyline points="%s" fill="none" stroke="url(#g)" stroke-width="14" stroke-linejoin="round" filter="url(#glow)"/>
  <text x="500" y="800" text-anchor="middle" font-family="%s" font-weight="700" font-size="250"
        letter-spacing="18" fill="%s">%s</text>
</svg>""" % (gradient("g", ORANGE, CYAN), NAVY, trace(80, 920, 380, 95, 0.45), FONT, WHITE, name)


def concept_scope(name):
    grid = "".join('<line x1="%d" y1="190" x2="%d" y2="690" stroke="#1d3b2a" stroke-width="3"/>' % (x, x)
                   for x in range(160, 900, 85))
    grid += "".join('<line x1="120" y1="%d" x2="880" y2="%d" stroke="#1d3b2a" stroke-width="3"/>' % (y, y)
                    for y in range(230, 690, 85))
    return """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000">
  <defs><filter id="glow"><feGaussianBlur stdDeviation="7" result="b"/>
    <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>
  <rect width="1000" height="1000" fill="%s"/>
  <rect x="120" y="190" width="760" height="500" rx="40" fill="#07140d" stroke="#2c5a40" stroke-width="10"/>
  %s
  <polyline points="%s" fill="none" stroke="#6dff9e" stroke-width="12" stroke-linejoin="round" filter="url(#glow)"/>
  <text x="500" y="890" text-anchor="middle" font-family="%s" font-weight="700" font-size="200"
        letter-spacing="16" fill="%s">%s</text>
</svg>""" % (INK, grid, trace(150, 850, 440, 80, 0.4, seed=11), FONT, WHITE, name)


def concept_split(name):
    rnd = random.Random(3)
    static = "".join('<rect x="%d" y="%d" width="%d" height="%d" fill="%s" opacity="%.2f"/>' % (
        rnd.randint(0, 980), rnd.randint(0, 980), rnd.randint(6, 40), rnd.randint(3, 10),
        ORANGE, rnd.uniform(0.25, 0.9)) for _ in range(900))
    wave = " ".join("%.1f,%.1f" % (x, 640 + math.sin(x / 1000 * math.pi * 6) * 70) for x in range(0, 1001, 4))
    return """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000">
  <defs><clipPath id="top"><polygon points="0,0 1000,0 0,1000"/></clipPath>
    <clipPath id="bottom"><polygon points="1000,0 1000,1000 0,1000"/></clipPath></defs>
  <rect width="1000" height="1000" fill="%s"/>
  <g clip-path="url(#top)">%s</g>
  <g clip-path="url(#bottom)"><rect width="1000" height="1000" fill="#0d2233"/>
    <polyline points="%s" fill="none" stroke="%s" stroke-width="16"/></g>
  <rect x="210" y="360" width="580" height="250" rx="30" fill="%s" opacity="0.92"/>
  <text x="500" y="560" text-anchor="middle" font-family="%s" font-weight="700" font-size="210"
        letter-spacing="16" fill="%s">%s</text>
</svg>""" % (NAVY, static, wave, CYAN, INK, FONT, WHITE, name)


def cover_a(name, noisy_until=0.45, caption="", accent=WHITE, seed=7):
    size = 250 if len(name) <= 4 else 190
    text_y = 790 if caption else 800
    cap = ('<text x="500" y="905" text-anchor="middle" font-family="%s" font-weight="700" font-size="64" '
           'letter-spacing="10" fill="%s">%s</text>' % (FONT, accent, caption)) if caption else ""
    return """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000">
  <defs>%s<filter id="glow"><feGaussianBlur stdDeviation="6" result="b"/>
    <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>
  <rect width="1000" height="1000" fill="%s"/>
  <polyline points="%s" fill="none" stroke="url(#g)" stroke-width="12" stroke-linejoin="round" filter="url(#glow)"/>
  <text x="500" y="%d" text-anchor="middle" font-family="%s" font-weight="700" font-size="%d"
        letter-spacing="16" fill="%s">%s</text>
  %s
</svg>""" % (gradient("g", ORANGE, CYAN).replace('offset="0.45"', 'offset="%.2f"' % max(0.0, noisy_until - 0.05))
                 .replace('offset="0.6"', 'offset="%.2f"' % min(1.0, noisy_until + 0.1)),
                 NAVY, trace(80, 920, 370, 95, noisy_until, seed=seed), text_y, FONT, size, WHITE, name, cap)


FINALS = [("show", lambda n: cover_a(n)),
          ("part1", lambda n: cover_a(n, 0.12, "PART 1 · THE SIGNAL", CYAN)),
          ("part2", lambda n: cover_a(n, 0.88, "PART 2 · THE NOISE", ORANGE))]

CONCEPTS = [("trace", concept_trace), ("scope", concept_scope), ("split", concept_split)]


def render(html_path, png_path, width, height, scale):
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    "--force-device-scale-factor=%d" % scale,
                    "--window-size=%d,%d" % (width, height), "--screenshot=" + png_path,
                    "file://" + html_path], check=True, capture_output=True)


def page(body, w, h):
    return ('<!doctype html><html><head><style>html,body{margin:0;width:%dpx;height:%dpx;'
            'background:#d9dde5;overflow:hidden}svg{display:block}</style></head><body>%s</body></html>'
            % (w, h, body))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    name = args[0] if args else "SNR"
    if "--final" in sys.argv:
        os.makedirs(OUT, exist_ok=True)
        for key, fn in FINALS:
            html = os.path.join(OUT, "%s.html" % key)
            with open(html, "w") as f:
                f.write(page(fn(name).replace("<svg ", '<svg width="1000" height="1000" ', 1), 1000, 1000))
            render(html, os.path.join(OUT, "%s.png" % key), 1000, 1000, 3)
            print("%s.png" % key)
        return
    os.makedirs(OUT, exist_ok=True)
    svgs = []
    for key, fn in CONCEPTS:
        svg = fn(name)
        svgs.append((key, svg))
        with open(os.path.join(OUT, "cover-%s.svg" % key), "w") as f:
            f.write(svg)
        html = os.path.join(OUT, "cover-%s.html" % key)
        with open(html, "w") as f:
            f.write(page(svg.replace("<svg ", '<svg width="1000" height="1000" ', 1), 1000, 1000))
        render(html, os.path.join(OUT, "cover-%s.png" % key), 1000, 1000, 3)
        print("cover-%s.png" % key)

    # Preview: each concept large, with the sizes it will really be seen at beside it.
    rows = ""
    for i, (key, svg) in enumerate(svgs):
        big = svg.replace("<svg ", '<svg width="300" height="300" ', 1)
        small = svg.replace("<svg ", '<svg width="64" height="64" ', 1)
        tiny = svg.replace("<svg ", '<svg width="40" height="40" ', 1)
        rows += ('<div style="display:flex;align-items:center;gap:28px;margin:20px">'
                 '<div style="font:700 34px Helvetica;width:40px">%s</div>%s'
                 '<div style="border-radius:8px;overflow:hidden">%s</div>'
                 '<div style="border-radius:6px;overflow:hidden">%s</div></div>') % ("ABC"[i], big, small, tiny)
    html = os.path.join(OUT, "preview.html")
    with open(html, "w") as f:
        f.write(page(rows, 560, 1040))
    render(html, os.path.join(OUT, "preview.png"), 560, 1040, 2)
    print("preview.png")


if __name__ == "__main__":
    main()
