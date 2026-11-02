"""Photo slideshows for the web page (web.py): pictures from each story's posts, and when each story
plays. Uses X's public embed service and, for stills from video posts, ffmpeg (skipped without it)."""
import concurrent.futures
import http.client
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request

from common import QUICK_WAITS, fetch, try_get, write_json

try:
    from PIL import Image, ImageDraw, ImageFont, ImageStat
except ImportError:  # without Pillow: no quote cards and no duplicate check, pictures still work
    Image = None

# X's embedded-post service (what embedded posts on web pages use): public posts only, no key needed.
EMBED_URL = "https://cdn.syndication.twimg.com/tweet-result?id=%s&token=a"
POST_ID_RE = re.compile(r"(?:x|twitter)\.com/[^/\s]+/status/(\d+)")
BROWSER = {"User-Agent": "Mozilla/5.0 (XRadio slideshow)"}
SLIDES_PER_STORY = 6
POSTS_PER_STORY = 4
# Long stories (a Culture Wars segment runs 3 to 4 minutes) get more: about one picture per
# SECONDS_PER_SLIDE, up to MAX_SLIDES, from up to that many posts.
SECONDS_PER_SLIDE = 20
MAX_SLIDES = 12
VIDEO_FRAMES = (0.2, 0.5, 0.8)  # where in a video to take stills, as fractions of its length
MAX_PICTURE = 8 * 1024 * 1024
WORKERS = 4  # stories fetched at once
# Link-card picture names, largest useful first (news posts usually carry a card instead of a photo).
CARD_IMAGES = ("photo_image_full_size_original", "summary_photo_image_original", "thumbnail_image_original",
               "photo_image_full_size_large", "summary_photo_image_large", "thumbnail_image_large")
# Pictures closer than this (bits out of 64 in a difference hash) count as the same picture: a video's
# thumbnail and its stills of one talking head, or the same photo quoted by several posts.
SAME_PICTURE = 10
# Text posts become quote cards when a story is short of pictures (a fight in replies is mostly text).
QUOTE_FONTS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf")
QUOTE_BOLD = ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/System/Library/Fonts/Supplemental/Arial Bold.ttf")
QUOTE_MIN, QUOTE_MAX = 25, 280  # characters of post text worth a card, and how much of it fits

_posts, _lock = {}, threading.Lock()


def post_data(post_id):
    """A public post as X's embed service describes it, or None if it's gone, private or unreachable.
    Each post is looked up once per run."""
    with _lock:
        if post_id in _posts:
            return _posts[post_id]
    code, d = try_get(EMBED_URL % post_id, BROWSER, QUICK_WAITS)
    d = d if code == 200 and d.get("__typename") == "Tweet" else None
    with _lock:
        _posts[post_id] = d
    return d


def post_ids(links, limit=None):
    """The post numbers in a list of links, in order, without repeats."""
    ids = []
    for link in links:
        m = POST_ID_RE.search(str(link))
        if m and m.group(1) not in ids:
            ids.append(m.group(1))
    return ids[:limit]


def post_pictures(post_id):
    """Pictures from one post: its photos, video thumbnails (with the video, for stills), link-card image.
    Returns [{"url", "video", "seconds", "credit", "post"}]; posts X marks as sensitive give none."""
    d = post_data(post_id)
    if not d:
        return []
    found = []
    for t in (d, d.get("quoted_tweet") or {}):
        if not t or t.get("possibly_sensitive"):
            continue
        credit = (t.get("user") or {}).get("name", "")
        post = "https://x.com/i/status/%s" % t.get("id_str", post_id)
        for m in t.get("mediaDetails") or []:
            url = m.get("media_url_https")
            if not url:
                continue
            video, secs = None, 0
            if m.get("type") in ("video", "animated_gif"):
                info = m.get("video_info") or {}
                mp4s = [v for v in info.get("variants", []) if v.get("content_type") == "video/mp4"]
                # The sharpest variant up to about 720p; ffmpeg reads only the parts it needs.
                good = [v for v in mp4s if v.get("bitrate", 0) <= 2500000] or mp4s
                if good:
                    video = max(good, key=lambda v: v.get("bitrate", 0))["url"]
                secs = info.get("duration_millis", 0) / 1000.0
            elif "/media/" in url:
                url += "?name=medium"
            found.append({"url": url, "video": video, "seconds": secs, "credit": credit, "post": post})
        values = (t.get("card") or {}).get("binding_values") or {}
        for name in CARD_IMAGES:
            img = (values.get(name) or {}).get("image_value") or {}
            if img.get("url"):
                # "medium" is about 1200 pixels wide: sharp on the car screen, light over cellular.
                url = re.sub(r"format=\w+&name=[^&]+", "format=jpg&name=medium", img["url"])
                found.append({"url": url, "video": None, "seconds": 0, "credit": credit, "post": post})
                break
    return found


