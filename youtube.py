#!/usr/bin/env python3
"""XRadio YouTube: daily shows made from recent YouTube videos, for the car page (web.py).
Each video's soundtrack plays in full, with stills taken wherever its picture changes, and a short
spoken introduction before it. PartyLine skips them; carpage.py publishes them to their own site.

  python3 youtube.py              build each of today's YouTube shows not built yet, one after another
  python3 youtube.py SHOW         build only that show (its "id": youtube, ai, conflicts ...)
  python3 youtube.py [SHOW] --picks   only pick and check the videos, and print them (no downloads)

Settings: "youtube" in config.json: shared settings, plus "shows", each with an id, name, length and
topics. A topic has a search "query", "days" back, and optionally a "note" (what it wants, read by the
judge), "max_minutes"/"min_minutes" for its videos, "count", "strict", "prefer_channels" and "match" (a title
pattern for the show's "trusted" channels: @handles tried before searching; "min_videos" tops a short show up). Needs YOUTUBE_API_KEY in .env (searching), and
yt-dlp (downloads; "ytdlp" setting) plus ffmpeg on the machine. Videos without captions are transcribed
with faster-whisper, if the "whisper_python" setting points at a Python that has it.
"""
import datetime as dt
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import wave

import carpage
import voice
from common import (EPISODES, QUICK_WAITS, fetch, grok, load_config, load_env, need_key, parse_json_block,
                    try_get, write_json)

API = "https://www.googleapis.com/youtube/v3/"
PLAYED = os.path.join(EPISODES, "youtube-played.json")
RATE = 44100  # every piece is converted to this, mono, so the pieces join exactly
MIN_SLIDE = 8  # seconds; the car page keeps each picture up at least this long
FILL_GAP = 40  # seconds without a scene change before an extra still is taken
CANDIDATES = 3  # videos checked per topic before giving up on it
TRUSTED_UPLOADS = 30  # newest uploads to look through per trusted channel
SCENE = 0.3  # ffmpeg scene-change threshold (0-1); lower takes more pictures
MIN_WORDS = 150  # fewer spoken words than this (music, a silent map) is no use in the car

JUDGE_PROMPT = """You check YouTube videos for a private daily radio show for {listener}. Today is {today}.

Topic: {topic}{note}
Title: {title}
Channel: {channel}
Posted: {posted} ({age})
Description (start): {description}

Transcript ({transcript_note}):
{transcript}

Judge three things:
1. Topic. Is the video really about the topic above, as its note describes (not, say, a video game or an ad \
that shares its words), and spoken in English? A video in another language is not on topic.
2. Freshness. Many videos have a new title and cover but are mostly old material. Is the substance new, from \
the last few days, or recycled older content with a fresh opening? Look for dates, recent events and \
whether the claims are current.
3. Credibility. Is this careful, sourced reporting or analysis, or is it hype, a sales pitch, clickbait, \
or claims well beyond the evidence?{strict}

Reply with only a JSON object:
{{"on_topic": true | false,
 "freshness": "new" | "mostly new" | "repackaged",
 "freshness_reason": "one short sentence",
 "credibility": "solid" | "mixed" | "dubious",
 "credibility_reason": "one short sentence",
 "summary": "one plain sentence, under 25 words, saying what the video is about, for a radio host to read \
before it plays; no hype, no channel name"}}"""

STRICT = """ Hype is common on this topic: be strict. A video that sells a product or supplement, overstates one \
small study, presents old findings as breakthroughs, or leans on a leak, rumor or sensational title that its \
content doesn't back up is "dubious"."""


# ---------- searching ----------

def youtube_get(path, **params):
    params["key"] = need_key("YOUTUBE_API_KEY")
    status, data = try_get(API + path + "?" + urllib.parse.urlencode(params), {}, QUICK_WAITS)
    if status != 200:
        sys.exit("YouTube %s failed (%s): %s" % (path, status, json.dumps(data)[:300]))
    return data


def seconds_of(iso):
    """'PT12M3S' -> 723."""
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", iso or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


def parse_time(stamp):
    return dt.datetime.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc)


def video_details(ids):
    """The API's full record for each video id (50 per request, the API's limit)."""
    items = []
    for i in range(0, len(ids), 50):
        items += youtube_get("videos", part="snippet,contentDetails,statistics", id=",".join(ids[i:i + 50])).get("items", [])
    return items


