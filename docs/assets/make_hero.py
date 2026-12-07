#!/usr/bin/env python3
"""Build the picture at the top of the README and the GitHub social preview.

    python3 docs/assets/make_hero.py

It writes docs/assets/daily-status-example.png (the README picture) and
docs/assets/social-preview.png (1280x640; GitHub cannot read it from the repository: the
owner uploads it under Settings, General, Social preview).

Sample data only, never a real account: the numbers are the synthetic Garmin payloads in
ext/tests/fixtures/daily_status/ (the daily status tests' made-up day, Wednesday 18 March
2026), run through daily_status_from in ext/daily_status.py. So the level, the flags and the
recommendation in the picture are the rules' own (docs/daily-status.md), not typed by hand.
The script makes no Garmin call and reads no setting.

Needs Python 3.10 or newer and Pillow. Fonts: Helvetica Neue and Menlo on macOS, DejaVu
elsewhere, so a render on another system differs slightly.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
FIXTURES = REPO / "ext" / "tests" / "fixtures" / "daily_status"
HERO = HERE / "daily-status-example.png"
SOCIAL = HERE / "social-preview.png"

# The tests' fake day (ext/tests/test_daily_status.py: DAY, NOW, TZ_NAME).
DAY = dt.date(2026, 3, 18)
NOW = dt.datetime(2026, 3, 18, 6, 30, tzinfo=ZoneInfo("Europe/Athens"))
# Source name in daily_status_from -> fixture file, as the tests' fake Garmin client serves them.
SOURCES = {
    "stats": "stats",
    "sleep": "sleep_night",
    "sleep_prev": "sleep_prev_night",
    "readiness": "readiness",
    "hrv": "hrv_d0",
    "hrv_d1": "hrv_d1",
    "hrv_d2": "hrv_d2",
    "training_status": "training_status",
    "activities_prev": "activities_prev",
}
# Today's workout of the fixture calendar (schedule.json, workout_easy_run.json) as classify_workout
# classes it in the tests' full status. Written out here because reading its steps needs upstream garmin_mcp.
TODAY = [
    {
        "name": "Easy aerobic run",
        "sport": "run",
        "km": 6.8,
        "minutes": 48,
        "class": "easy",
        "hard": False,
        "long": False,
        "structured": True,
        "reason": "no step at zone 4+ or at threshold intensity; below 75 min and 15 km",
        "completed": False,
    }
]

# Colours: one opaque dark card, readable on GitHub's light and dark pages alike.
CARD_BG = "#151a23"
CARD_EDGE = "#2b3444"
TILE_BG = "#1c2330"
TEXT = "#e8ecf2"
DIM = "#9aa5b4"
USER_BG = "#2d4166"
SOCIAL_BG = "#0e1218"
LEVEL_COLOURS = {"green": "#3fb950", "yellow": "#e3b341", "red": "#f0605a", "incomplete": "#9aa5b4"}
LEVEL_TINTS = {"green": "#18291f", "yellow": "#2c2716", "red": "#2e1b1b", "incomplete": "#1f242d"}
SS = 2  # draw at twice the size, then scale down: smooth edges

FONT_FILES = {
    "regular": [("/System/Library/Fonts/HelveticaNeue.ttc", 0), ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 0)],
    "medium": [("/System/Library/Fonts/HelveticaNeue.ttc", 10), ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 0)],
    "bold": [
        ("/System/Library/Fonts/HelveticaNeue.ttc", 1),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
    ],
    "mono": [("/System/Library/Fonts/Menlo.ttc", 0), ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 0)],
}
_fonts: dict[tuple[str, int], Any] = {}


def font(kind: str, px: float) -> Any:
    size = max(1, round(px))
    if (kind, size) not in _fonts:
        for path, index in FONT_FILES[kind]:
            if Path(path).exists():
                _fonts[kind, size] = ImageFont.truetype(path, size, index=index)
                break
        else:
            raise SystemExit(f"no {kind} font found (looked for {[p for p, _ in FONT_FILES[kind]]})")
    return _fonts[kind, size]


def sample_status() -> dict[str, Any]:
    """The daily status of the fixture day, from the server's own rules."""
    sys.path.insert(0, str(REPO / "ext"))
    import daily_status as ds

    payloads = {
        src: json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8")) for src, name in SOURCES.items()
    }
    payloads["activities_today"] = []
    return ds.daily_status_from(payloads, day=DAY, zone=NOW.tzinfo, now=NOW, today=TODAY, tomorrow=[])