def save_picture(url, path):
    """Download one picture; False if it isn't an image, is unreasonably large, or can't be had."""
    try:
        _, headers, data = fetch(urllib.request.Request(url, headers=BROWSER), 60, QUICK_WAITS, MAX_PICTURE + 1)
    except (OSError, ValueError, http.client.HTTPException):  # OSError includes HTTP and network errors
        return False
    if not headers.get("Content-Type", "").startswith("image/") or not data or len(data) > MAX_PICTURE:
        return False
    with open(path, "wb") as f:
        f.write(data)
    return True


def save_frame(video_url, at, path):
    """One still from a video, at `at` seconds, at most 1280 pixels wide."""
    try:
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", "%.2f" % at, "-i", video_url,
                        "-frames:v", "1", "-vf", "scale='min(1280,iw)':-2", "-q:v", "3", path],
                       check=True, timeout=90, capture_output=True)
    except (subprocess.SubprocessError, OSError):
        return False
    return os.path.exists(path) and os.path.getsize(path) > 0


def picture_hash(path):
    """A 64-bit difference hash of a picture, or None if it's nearly blank (a black video frame)."""
    try:
        with Image.open(path) as im:
            gray = im.convert("L")
            if ImageStat.Stat(gray).stddev[0] < 12:
                return None
            px = list(gray.resize((9, 8)).getdata())
    except OSError:
        return None
    return sum(1 << i for i in range(64) if px[i // 8 * 9 + i % 8] > px[i // 8 * 9 + i % 8 + 1])


def post_summary(link):
    """'(Name: first words of the post)' for a post link, so a list of bare links can be judged; "" if gone."""
    ids = post_ids([link])
    d = post_data(ids[0]) if ids else None
    if not d:
        return ""
    text = re.sub(r"\s+", " ", re.sub(r"https?://\S+", "", d.get("text") or "")).strip()
    return "(%s: %s)" % ((d.get("user") or {}).get("name", ""), text[:140])


def post_quote(post_id):
    """(name, text) of a post worth a quote card, or None: no links, @-replies or very short posts."""
    d = post_data(post_id)
    if not d or d.get("possibly_sensitive") or (d.get("user") or {}).get("screen_name", "").lower() == "grok":
        return None  # Grok's answers to users aren't anyone's voice in the fight
    text = re.sub(r"https?://\S+", "", plain(d.get("text") or ""))
    text = re.sub(r"^(@\w+\s+)+", "", text.strip())
    text = re.sub(r"\s*\n\s*", " ", text).strip()
    if len(text) < QUOTE_MIN:
        return None
    if len(text) > QUOTE_MAX:
        text = text[:QUOTE_MAX].rsplit(" ", 1)[0] + " ..."
    return plain((d.get("user") or {}).get("name", "")).strip(), text


def plain(text):
    """Text without emoji and flags, which the card fonts would draw as empty boxes."""
    return re.sub("[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F\u200D]", "", text)


def first_font(paths, size):
    for p in paths:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def save_quote(name, text, path):
    """A 1280x720 card: the speaker's name and their words, readable at a glance on the car screen."""
    im = Image.new("RGB", (1280, 720), (18, 25, 34))
    draw = ImageDraw.Draw(im)
    size = 60 if len(text) < 120 else 50 if len(text) < 200 else 44
    font, bold = first_font(QUOTE_FONTS, size), first_font(QUOTE_BOLD, 40)
    lines, line = [], ""
    for word in text.split():
        if line and draw.textlength(line + " " + word, font=font) > 1120:
            lines.append(line)
            line = word
        else:
            line = (line + " " + word).strip()
    lines.append(line)
    gap = int(size * 1.3)
    # Centered in the top two-thirds: the page lays the headline and controls over the bottom third.
    y = max(40, (480 - (len(lines) * gap + 90)) // 2)
    draw.text((80, y), name, font=bold, fill=(96, 165, 250))
    for i, ln in enumerate(lines):
        draw.text((80, y + 90 + i * gap), ln, font=font, fill=(238, 242, 246))
    im.save(path, quality=88)
    return True


def slide_budget(seconds):
    """How many pictures a story of this length should get."""
    return max(SLIDES_PER_STORY, min(MAX_SLIDES, int(seconds // SECONDS_PER_SLIDE)))


def story_slides(story, folder, prefix, limit=SLIDES_PER_STORY):
    """Save up to `limit` pictures for one story; returns [{"src", "credit", "post"}]."""
    frames = shutil.which("ffmpeg")
    slides, seen, hashes = [], set(), []

    def add(pic, saved, check=True):
        name = "%s-%d.jpg" % (prefix, len(slides) + 1)
        path = os.path.join(folder, name)
        if not saved(path):
            return
        if Image and check:  # skip blank frames and repeats of a picture already in this story
            h = picture_hash(path)
            if h is None or any(bin(h ^ k).count("1") <= SAME_PICTURE for k in hashes):
                os.remove(path)
                return
            hashes.append(h)
        slides.append({"src": name, "credit": pic["credit"], "post": pic["post"]})
        if pic.get("card"):
            slides[-1]["card"] = True  # a quote card, not a photo: carpage.py won't open a show on it

    ids = post_ids((story.get("posts") or []) + (story.get("sources") or []), max(POSTS_PER_STORY, limit))
    for post_id in ids:
        for pic in post_pictures(post_id):
            if len(slides) >= limit:
                return slides
            if pic["url"] in seen:
                continue
            seen.add(pic["url"])
            add(pic, lambda path: save_picture(pic["url"], path))
            # A few stills from a video tell more of its story than the thumbnail alone.
            if pic["video"] and frames and pic["seconds"] >= 6:
                for frac in VIDEO_FRAMES:
                    if len(slides) >= limit:
                        break
                    add(pic, lambda path: save_frame(pic["video"], pic["seconds"] * frac, path))
        time.sleep(0.3)  # be gentle with the embed service
    # Still short (text replies quoting one photo): show what the posts say, in the order Grok listed them.
    for post_id in ids if Image and len(slides) < min(limit, SLIDES_PER_STORY) else []:
        if len(slides) >= limit:
            break
        quote = post_quote(post_id)
        if quote:
            add({"credit": quote[0], "post": "https://x.com/i/status/%s" % post_id, "card": True},
                lambda path: save_quote(quote[0], quote[1], path), check=False)
    return slides


def make_slideshow(base, title, stories, timeline):
    """Write base.slides.json (each story's start, end and pictures) plus the pictures in base-slides/.
    Never stops the show: the audio episode is already finished when this runs."""
    try:
        folder = base + "-slides"
        os.makedirs(folder, exist_ok=True)
        print("Collecting photos for the slideshow ...", flush=True)
        rel = os.path.basename(folder) + "/"

        def story_of(n):
            return stories[n - 1] if 1 <= n <= len(stories) else {}

        with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
            found = list(pool.map(lambda entry: story_slides(story_of(entry[0]), folder, "s%02d" % entry[0],
                                                             slide_budget(entry[2] - entry[1]))
                                  if story_of(entry[0]) else [], timeline))
        items = []
        for (n, start, end), slides in zip(timeline, found):
            st = story_of(n)
            items.append({"n": n, "segment": st.get("segment", ""), "headline": st.get("headline", "" if n else title),
                          "credibility": st.get("credibility", ""), "start": start, "end": end,
                          "slides": [dict(s, src=rel + s["src"]) for s in slides]})
        write_json(base + ".slides.json", {"title": title, "audio": os.path.basename(base) + ".mp3",
                                           "duration": timeline[-1][2] if timeline else 0, "stories": items})
        marked = {n for n, _, _ in timeline}
        missing = [st.get("headline", "") for k, st in enumerate(stories, 1) if k not in marked]
        print("Slideshow: %d photos for %d stories%s" % (
            sum(len(i["slides"]) for i in items), len(marked - {0}),
            "; no marker in the script for: " + "; ".join(missing) if missing else ""), flush=True)
    except Exception as e:  # noqa: BLE001 - photos are a bonus; never lose the episode over them
        print("Slideshow skipped (%s: %s)" % (type(e).__name__, e), flush=True)