def scored_videos(yt, topic, items, now, played, low, high):
    """The usable videos among items, best first. Score: views per hour since posting (what's catching on
    today, not just big channels), halved every half of the topic's freshness window."""
    days = topic.get("days", 2)
    blocked = {c.lower() for c in yt.get("block_channels", [])}
    preferred = {c.lower() for c in yt.get("prefer_channels", []) + topic.get("prefer_channels", [])}
    picks = []
    for v in items:
        sn, secs = v["snippet"], seconds_of(v["contentDetails"].get("duration"))
        lang = sn.get("defaultAudioLanguage") or sn.get("defaultLanguage") or "en"
        if (v["id"] in played or sn.get("liveBroadcastContent", "none") != "none" or not lang.startswith("en")
                or sn["channelTitle"].lower() in blocked
                or not low * 60 <= secs <= high * 60):
            continue
        hours = max(2.0, (now - parse_time(sn["publishedAt"])).total_seconds() / 3600)
        if hours > days * 24:
            continue
        views = int(v.get("statistics", {}).get("viewCount", 0))
        score = views / hours * 0.5 ** (hours / (days * 12.0))
        if sn["channelTitle"].lower() in preferred:
            score *= 3
        picks.append({"id": v["id"], "title": sn["title"], "channel": sn["channelTitle"],
                      "posted": sn["publishedAt"], "hours": hours, "seconds": secs, "views": views,
                      "score": score, "description": sn.get("description", ""),
                      "thumbnail": best_thumbnail(sn.get("thumbnails", {}))})
    return sorted(picks, key=lambda p: -p["score"])


def candidates(yt, topic, now, played):
    """Recent videos for one topic from a YouTube search (100 quota units)."""
    days = topic.get("days", 2)
    low, high = topic.get("min_minutes", yt.get("video_min_minutes", 3)), topic.get("max_minutes", yt.get("video_max_minutes", 20))
    found = youtube_get("search", part="id", q=topic["query"], type="video", order="relevance",
                        publishedAfter=(now - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        videoDuration="medium" if high <= 20 else "any", relevanceLanguage="en", regionCode="US",
                        safeSearch="moderate", maxResults=25)
    ids = [it["id"]["videoId"] for it in found.get("items", []) if it.get("id", {}).get("videoId")]
    return scored_videos(yt, topic, video_details(ids), now, played, low, high) if ids else []


def trusted_uploads(show):
    """The latest uploads of the show's "trusted" channels, given as @handles (about 3 quota units a channel).
    Returns (video records, channel names). A channel that can't be reached is skipped."""
    ids, names = [], set()
    for handle in show.get("trusted", []):
        try:
            found = youtube_get("channels", part="snippet,contentDetails", forHandle=handle).get("items", [])
            if not found:
                print("No channel for %s" % handle, flush=True)
                continue
            names.add(found[0]["snippet"]["title"])
            uploads = found[0]["contentDetails"]["relatedPlaylists"]["uploads"]
            items = youtube_get("playlistItems", part="contentDetails", playlistId=uploads, maxResults=TRUSTED_UPLOADS)
            ids += [it["contentDetails"]["videoId"] for it in items.get("items", [])]
        except SystemExit as e:
            print("Skipping %s: %s" % (handle, e), flush=True)
    return (video_details(ids) if ids else []), names


def trusted_candidates(yt, topic, uploads, now, played):
    """The trusted channels' videos whose titles match the topic's "match" pattern, best first. News clips
    run short, so these may be shorter than searched videos ("trusted_min_minutes")."""
    if not topic.get("match"):
        return []
    fits = [v for v in uploads if re.search(topic["match"], v["snippet"]["title"], re.I)]
    low = topic.get("min_minutes", yt.get("trusted_min_minutes", yt.get("video_min_minutes", 3)))
    return scored_videos(yt, topic, fits, now, played, low, topic.get("max_minutes", yt.get("video_max_minutes", 20)))


def best_thumbnail(thumbs):
    for size in ("maxres", "standard", "high", "medium", "default"):
        if thumbs.get(size, {}).get("url"):
            return thumbs[size]["url"]
    return ""


def age_words(hours):
    if hours < 2:
        return "within the last hour or two"
    if hours < 20:
        return "%d hours ago" % round(hours)
    days = round(hours / 24)
    return "yesterday" if days <= 1 else "%d days ago" % days


# ---------- checking ----------

def ytdlp(yt, *args, timeout=600):
    """Run yt-dlp (anonymously: never with a signed-in account)."""
    cmd = [os.path.expanduser(yt.get("ytdlp", "yt-dlp")), "--js-runtimes", "node", "-q", "--no-warnings",
           "--no-playlist", "--ignore-errors"] + list(args)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def watch_url(vid):
    return "https://www.youtube.com/watch?v=" + vid


def captions(yt, vid, work):
    """The video's English captions as plain text ("" if it has none)."""
    ytdlp(yt, "--skip-download", "--write-subs", "--write-auto-subs", "--sub-langs", "en,en-US,en-GB,en-orig",
          "--sub-format", "vtt", "-o", os.path.join(work, "cap-" + vid + ".%(ext)s"), watch_url(vid), timeout=120)
    for name in sorted(os.listdir(work)):
        if name.startswith("cap-" + vid) and name.endswith(".vtt"):
            with open(os.path.join(work, name), encoding="utf-8", errors="replace") as f:
                return vtt_text(f.read())
    return ""


def vtt_text(vtt):
    """Caption text without timings, tags or the repeated lines of auto-captions."""
    out = []
    for line in vtt.splitlines():
        line = re.sub(r"<[^>]+>", "", line).replace("&nbsp;", " ").strip()
        if not line or "-->" in line or line.startswith(("WEBVTT", "Kind:", "Language:")) or line.isdigit():
            continue
        if not out or out[-1] != line:
            out.append(line)
    return " ".join(out)


WHISPER = """
import sys, wave, numpy as np
from faster_whisper import WhisperModel
w = wave.open(sys.argv[1]); a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
segs, _ = WhisperModel("small.en", device="cpu", compute_type="int8", cpu_threads=16).transcribe(a, vad_filter=True)
print(" ".join(s.text.strip() for s in segs))
"""


def transcribe_start(yt, vid, work, seconds=180):
    """When a video has no captions: transcribe its first few minutes on this machine."""
    py = os.path.expanduser(yt.get("whisper_python", ""))
    if not py or not os.path.exists(py):
        return ""
    audio = download_audio(yt, vid, work)
    if not audio:
        return ""
    clip = os.path.join(work, "start-" + vid + ".wav")
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-t", str(seconds), "-i", audio,
                    "-ac", "1", "-ar", "16000", clip], capture_output=True, timeout=120)
    done = subprocess.run([py, "-c", WHISPER, clip], capture_output=True, text=True, timeout=900)
    return done.stdout.strip()