def card_content(status: dict[str, Any]) -> dict[str, Any]:
    """What the card shows, every value as the status gives it (units added)."""
    rec, load = status["recovery"], status["load"]
    checks = len(status["in_range"])
    flags = status["flags"]
    if flags:
        summary = "Flags: " + ", ".join(f["label_en"] for f in flags)
    else:
        summary = f"No flags: {checks} checks in range"
    today = status["today"][0]
    return {
        "level": status["level"],
        "level_en": status["level_en"],
        "summary": f"{DAY:%a %-d %b}  ·  {summary}",
        "tiles": [
            ("Sleep", rec["sleep_hhmm"], "", f"score {rec['sleep_score']}"),
            ("HRV", str(rec["hrv"]), "ms", f"7-day avg {rec['hrv_7d']}"),
            ("Resting HR", str(rec["rhr"]), "bpm", f"7-day avg {rec['rhr_7d']}"),
            ("Body Battery", str(rec["body_battery"]), "", f"{rec['body_battery_wake']} at wake-up"),
            ("Load (ACWR)", f"{load['acwr']:g}", "", str(load["acwr_status"]).lower()),
        ],
        "today": f"{today['name']}  ·  {today['minutes']} min  ·  {today['km']:g} km  ·  {today['class']}",
        "recommendation": status["recommendation_en"],
    }


def draw_card(content: dict[str, Any], scale: float) -> Image.Image:
    """The chat-style card, 1400 px wide at scale 1, on a transparent background."""
    s = scale * SS

    def px(v: float) -> int:
        return round(v * s)

    width, pad, indent = 1400, 56, 60
    img = Image.new("RGBA", (px(width), px(900)), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    colour, tint = LEVEL_COLOURS[content["level"]], LEVEL_TINTS[content["level"]]

    # The question, right-aligned.
    y = pad
    q, qf = "How am I today?", font("regular", 30 * s)
    qw = d.textlength(q, font=qf)
    bx1 = px(width - pad)
    bx0 = bx1 - qw - px(56)
    d.rounded_rectangle((bx0, px(y), bx1, px(y + 66)), radius=px(33), fill=USER_BG)
    d.text(((bx0 + bx1) / 2, px(y + 33)), q, font=qf, fill=TEXT, anchor="mm")
    y += 66 + 26

    # The answer's header: a plain pulse mark, "Assistant" and the tool it called.
    cx, cy, r = px(pad + 20), px(y + 20), px(20)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=TILE_BG, outline=CARD_EDGE, width=px(2))
    pulse = [(-12, 0), (-6, 0), (-2, -9), (3, 9), (7, 0), (12, 0)]
    d.line([(cx + px(a), cy + px(b)) for a, b in pulse], fill=colour, width=px(3), joint="curve")
    x0 = pad + indent
    d.text((px(x0), cy), "Assistant", font=font("bold", 25 * s), fill=TEXT, anchor="lm")
    aw = d.textlength("Assistant", font=font("bold", 25 * s))
    d.text((px(x0) + aw + px(16), cy), "called get_daily_status", font=font("mono", 20 * s), fill=DIM, anchor="lm")
    y += 40 + 24

    # The level badge and the one-line summary.
    label = content["level_en"].upper()
    lf = font("bold", 24 * s)
    lw = d.textlength(label, font=lf)
    d.rounded_rectangle((px(x0), px(y), px(x0) + lw + px(66), px(y + 50)), radius=px(25), fill=colour)
    dot = px(x0 + 26), px(y + 25)
    d.ellipse((dot[0] - px(7), dot[1] - px(7), dot[0] + px(7), dot[1] + px(7)), fill=CARD_BG)
    d.text((px(x0 + 44), px(y + 26)), label, font=lf, fill=CARD_BG, anchor="lm")
    d.text((px(x0) + lw + px(88), px(y + 26)), content["summary"], font=font("regular", 26 * s), fill=DIM, anchor="lm")
    y += 50 + 26

    # The numbers.
    tiles = content["tiles"]
    gap, tile_h = 16, 148
    tile_w = (width - pad - x0 - gap * (len(tiles) - 1)) / len(tiles)
    for i, (name, value, unit, sub) in enumerate(tiles):
        tx = x0 + i * (tile_w + gap)
        d.rounded_rectangle((px(tx), px(y), px(tx + tile_w), px(y + tile_h)), radius=px(16), fill=TILE_BG)
        d.text((px(tx + 22), px(y + 22)), name, font=font("medium", 21 * s), fill=DIM)
        vf = font("bold", 44 * s)
        d.text((px(tx + 22), px(y + 92)), value, font=vf, fill=TEXT, anchor="ls")
        if unit:
            vw = d.textlength(value, font=vf)
            d.text((px(tx + 22) + vw + px(7), px(y + 92)), unit, font=font("medium", 22 * s), fill=DIM, anchor="ls")
        d.text((px(tx + 22), px(y + 122)), sub, font=font("regular", 20 * s), fill=DIM, anchor="lm")
    y += tile_h + 24

    # Today's planned workout.
    tf = font("bold", 25 * s)
    d.text((px(x0), px(y + 14)), "Today", font=tf, fill=TEXT, anchor="lm")
    tw = d.textlength("Today", font=tf)
    d.text((px(x0) + tw + px(16), px(y + 14)), content["today"], font=font("regular", 25 * s), fill=DIM, anchor="lm")
    y += 28 + 22

    # The recommendation.
    box_h = 112
    d.rounded_rectangle((px(x0), px(y), px(width - pad), px(y + box_h)), radius=px(16), fill=tint)
    d.rounded_rectangle((px(x0), px(y), px(x0 + 8), px(y + box_h)), radius=px(4), fill=colour)
    d.text((px(x0 + 32), px(y + 22)), "Recommendation for today", font=font("medium", 21 * s), fill=DIM)
    d.text((px(x0 + 32), px(y + 90)), content["recommendation"], font=font("bold", 36 * s), fill=TEXT, anchor="ls")
    y += box_h + 26

    d.text(
        (px(x0), px(y + 12)),
        "Illustration with sample data: your numbers will differ",
        font=font("regular", 20 * s),
        fill=DIM,
        anchor="lm",
    )
    height = y + 24 + pad - 18

    # The card itself, under everything drawn so far.
    out = Image.new("RGBA", (px(width), px(height)), (0, 0, 0, 0))
    ImageDraw.Draw(out).rounded_rectangle(
        (0, 0, px(width) - 1, px(height) - 1), radius=px(28), fill=CARD_BG, outline=CARD_EDGE, width=px(2)
    )
    out.alpha_composite(img.crop((0, 0, px(width), px(height))))
    return out.resize((round(width * scale), round(height * scale)), Image.Resampling.LANCZOS)


