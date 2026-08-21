#!/usr/bin/env python3
"""
Spotify API access. Knows nothing about LED panels.

    from spotify import get_current_track

Two tokens are involved:
  - access token   expires hourly, kept in memory, sent with each request
  - refresh token  never expires, lives in .env, mints new access tokens

The refresh token came from auth_setup.py (a one-time browser login), which
is why the Pi never needs a browser again.

Test it standalone, no sudo and no panel required:
    python spotify.py
"""

import os
import json
import time
import base64

from requests import post, get
from dotenv import load_dotenv

# Reads .env from the CURRENT directory -- that's why matrix.service must
# set WorkingDirectory, or these all come back None.
load_dotenv()

CLIENT_ID = os.getenv("CLIENT_ID")
CLIENT_SECRET = os.getenv("CLIENT_SECRET")
REFRESH_TOKEN = os.getenv("REFRESH_TOKEN")

TOKEN_URL = "https://accounts.spotify.com/api/token"
NOW_PLAYING_URL = "https://api.spotify.com/v1/me/player/currently-playing"

_token = None       # current access token
_expires_at = 0     # unix time when it dies


def get_access_token():
    """Cached access token. Refreshes 60s early so it can't expire mid-call."""
    global _token, _expires_at

    if _token and time.time() < _expires_at - 60:
        return _token

    auth_b64 = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()

    result = post(
        TOKEN_URL,
        headers={"Authorization": "Basic " + auth_b64,
                 "Content-Type": "application/x-www-form-urlencoded"},
        data={"grant_type": "refresh_token", "refresh_token": REFRESH_TOKEN},
        timeout=10,
    )
    data = json.loads(result.content)

    # Surface Spotify's own message. 'invalid_grant' = bad REFRESH_TOKEN.
    if "access_token" not in data:
        raise RuntimeError(f"Spotify auth failed: {data}")

    _token = data["access_token"]
    _expires_at = time.time() + data["expires_in"]
    return _token


def get_current_track():
    """
    What's playing right now, or None.

    None covers: nothing playing, podcast/ad, rate limited, or an error.
    The caller treats None as "show the clock", so failures degrade quietly.
    """
    result = get(
        NOW_PLAYING_URL,
        headers={"Authorization": "Bearer " + get_access_token()},
        timeout=10,
    )

    # Spotify says how long to wait. Obeying it makes the limit
    # self-correcting; ignoring 429s is what gets keys suspended.
    if result.status_code == 429:
        wait = int(result.headers.get("Retry-After", 5))
        print(f"Rate limited - backing off {wait}s")
        time.sleep(wait + 1)
        return None

    # 204 = nothing playing, and the body is empty so json.loads would throw.
    if result.status_code == 204 or not result.content:
        return None

    if result.status_code != 200:
        print(f"Spotify returned {result.status_code}: {result.text[:120]}")
        return None

    data = json.loads(result.content)

    item = data.get("item")
    if item is None:            # podcast episode or ad
        return None

    return {
        "id":       item["id"],          # to detect a track change
        "title":    item["name"],
        "artist":   ", ".join(a["name"] for a in item["artists"]),
        "art":      item["album"]["images"][-1]["url"],   # [-1] = smallest
        "progress": data.get("progress_ms") or 0,
        "duration": item["duration_ms"],
        "playing":  data.get("is_playing", False),
    }


if __name__ == "__main__":
    print("CLIENT_ID     :", len(CLIENT_ID) if CLIENT_ID else "NOT LOADED")
    print("CLIENT_SECRET :", len(CLIENT_SECRET) if CLIENT_SECRET else "NOT LOADED")
    print("REFRESH_TOKEN :", len(REFRESH_TOKEN) if REFRESH_TOKEN else "NOT LOADED")
    print("               (expect 32 / 32 / ~131)\n")

    track = get_current_track()
    print(f"{track['title']} - {track['artist']}" if track else "Nothing playing")