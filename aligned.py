#!/usr/bin/env python3
"""Aligned News (alignednews.com) as an index: its free RSS feed lists the AI and tech stories that
Robert Scoble's 63 curated X lists (100,000+ accounts) are posting about, each with a link to the X post.

XRadio uses it two ways (both private-page only, and both free: the feed needs no account):
  - the on-demand topic with "index": "aligned" picks its stories from the feed, then Grok reads the posts;
  - a news segment with "leads": "aligned" (the AI segment) gets the feed's recent headlines as leads.

  python3 aligned.py          print the stories in the feed from the last day
"""
import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET

from common import EPISODES

FEED_URL = "https://alignednews.com/feed.xml"
CACHE = os.path.join(EPISODES, "aligned-feed.xml")
CACHE_SECONDS = 15 * 60
HANDLE_RE = re.compile(r"^https://(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/status/\d+")


def fetch(url=FEED_URL, cache=CACHE):
    """The feed's XML: from a cache under 15 minutes old, otherwise downloaded (the old copy if that fails)."""
    try:
        if time.time() - os.path.getmtime(cache) < CACHE_SECONDS:
            with open(cache, encoding="utf-8") as f:
                return f.read()
    except OSError:
        pass
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "XRadio/1.0 (personal radio show)"})
        with urllib.request.urlopen(req, timeout=20) as r:
            text = r.read(3_000_000).decode("utf-8", "replace")
        if "<rss" not in text[:500]:
            raise ValueError("not an RSS feed")
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        with open(cache + ".tmp", "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(cache + ".tmp", cache)
        return text
    except (OSError, ValueError) as e:
        print("Aligned News feed unavailable (%s)" % e, flush=True)
        try:
            with open(cache, encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""


def parse(text):
    """The feed's stories, newest first: dicts with headline, summary, author, handle, post, category and
    when (seconds since 1970)."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []
    items = []
    for it in root.iter("item"):
        get = lambda tag: html.unescape((it.findtext(tag) or "").strip())
        link = get("link")
        m = HANDLE_RE.match(link)
        # Seconds since 1970 (plain numbers, not datetimes: the tests fake the datetime clock).
        parts = email.utils.parsedate_tz(get("pubDate"))
        when = email.utils.mktime_tz(parts) if parts else None
        if not get("title") or when is None:
            continue
        items.append({"headline": get("title"), "summary": get("description"), "author": get("author"),
                      "handle": m.group(1) if m else "", "post": link if m else "", "category": get("category"),
                      "when": when})
    items.sort(key=lambda i: i["when"], reverse=True)
    return items


def recent(hours=24, now=None, text=None):
    """Stories from the last `hours` hours ([] when the feed can't be had)."""
    since = (now.timestamp() if now else time.time()) - hours * 3600
    return [i for i in parse(fetch() if text is None else text) if i["when"] >= since]


def listing(items):
    """Numbered lines for a prompt."""
    return "\n".join("%d. %s (%s, %s)\n   %s\n   post: %s" % (
        n, i["headline"], i["author"] or "unknown", i["category"] or "news", i["summary"], i["post"] or "none")
        for n, i in enumerate(items, 1))


if __name__ == "__main__":
    hours = int(sys.argv[1]) if len(sys.argv) > 1 else 24
    stories = recent(hours)
    print("%d Aligned News stories in the last %d hours" % (len(stories), hours))
    print(listing(stories))
    if not stories:
        print(json.dumps({"feed": FEED_URL, "cache": CACHE}))