def wrap(d: ImageDraw.ImageDraw, text: str, f: Any, max_w: float) -> list[str]:
    lines: list[str] = []
    for word in text.split():
        if lines and d.textlength(lines[-1] + " " + word, font=f) <= max_w:
            lines[-1] += " " + word
        else:
            lines.append(word)
    return lines


def draw_social(content: dict[str, Any]) -> Image.Image:
    """GitHub's social preview: 1280x640, the name and pitch beside a small card."""
    w, h, margin = 1280, 640, 64
    img = Image.new("RGBA", (w, h), SOCIAL_BG)
    card = draw_card(content, 0.52)
    cx = w - margin + 8 - card.width
    img.alpha_composite(card, (cx, (h - card.height) // 2))
    d = ImageDraw.Draw(img)
    col = cx - margin - 44
    tf, pf, nf = font("bold", 64), font("medium", 34), font("regular", 24)
    pitch = wrap(d, "Your Garmin data and a training coach in Claude", pf, col)
    note = ["A self-hosted MCP server.", "Open source (MIT)."]
    # Baseline steps: title lines, the rule, the pitch lines, the note lines; the block is centred.
    block = 2 * 74 + 36 + len(pitch) * 46 + 30 + len(note) * 34 - 34 + 52
    y = (h - block) // 2 + 52
    for line in ("Coach MCP", "for Garmin"):
        d.text((margin, y), line, font=tf, fill=TEXT, anchor="ls")
        y += 74
    d.rectangle((margin, y - 30, margin + 72, y - 24), fill=LEVEL_COLOURS["green"])
    y += 36
    for line in pitch:
        d.text((margin, y), line, font=pf, fill=TEXT, anchor="ls")
        y += 46
    y += 30
    for line in note:
        d.text((margin, y), line, font=nf, fill=DIM, anchor="ls")
        y += 34
    return img.convert("RGB")


def main() -> None:
    status = sample_status()
    content = card_content(status)
    draw_card(content, 1.0).save(HERO, optimize=True)
    draw_social(content).save(SOCIAL, optimize=True)
    for path in (HERO, SOCIAL):
        with Image.open(path) as im:
            print(f"wrote {path.relative_to(REPO)}: {im.width}x{im.height}, {path.stat().st_size // 1024} KB")
    print(f"sample day {status['date']}: level {status['level']}, {status['recommendation']}, flags {status['flags']}")


if __name__ == "__main__":
    main()