def judge(cfg, topic, video, transcript, note, today):
    prompt = JUDGE_PROMPT.format(
        listener=cfg.get("listener_name", "the listener"), today=today.strftime("%A, %B %-d, %Y"),
        topic=topic["title"], note="\nWhat this topic wants: " + topic["note"] if topic.get("note") else "",
        title=video["title"], channel=video["channel"], posted=video["posted"][:16],
        age=age_words(video["hours"]), description=video["description"][:600].replace("\n", " "),
        transcript=transcript[:12000] or "(none available: judge from the title and description, cautiously)",
        transcript_note=note, strict=STRICT if topic.get("strict") else "")
    text, _, _ = grok(cfg, prompt)
    return parse_json_block(text) or {}


def acceptable(topic, verdict):
    if verdict.get("on_topic") is not True or verdict.get("freshness") not in ("new", "mostly new"):
        return False
    return verdict.get("credibility") == "solid" or (verdict.get("credibility") == "mixed" and not topic.get("strict"))


def youtube_shows(cfg):
    """The YouTube shows in config.json; older configs have a single show's "topics" instead."""
    yt = cfg["youtube"]
    return yt.get("shows") or [{"id": "youtube", "name": "YouTube", "max_minutes": yt.get("max_minutes", 60),
                                "topics": yt["topics"]}]


