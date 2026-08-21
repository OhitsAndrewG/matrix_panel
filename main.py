#!/usr/bin/env python3
"""
Spotify now-playing display for a 64x32 RGB LED matrix.

PLAYING                          IDLE
+----------------------+         +----------------------+
| album  | SONG TITLE  |         |     7:42:09 PM       |
| 32x30  |    1:47     |         |     TUE AUG 19       |
|--------+-------------|         |                      |
| blue progress bar    |         |                      |
+----------------------+         +----------------------+

Two threads: the poller talks to Spotify, the main loop draws at 20 fps.
They're separate because an HTTPS call takes 200-800ms on a Zero 2 W, and
doing that inline would visibly freeze the panel on every poll.

Run with:  sudo venv/bin/python main.py
  sudo            -> rgbmatrix drives GPIO through /dev/mem
  venv/bin/python -> sudo resets PATH, so the venv must be named explicitly
"""

import io
import time
import datetime
import threading
from zoneinfo import ZoneInfo

from requests import get
from PIL import Image, ImageEnhance
from rgbmatrix import RGBMatrix, RGBMatrixOptions

from spotify import get_current_track


# ---- Config --------------------------------------------------------------
WIDTH = 64
HEIGHT = 32
FPS = 20

POLL_SECONDS = 5          # while playing  -> 12 calls/min
POLL_IDLE_SECONDS = 30    # while idle     ->  2 calls/min
# Can't be zero: asking is the only way to learn music started again.

TIMEZONE = ZoneInfo("America/Los_Angeles")

# now-playing layout
ART_W, ART_H = 32, 30     # album art fills x 0..31, y 0..29
TEXT_LEFT = 34            # text column (1px gutter after the art)
TEXT_RIGHT = 64
BAR_Y = 31                # progress bar row
TITLE_Y = 8
TIME_Y = 18

ART_BRIGHT = 1.0          # lower if the art is too intense

TITLE_COLOR = (255, 255, 255)
TIME_COLOR = (150, 150, 160)
BAR_ON = (0, 120, 255)
BAR_OFF = (18, 18, 30)

SHOW_REMAINING = False    # False = count up, True = count down

# clock layout
CLOCK_ROWS = (9, 19)      # time line, date line
CLOCK_COLOR = (255, 255, 255)


# ---- Panel ---------------------------------------------------------------
options = RGBMatrixOptions()
options.rows = HEIGHT
options.cols = WIDTH
options.chain_length = 1
options.parallel = 1
options.hardware_mapping = 'regular'
options.gpio_slowdown = 2      # raise if the panel flickers or ghosts
options.brightness = 70

matrix = RGBMatrix(options=options)


# ---- 3x5 pixel font ------------------------------------------------------
# Hand-drawn because real fonts are unreadable this small. Five rows of
# three bits per glyph; "1" lights a pixel. Missing chars are skipped.
FONT = {
    "0": "111 101 101 101 111", "1": "010 110 010 010 111",
    "2": "111 001 111 100 111", "3": "111 001 111 001 111",
    "4": "101 101 111 001 001", "5": "111 100 111 001 111",
    "6": "111 100 111 101 111", "7": "111 001 001 001 001",
    "8": "111 101 111 101 111", "9": "111 101 111 001 111",
    ":": "000 010 000 010 000", " ": "000 000 000 000 000",
    "-": "000 000 111 000 000", ".": "000 000 000 000 010",
    ",": "000 000 000 010 100", "'": "010 010 000 000 000",
    "!": "010 010 010 000 010", "?": "111 001 010 000 010",
    "(": "001 010 010 010 001", ")": "100 010 010 010 100",
    "&": "110 110 111 101 111", "/": "001 001 010 100 100",
    "A": "111 101 111 101 101", "B": "110 101 110 101 110",
    "C": "111 100 100 100 111", "D": "110 101 101 101 110",
    "E": "111 100 111 100 111", "F": "111 100 111 100 100",
    "G": "111 100 101 101 111", "H": "101 101 111 101 101",
    "I": "111 010 010 010 111", "J": "001 001 001 101 111",
    "K": "101 101 110 101 101", "L": "100 100 100 100 111",
    "M": "101 111 111 101 101", "N": "110 101 101 101 101",
    "O": "111 101 101 101 111", "P": "111 101 111 100 100",
    "Q": "111 101 101 111 001", "R": "111 101 111 110 101",
    "S": "111 100 111 001 111", "T": "111 010 010 010 010",
    "U": "101 101 101 101 111", "V": "101 101 101 101 010",
    "W": "101 101 111 111 101", "X": "101 101 010 101 101",
    "Y": "101 101 010 010 010", "Z": "111 001 010 100 111",
}

GAP = 8   # blank pixels between repeats of scrolling text


# ---- Drawing -------------------------------------------------------------
def draw_text(px, text, x0, y0, color, clip_left=0, clip_right=WIDTH):
    """Draw a string. The clip window keeps scrolling text off the album art."""
    cx = x0
    for ch in text.upper():
        if cx >= clip_right:
            break
        if cx + 3 > clip_left:
            glyph = FONT.get(ch)
            if glyph:
                for ry, row in enumerate(glyph.split()):
                    for rx, bit in enumerate(row):
                        if bit == "1":
                            x, y = cx + rx, y0 + ry
                            if clip_left <= x < clip_right and 0 <= y < HEIGHT:
                                px[x, y] = color
        cx += 4          # 3px glyph + 1px gap


def text_width(text):
    return max(0, len(text) * 4 - 1)


