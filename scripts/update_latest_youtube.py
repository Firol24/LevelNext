#!/usr/bin/env python3
"""Publish the newest verified non-Short YouTube upload from the channel's Atom feed."""
import json
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
# Stable channel ID for @tufirol9695, already verified in latest_video.json.
CHANNEL_ID = "UCorPvJ0BykyQIkTG0qocaYQ"
FEED_URL = f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}"
OUTPUT = ROOT / "data" / "latest_video.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; LEVEL-NEXT/1.0)"}
RETRYABLE_HTTP = {408, 429, 500, 502, 503, 504}
RETRY_DELAYS = (2, 5)
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


class TemporaryYouTubeError(RuntimeError):
    """YouTube did not provide enough reliable information to update."""


def request(url, read_body=True):
    req = urllib.request.Request(url, headers=HEADERS)
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            with urllib.request.urlopen(req, timeout=15) as response:
                return response.read(5_000_000) if read_body else response.geturl()
        except urllib.error.HTTPError as error:
            if error.code not in RETRYABLE_HTTP:
                raise
            reason = f"HTTP {error.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            reason = str(error)
        if attempt == len(RETRY_DELAYS):
            raise TemporaryYouTubeError(f"{url}: {reason}")
        delay = RETRY_DELAYS[attempt]
        print(f"YouTube request failed ({reason}); retrying in {delay}s.", file=sys.stderr)
        time.sleep(delay)


def local(tag):
    return tag.rsplit("}", 1)[-1]


def is_short(video_id):
    final_url = request(f"https://www.youtube.com/shorts/{video_id}", read_body=False)
    parsed = urlparse(final_url)
    # A consent page or other unexpected redirect does not establish video format.
    if parsed.scheme != "https" or parsed.hostname not in {
        "youtube.com", "www.youtube.com", "m.youtube.com"
    }:
        raise TemporaryYouTubeError(f"Unexpected redirect while checking {video_id}.")
    if parsed.path.rstrip("/") == f"/shorts/{video_id}":
        return True
    if parsed.path == "/watch" and parse_qs(parsed.query).get("v") == [video_id]:
        return False
    raise TemporaryYouTubeError(f"Could not verify video format for {video_id}.")


def cached_video():
    try:
        data = json.loads(OUTPUT.read_text(encoding="utf-8"))
        video_id = data["videoId"]
        if (
            data["channelId"] == CHANNEL_ID
            and isinstance(video_id, str)
            and VIDEO_ID.fullmatch(video_id)
            and data["url"] == f"https://www.youtube.com/watch?v={video_id}"
            and isinstance(data["title"], str) and data["title"]
        ):
            datetime.fromisoformat(data["publishedAt"].replace("Z", "+00:00"))
            return data
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def keep_previous(previous, reason):
    if previous is None:
        raise RuntimeError(f"{reason} No verified previous video is available.")
    print(f"::warning::YouTube update deferred: {reason} Keeping last verified video.")
    return


def main():
    previous = cached_video()
    try:
        root = ET.fromstring(request(FEED_URL))
    except (TemporaryYouTubeError, ET.ParseError) as error:
        return keep_previous(previous, str(error))
    if local(root.tag) != "feed":
        return keep_previous(previous, "Unexpected YouTube feed response.")
    feed_channel = next((node.text for node in root if local(node.tag) == "channelId"), None)
    if feed_channel and feed_channel.strip() not in {CHANNEL_ID, CHANNEL_ID[2:]}:
        raise RuntimeError("YouTube feed belongs to a different channel.")

    for candidate in root:
        if local(candidate.tag) != "entry":
            continue
        fields = {local(node.tag): (node.text or "").strip() for node in candidate}
        video_id = fields.get("videoId", "")
        if not VIDEO_ID.fullmatch(video_id):
            continue
        try:
            if is_short(video_id):
                print("Skipping YouTube Short: " + video_id)
                continue
        except TemporaryYouTubeError as error:
            # Do not publish an older candidate when a newer one could not be verified.
            return keep_previous(previous, str(error))

        title = fields.get("title", "")
        published = fields.get("published", "")
        try:
            date = datetime.fromisoformat(published.replace("Z", "+00:00"))
            if not title or date.tzinfo is None:
                raise ValueError("Missing or incomplete video metadata.")
        except ValueError:
            return keep_previous(previous, "Incomplete video metadata.")

        if previous is not None:
            old_date = datetime.fromisoformat(previous["publishedAt"].replace("Z", "+00:00"))
            if old_date.tzinfo is not None and date < old_date:
                return keep_previous(previous, "Feed only returned an older video.")

        result = {
            "channelId": CHANNEL_ID,
            "videoId": video_id,
            "title": title,
            "publishedAt": published,
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        OUTPUT.parent.mkdir(exist_ok=True)
        OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Latest video: {title} ({video_id})")
        return

    return keep_previous(previous, "No regular videos in the latest feed entries (Shorts are skipped).")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"YouTube update failed: {error}", file=sys.stderr)
        raise