def pick_videos(cfg, show, now, work):
    """One video per topic slot ("count" per topic, default 1), each checked for freshness and credibility.
    The show's trusted channels are tried first, then a YouTube search. A show with "min_videos" that comes up
    short is topped up with the trusted channels' videos that only a "strict" topic turned down."""
    yt = cfg["youtube"]
    played = read_played()
    chosen, used_channels, budget = [], set(), show.get("max_minutes", 60) * 60
    uploads, trusted = trusted_uploads(show)
    runners_up = []
    for topic in show["topics"]:
        wanted = topic.get("count", 1)
        found = 0
        for pool in (lambda: trusted_candidates(yt, topic, uploads, now, played),
                     lambda: candidates(yt, topic, now, played)):
            if found >= wanted:
                break
            tried = 0
            for video in pool():
                if found >= wanted or tried >= CANDIDATES * wanted:
                    break
                if video["channel"] in used_channels or any(v["id"] == video["id"] for v in chosen):
                    continue
                tried += 1
                print("Checking %s: %s (%s, %d min, %s) ..." % (topic["title"], video["title"], video["channel"],
                                                              video["seconds"] // 60, age_words(video["hours"])), flush=True)
                text, note = captions(yt, video["id"], work), "captions"
                if len(text.split()) < MIN_WORDS:
                    text, note = transcribe_start(yt, video["id"], work), "first minutes, transcribed"
                if len(text.split()) < MIN_WORDS:
                    print("   skipped: almost no speech", flush=True)
                    continue
                verdict = judge(cfg, topic, video, text, note or "none", now.date())
                print("   %s / %s / %s: %s %s" % ("on topic" if verdict.get("on_topic") else "OFF TOPIC",
                                                  verdict.get("freshness", "?"), verdict.get("credibility", "?"),
                                             verdict.get("freshness_reason", ""), verdict.get("credibility_reason", "")),
                      flush=True)
                video.update(topic=topic["title"], verdict=verdict)
                if acceptable(topic, verdict):
                    chosen.append(video)
                    used_channels.add(video["channel"])
                    found += 1
                elif video["channel"] in trusted and acceptable({}, verdict):
                    runners_up.append(video)
    for video in top_up(chosen, runners_up, show.get("min_videos", 0)):
        print("Adding, to reach the show's minimum: %s (%s)" % (video["title"], video["channel"]), flush=True)
    order = [t["title"] for t in show["topics"]]
    chosen.sort(key=lambda v: order.index(v["topic"]))
    # Over the show's length: drop the longest videos from the topics listed last.
    while chosen and sum(v["seconds"] for v in chosen) > budget:
        chosen.remove(max(chosen[len(chosen) // 2:], key=lambda v: v["seconds"]))
    return chosen


def top_up(chosen, runners_up, minimum):
    """Add runners-up to chosen until it has minimum videos: topics with no video yet first, one video per
    channel. Returns the ones added."""
    added = []
    for video in sorted(runners_up, key=lambda v: any(c["topic"] == v["topic"] for c in chosen)):
        if len(chosen) >= minimum:
            break
        if all(c["channel"] != video["channel"] and c["id"] != video["id"] for c in chosen):
            chosen.append(video)
            added.append(video)
    return added


def read_played():
    try:
        with open(PLAYED) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


# ---------- building ----------

def download_audio(yt, vid, work):
    out = os.path.join(work, "a-" + vid)
    for name in os.listdir(work):
        if name.startswith("a-" + vid + "."):
            return os.path.join(work, name)
    ytdlp(yt, "-f", "ba/b", "-o", out + ".%(ext)s", watch_url(vid))
    for name in os.listdir(work):
        if name.startswith("a-" + vid + "."):
            return os.path.join(work, name)
    return None


def download_video(yt, vid, work):
    """The picture only, at most 720p (stills are shown at up to 1280 pixels wide)."""
    out = os.path.join(work, "v-" + vid)
    ytdlp(yt, "-f", "bv*[height<=720][ext=mp4]/bv*[height<=720]/b[height<=720]", "-o", out + ".%(ext)s",
          watch_url(vid))
    for name in os.listdir(work):
        if name.startswith("v-" + vid + "."):
            return os.path.join(work, name)
    return None


def to_wav(src, dst, loudness=True):
    """Convert to 44.1 kHz mono WAV, evening out loudness so videos and voice sound alike."""
    filters = ["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"] if loudness else []
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", src] + filters +
                   ["-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le", dst], check=True, capture_output=True,
                   timeout=900)
    with wave.open(dst) as w:
        return w.getnframes() / float(w.getframerate())


def speak_wav(cfg, text, dst):
    """A spoken introduction, in Part 3's voice (Grok; no ElevenLabs characters)."""
    v = cfg.get("youtube", {}).get("voice") or cfg.get("culture_voice") or cfg["backup_voice"]
    mp3 = dst[:-4] + ".mp3"
    clip, _ = voice.clean_mp3(voice.speak_grok(v, text) if voice.is_grok(v) else voice.speak_eleven(v, text))
    with open(mp3, "wb") as f:
        f.write(clip)
    return to_wav(mp3, dst)


def scene_stills(video, folder, prefix, length):
    """Stills wherever the picture changes, at least MIN_SLIDE seconds apart, plus one wherever nothing
    changes for FILL_GAP seconds. Returns [(seconds into the video, file name)]."""
    tmp = tempfile.mkdtemp(dir=folder)
    try:
        done = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-y", "-i", video, "-vf",
             "select='eq(n,0)+gt(scene,%s)',showinfo,scale='min(1280,iw)':-2" % SCENE, "-vsync", "vfr",
             "-q:v", "3", os.path.join(tmp, "%04d.jpg")], capture_output=True, text=True, timeout=1800)
        times = [float(t) for t in re.findall(r"pts_time:([0-9.]+)", done.stderr)]
        frames = sorted(os.listdir(tmp))
        stills, last = [], -MIN_SLIDE
        for t, name in zip(times, frames):
            if t - last >= MIN_SLIDE:
                stills.append((t, os.path.join(tmp, name)))
                last = t
        # Fill long stretches with no scene change (a talking head) so the screen still moves on.
        bounds = [s[0] for s in stills] + [length]
        extra = []
        for a, b in zip(bounds, bounds[1:]):
            gaps = int((b - a) // FILL_GAP)
            for k in range(1, gaps + 1):
                at = a + (b - a) * k / (gaps + 1)
                path = os.path.join(tmp, "fill-%07.1f.jpg" % at)
                subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", "%.2f" % at, "-i", video,
                                "-frames:v", "1", "-vf", "scale='min(1280,iw)':-2", "-q:v", "3", path],
                               capture_output=True, timeout=120)
                if os.path.exists(path):
                    extra.append((at, path))
        result = []
        for i, (t, path) in enumerate(sorted(stills + extra)):
            name = "%s-%03d.jpg" % (prefix, i + 1)
            shutil.move(path, os.path.join(folder, name))
            result.append((t, name))
        return result
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def save_thumbnail(url, path):
    if not url:
        return False
    try:
        status, _, body = fetch(urllib.request.Request(url), 30, QUICK_WAITS, limit=8 * 1024 * 1024)
    except Exception:
        return False
    if status != 200 or not body:
        return False
    with open(path, "wb") as f:
        f.write(body)
    return True


def show_base(show, now):
    return os.path.join(EPISODES, "xradio-%s-yt-%s" % (now.date().isoformat(), show["id"]))


def build_show(cfg, show, now, videos, work):
    day = now.strftime("%A, %B %-d")
    base = show_base(show, now)
    folder = base + "-slides"
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    rel = os.path.basename(folder) + "/"
    yt = cfg["youtube"]
    total_min = round(sum(v["seconds"] for v in videos) / 60)
    pieces, stories, at = [], [], 0.0

    opening = "This is X Radio, %s, for %s: %d videos, about %d minutes." % (show["name"], day, len(videos),
                                                                              total_min)
    secs = speak_wav(cfg, opening, os.path.join(work, "intro-0.wav"))
    pieces.append(os.path.join(work, "intro-0.wav"))
    title = "%s: %s" % (show["name"], now.strftime("%A, %B %-d, %Y"))
    stories.append({"n": 0, "segment": "", "headline": title, "credibility": "", "start": 0.0, "end": secs,
                    "slides": []})
    at = secs

    for n, v in enumerate(videos, 1):
        print("Building %d of %d: %s ..." % (n, len(videos), v["title"]), flush=True)
        audio = download_audio(yt, v["id"], work)
        picture = download_video(yt, v["id"], work)
        if not audio:
            print("   couldn't download it; skipped", flush=True)
            continue
        mins = max(1, round(v["seconds"] / 60))
        intro = "%s %s, %d minute%s. From %s, posted %s. %s" % ("First," if n == 1 else "Next,", v["topic"], mins,
                                                                "" if mins == 1 else "s", v["channel"],
                                                                age_words(v["hours"]), v["verdict"].get("summary", v["title"]))
        intro_wav = os.path.join(work, "intro-%d.wav" % n)
        intro_secs = speak_wav(cfg, intro, intro_wav)
        body_wav = os.path.join(work, "body-%d.wav" % n)
        body_secs = to_wav(audio, body_wav)
        pieces += [intro_wav, body_wav]
        start, video_start = at, at + intro_secs
        slides = []
        thumb = "v%02d-000.jpg" % n
        if save_thumbnail(v["thumbnail"], os.path.join(folder, thumb)):
            slides.append({"src": rel + thumb, "at": round(start, 2), "credit": v["channel"], "site": "YouTube",
                           "post": watch_url(v["id"])})
        if picture:
            for t, name in scene_stills(picture, folder, "v%02d" % n, body_secs):
                slides.append({"src": rel + name, "at": round(video_start + t, 2), "credit": v["channel"],
                               "site": "YouTube", "post": watch_url(v["id"])})
        at = video_start + body_secs
        stories.append({"n": n, "segment": "%s · %s" % (v["topic"], v["channel"]), "headline": v["title"],
                        "credibility": v["verdict"].get("freshness", ""), "start": round(start, 2),
                        "end": round(at, 2), "slides": slides, "video": watch_url(v["id"]),
                        "check": "%s %s" % (v["verdict"].get("freshness_reason", ""),
                                            v["verdict"].get("credibility_reason", ""))})

    # Join the pieces (all the same WAV format) and encode the show once.
    joined = os.path.join(work, "show.wav")
    with wave.open(joined, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        for p in pieces:
            with wave.open(p) as w:
                out.writeframes(w.readframes(w.getnframes()))
    tmp = base + ".tmp.mp3"
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", joined, "-c:a", "libmp3lame",
                    "-b:a", "96k", tmp], check=True, capture_output=True, timeout=1800)
    os.replace(tmp, base + ".mp3")
    write_json(base + ".slides.json", {"title": title, "audio": os.path.basename(base) + ".mp3",
                                       "duration": round(at, 2), "stories": stories})
    played = read_played()
    played.update({v["id"]: now.date().isoformat() for v in videos})
    write_json(PLAYED, played)
    print("Show: %s.mp3  (%d videos, %.0f minutes)" % (base, len(stories) - 1, at / 60), flush=True)
    return base


