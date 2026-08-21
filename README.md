# matrix_panel

A Spotify now-playing display for a 64x32 RGB LED matrix, driven by a Raspberry Pi Zero 2 W.

When music is playing, the panel shows the album art, a scrolling track title, an elapsed timer, and a progress bar. When nothing is playing, it falls back to a clock.

```
PLAYING                          IDLE
+----------------------+         +----------------------+
| album  | SONG TITLE  |         |     7:42:09 PM       |
| 32x30  |    1:47     |         |     TUE AUG 19       |
|--------+-------------|         |                      |
| blue progress bar    |         |                      |
+----------------------+         +----------------------+
```

## Characteristics

- **Two threads.** A background poller calls the Spotify API; the main loop renders at 20 fps. An HTTPS call takes 200-800ms on a Zero 2 W, so polling inline would visibly freeze the panel. Shared state is guarded by a lock.
- **Adaptive polling.** Every 5s while playing, every 30s while idle, to stay well under Spotify's rate limits. 429 responses honor `Retry-After`.
- **Local interpolation.** The elapsed timer advances every frame from the last known position, and re-syncs on each poll, so it ticks smoothly without extra API calls.
- **Hand-drawn 3x5 font.** Real fonts are unreadable at this size. Text that doesn't fit its region scrolls seamlessly (drawn twice, one gap apart).
- **Fails quietly.** Wi-Fi dropouts, paused playback, podcasts, ads, and API errors all fall back to the clock rather than crashing.
- **Cached art.** The cover is re-downloaded only when the track ID changes, then scaled to cover and center-cropped to 32x30.
- **Token handling.** A long-lived refresh token in `.env` mints hourly access tokens, refreshed 60s early. No browser needed on the Pi after first-time setup.

## Files

| File | Purpose |
| --- | --- |
| `main.py` | Panel setup, font, drawing, poller thread, render loop |
| `spotify.py` | Spotify auth and now-playing lookup. Knows nothing about LED panels. |

## Setup

Create a `.env` in the project directory:

```
CLIENT_ID=...
CLIENT_SECRET=...
REFRESH_TOKEN=...
```

`CLIENT_ID` and `CLIENT_SECRET` come from the Spotify developer dashboard. The refresh token comes from a one-time browser authorization flow (not included in this repo).

Test the API layer standalone, no sudo and no panel required:

```
python spotify.py
```

## Running

```
sudo venv/bin/python main.py
```

`sudo` is required because `rgbmatrix` drives GPIO through `/dev/mem`. The venv Python must be named explicitly because `sudo` resets `PATH`.

If run as a systemd service, set `WorkingDirectory` to the project directory or `.env` will not be found.

## Tuning

Most knobs live in the config block at the top of `main.py`: panel brightness, `gpio_slowdown` (raise it if the panel flickers or ghosts), poll intervals, timezone, layout coordinates, colors, and `SHOW_REMAINING` to count down instead of up.