def draw_in_region(px, text, y0, color, offset, left, right):
    """
    Center the text in [left, right) if it fits, else scroll it there.

    Scrolling draws the string twice, GAP apart, so the second copy enters
    from the right as the first exits left. That's what makes it seamless.
    `offset` is the frame counter -> 1 pixel per frame.
    """
    w = text_width(text)
    span_w = right - left

    if w <= span_w:
        draw_text(px, text, left + (span_w - w) // 2, y0, color, left, right)
        return

    span = w + GAP
    x = left - (offset % span)
    draw_text(px, text, x, y0, color, left, right)
    draw_text(px, text, x + span, y0, color, left, right)


def draw_progress(px, fraction):
    """Bottom row, lit left-to-right by song position."""
    lit = int(round(fraction * WIDTH))
    for x in range(WIDTH):
        px[x, BAR_Y] = BAR_ON if x < lit else BAR_OFF


def fmt_ms(ms):
    total = max(0, int(ms // 1000))
    return f"{total // 60}:{total % 60:02d}"


def draw_clock(px):
    """Idle screen. Reads the system clock, makes no network calls."""
    now = datetime.datetime.now(TIMEZONE)

    lines = (
        now.strftime("%I:%M:%S %p").lstrip("0"),   # 7:42:09 PM
        now.strftime("%a %b %d"),                  # TUE AUG 19
    )
    for text, y in zip(lines, CLOCK_ROWS):
        draw_in_region(px, text, y, CLOCK_COLOR, 0, 0, WIDTH)


def load_art(url):
    """Fetch the cover and fit it to the art region (scale to cover, then crop)."""
    raw = get(url, timeout=10).content
    img = Image.open(io.BytesIO(raw)).convert("RGB")

    scale = max(ART_W / img.width, ART_H / img.height)
    img = img.resize((max(1, int(img.width * scale)),
                      max(1, int(img.height * scale))), Image.LANCZOS)

    left = (img.width - ART_W) // 2
    top = (img.height - ART_H) // 2
    img = img.crop((left, top, left + ART_W, top + ART_H))

    if ART_BRIGHT != 1.0:
        img = ImageEnhance.Brightness(img).enhance(ART_BRIGHT)
    return img


BLANK_ART = Image.new("RGB", (ART_W, ART_H), (0, 0, 0))


# ---- Shared state --------------------------------------------------------
# Poller writes, render loop reads. The lock stops the loop from drawing a
# half-updated dict (new title against the old duration).
state = {
    "title": None,       # None => show the clock
    "art": BLANK_ART,
    "progress": 0,       # ms, as of the last poll
    "duration": 1,       # 1 not 0, to avoid divide-by-zero
    "playing": False,
    "stamp": 0.0,        # time.time() when progress was read
}
lock = threading.Lock()


def poller():
    """Background thread: ask Spotify, update state, sleep."""
    last_id = None
    art = BLANK_ART

    while True:
        idle = True

        try:
            track = get_current_track()

            # Spotify still returns the track when PAUSED, with is_playing
            # false -- without that check a paused song would freeze on screen.
            if track is None or not track["playing"]:
                with lock:
                    state["title"] = None
                    state["playing"] = False
                    state["art"] = BLANK_ART
                last_id = None
            else:
                idle = False

                # Only re-download the cover when the song actually changes.
                if track["id"] != last_id:
                    try:
                        art = load_art(track["art"])
                    except Exception as e:
                        print("art error:", e)
                        art = BLANK_ART
                    last_id = track["id"]

                with lock:
                    state["title"] = track["title"]
                    state["art"] = art
                    state["progress"] = track["progress"]
                    state["duration"] = max(1, track["duration"])
                    state["playing"] = True
                    state["stamp"] = time.time()

        except Exception as e:
            # A Wi-Fi dropout should fall back to the clock, not crash.
            print("poll error:", e)

        time.sleep(POLL_IDLE_SECONDS if idle else POLL_SECONDS)


threading.Thread(target=poller, daemon=True).start()


# ---- Render loop ---------------------------------------------------------
print("Running. Ctrl-C to stop.")

canvas = matrix.CreateFrameCanvas()
delay = 1.0 / FPS
offset = 0      # frame counter, drives the scroll

try:
    while True:
        # Copy out under the lock, then release before drawing.
        with lock:
            title = state["title"]
            art = state["art"]
            progress = state["progress"]
            duration = state["duration"]
            playing = state["playing"]
            stamp = state["stamp"]

        frame = Image.new("RGB", (WIDTH, HEIGHT), (0, 0, 0))

        if title is None:
            px = frame.load()
            draw_clock(px)
        else:
            frame.paste(art, (0, 0))
            px = frame.load()

            # Interpolate locally so the timer ticks every frame instead of
            # jumping once per poll. Each poll re-syncs it, so it can't drift.
            elapsed = (time.time() - stamp) * 1000 if playing else 0
            pos = min(progress + elapsed, duration)

            clock = ("-" + fmt_ms(duration - pos)) if SHOW_REMAINING \
                    else fmt_ms(pos)

            draw_in_region(px, title, TITLE_Y, TITLE_COLOR,
                           offset, TEXT_LEFT, TEXT_RIGHT)
            draw_in_region(px, clock, TIME_Y, TIME_COLOR,
                           0, TEXT_LEFT, TEXT_RIGHT)
            draw_progress(px, pos / duration)

        # Double buffering: draw off-screen, swap on the panel's vsync.
        canvas.SetImage(frame)
        canvas = matrix.SwapOnVSync(canvas)

        offset += 1
        time.sleep(delay)

except KeyboardInterrupt:
    matrix.Clear()
    print("\nStopped.")