def prune(cfg, today):
    """Delete YouTube shows older than "keep_days" (default 7); the regular shows are left alone."""
    keep = cfg["youtube"].get("keep_days", 7)
    for name in os.listdir(EPISODES):
        m = re.match(r"^xradio-(\d{4}-\d\d-\d\d)-yt-", name)
        if m and (today - dt.date.fromisoformat(m.group(1))).days >= keep:
            path = os.path.join(EPISODES, name)
            shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
            print("Removed old YouTube show file: " + name)


def main():
    load_env()
    cfg = load_config()
    if "youtube" not in cfg:
        sys.exit('No "youtube" settings in config.json.')
    now = dt.datetime.now(dt.timezone.utc)
    local = dt.datetime.now()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    picks_only = "--picks" in sys.argv[1:]
    shows = [s for s in youtube_shows(cfg) if not args or s["id"] in args]
    if not shows:
        sys.exit("No YouTube show called %s. Shows: %s" % (
            " ".join(args), ", ".join(s["id"] for s in youtube_shows(cfg))))
    built = failed = 0
    for show in shows:
        if not picks_only and not args and os.path.exists(show_base(show, local) + ".mp3"):
            print("%s: already built today" % show["name"], flush=True)
            continue
        print("\n===== %s =====" % show["name"], flush=True)
        work = tempfile.mkdtemp(prefix="xradio-yt-")
        try:  # one show's problem never stops the next one
            videos = pick_videos(cfg, show, now, work)
            print("\nPicked %d videos, %.0f minutes:" % (len(videos), sum(v["seconds"] for v in videos) / 60))
            for v in videos:
                print("- %-22s %s (%s, %d min, %s)" % (v["topic"], v["title"], v["channel"], v["seconds"] // 60,
                                                      age_words(v["hours"])))
            if videos and not picks_only:
                build_show(cfg, show, local, videos, work)
                built += 1
        except Exception as e:  # noqa: BLE001
            print("%s failed (%s: %s)" % (show["name"], type(e).__name__, e), flush=True)
            failed += 1
        finally:
            shutil.rmtree(work, ignore_errors=True)
    if built:
        prune(cfg, local.date())
        if cfg.get("carpage", {}).get("repo"):
            try:  # the public car page is an extra: a problem there never fails the show
                carpage.cmd_publish()
            except (Exception, SystemExit) as e:  # noqa: BLE001
                print("Public car page skipped (%s: %s)" % (type(e).__name__, e), flush=True)
    if failed:
        sys.exit("%d YouTube show(s) failed; a retry builds only those" % failed)


if __name__ == "__main__":
    main()
