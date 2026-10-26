#!/usr/bin/env python3
"""XRadio: a shared news show built from X posts, refreshed a couple of times a day.

  python3 xradio.py keys                 test every key in .env (shows only the last 4 characters)
  python3 xradio.py voices               list the ElevenLabs voices on your account
  python3 xradio.py use "Voice Name"     make that voice the show's newscaster
                                         (Grok voices: use "grok:rex", "grok:sirius", ...)
  python3 xradio.py sample "Voice Name"  read a short test line in that voice
  python3 xradio.py episode [RANKING]    build an episode (script + MP3); RANKING is one of
                                         important (default), newest, popular, controversial, discussed,
                                         debate (Part 2; needs today's Part 1 "important" first),
                                         culture (Part 3, Culture Wars; needs Part 1, and uses Part 2 if there)
  python3 xradio.py program              the regular show: Part 1 then Part 2, published to Transistor
  python3 xradio.py episode --script-only   write the script but skip the voice
  python3 xradio.py voice episodes/xradio-DATE.md   voice a script written earlier
  python3 xradio.py shows                list your Transistor shows (to find the show number)
  python3 xradio.py publish episodes/xradio-DATE.md  upload that episode to Transistor and publish it

Settings live in config.json, API keys in .env. Output goes to episodes/.
With "slideshow": true in config.json, each episode also gets photos from its posts and a timing file
(episodes/NAME.slides.json) for the web page in web.py.
Uses only the Python standard library, plus ffmpeg for still frames from video posts (skipped without it).
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
EPISODES = os.path.join(HERE, "episodes")
XAI_URL = "https://api.x.ai/v1/responses"
ELEVEN = "https://api.elevenlabs.io"

# Approximate prices, used only for the cost line printed after each run.
PRICE_PER_POST = 5.0 / 1000
PRICE_PER_PROFILE = 10.0 / 1000


RETRY_WAITS = [15, 30, 60, 120, 240]  # seconds; about 8 minutes in all


def open_url(req, timeout):
    """urlopen that rides out network blips (e.g. the Wi-Fi reconnecting) and server hiccups."""
    for wait in RETRY_WAITS + [None]:
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if wait is None or (e.code < 500 and e.code != 429):
                raise
            reason = "HTTP %s" % e.code
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if wait is None:
                raise
            reason = str(getattr(e, "reason", e))
        print("Network problem (%s); retrying in %d seconds ..." % (reason, wait), flush=True)
        time.sleep(wait)


# ---------- setup ----------

def load_env():
    path = os.path.join(HERE, ".env")
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def need_key(name):
    val = os.environ.get(name, "")
    if not val:
        sys.exit("Missing %s. Copy .env.example to .env and paste your key into it." % name)
    return val


def load_config():
    with open(os.path.join(HERE, "config.json")) as f:
        return json.load(f)


def save_config(cfg):
    with open(os.path.join(HERE, "config.json"), "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")


def http(method, url, headers, body=None, timeout=300):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with open_url(req, timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:800]
        sys.exit("%s %s failed (%s): %s" % (method, url, e.code, detail))


# ---------- Grok ----------

def grok(cfg, prompt, tools=None):
    body = {"model": cfg["grok_model"], "input": [{"role": "user", "content": prompt}]}
    if tools:
        body["tools"] = tools
    raw = http("POST", XAI_URL, {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + need_key("XAI_API_KEY"),
    }, body, timeout=600)
    resp = json.loads(raw)
    text, urls = [], []
    for item in resp.get("output", []):
        if item.get("type") != "message":
            continue
        for part in item.get("content", []):
            if part.get("type") == "output_text":
                text.append(part.get("text", ""))
                for a in part.get("annotations", []) or []:
                    if a.get("url"):
                        urls.append(a["url"])
    usage = (resp.get("usage") or {}).get("server_side_tool_usage_details") or {}
    return "\n".join(text).strip(), urls, usage


def parse_json_block(text):
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    candidate = m.group(1) if m else text[text.find("{"):text.rfind("}") + 1]
    try:
        return json.loads(candidate)
    except ValueError:
        return None


# How each edition picks its stories. The edition name goes into file names and the show's opening.
RANKINGS = {
    "important": {
        "label": "Part 1: Top Stories",
        "pick": "Pick the 3 to 5 stories that matter most, judged by real-world significance, "
                "not by how much attention they got.",
    },
    "newest": {
        "label": "Latest edition",
        "pick": "Pick the 3 to 5 most recent significant stories, newest first, favoring the last few "
                "hours. Say roughly when each broke (\"within the last hour\", \"this afternoon\"). "
                "Mention when a story is still developing.",
    },
    "popular": {
        "label": "Most Popular edition",
        "pick": "Pick the 3 to 5 stories whose posts drew the most engagement (likes, reposts, views). "
                "Briefly say that a story is drawing wide attention, but report it on its merits.",
    },
    "controversial": {
        "label": "Most Controversial edition",
        "pick": "Pick the 3 to 5 stories that are most hotly disputed: posts where replies and quote posts "
                "show sharp disagreement, or that drew a Community Note. For each, state what was claimed, "
                "who disputes it and on what grounds, and what is actually established. Do not take sides.",
    },
    "discussed": {
        "label": "Most Discussed edition",
        "pick": "Pick the 3 to 5 stories with the most replies and quote posts. For each, report the news "
                "and then summarize in a sentence or two what people on X are saying about it, "
                "including the main points of view.",
    },
    # Part 2 of the program: built after Part 1 and fed its story list (see DEBATE_PROMPT).
    "debate": {
        "label": "Part 2: The Debate",
        "pick": "",
    },
    # Part 3 (afternoons): the day's most heated culture-war fights, analyzed (see CULTURE_PROMPT).
    "culture": {
        "label": "Part 3: Culture Wars",
        "pick": "",
    },
}

CREDIBILITY = """Credibility labels, use exactly one per story:
- "confirmed": reported by two or more independent credible accounts
- "single source": only one account reports it so far
- "opinions divided": the facts are not in doubt, but people disagree about what they mean or what should be done
- "facts disputed": the claim itself is contested by credible replies, other outlets, or a Community Note
Most stories are "confirmed" or "opinions divided". Use "facts disputed" only when the facts themselves are in question."""

# Story markers let the web page show each story's photos while it is being read. They are never spoken.
STORY_MARKS = """In the script, put a line containing only [[STORY n]] right before each story begins, where n is \
the story's number in your stories list (1 for the first). In "posts", list the x.com URLs of up to 4 posts \
the story is based on, most relevant first, preferring posts with photos or video."""

# How every script should sound. Listeners are informed adults; padding wastes their time.
STYLE = """Write for the ear, for informed adult listeners who want substance:
- every sentence must add new information; never restate, recap or summarize what was just said
- no wrap-up sentences at the end of a story or segment, and no preview lists
- no meta-commentary about the show, the news or the reporting ("take it as a briefing", "the reporting is still moving", "these are the developments we are watching", "it's a heavy day", "it is important to note", "in other words", "as we mentioned", "let's dive in")
- no rhetorical questions and no telling listeners how to feel about the news
- use the available length for more stories and more substance (context, key numbers, background, what happens next), never for repetition
- no URLs, no @ signs, no hashtags, no emoji, no bullet points
- name sources in plain words ("Reuters reports", "The Kyiv Independent says"); spell out numbers the way a newsreader would say them when that helps
- calm, clear, neutral tone; no hype; do not invent details that are not in the posts"""

DEBATE_PROMPT = """You are the researcher and writer for Part 2 of a radio show called {show}. \
Part 2, "The Debate", is about what people on X are arguing about, not the hard news. \
This is the "{title}" segment.

Focus: {focus}

Part 1 already reported these hard-news stories, and earlier Part 2 segments already covered some topics \
(listed last); leave all of them out unless the argument about a Part 1 story is itself the biggest fight \
of the day in this segment. Never repeat a topic from an earlier Part 2 segment:
{recap}

Use X search (all of X, not just news outlets) for posts from {from_date} to now. Find the 2 or 3 \
topics in this segment that people are arguing about most: lots of replies and quote posts, sharp \
disagreement, ratioed posts, Community Notes, viral threads. Favor social, cultural and political \
controversy over breaking news.

For each topic:
- one or two sentences on what set it off (who said or did what)
- the main camps, with each side's strongest point in fair, neutral words; name notable voices \
(journalists, politicians, commentators, creators with large followings), never ordinary users
- give each side comparable airtime and a comparable number of named voices; if one side is mostly \
anonymous replies or has few prominent voices on X, say so rather than letting the louder side dominate
- what is actually established versus opinion, rumor or speculation; mention any Community Note
- ignore spam, bots and abuse; do not take sides or say who is right; no slurs or graphic detail

{credibility}

Write the segment script for a single host, about {words} words.
{style}

{marks}

Reply with only a JSON object in a ```json fenced block, shaped like:
{{"script": "...", "stories": [{{"headline": "...", "sources": ["account name or post URL", "..."], \
"posts": ["https://x.com/..."], \
"credibility": "...", "check": "one line: the main camps, and what the replies or Community Notes showed"}}]}}
"""

CULTURE_PROMPT = """You are the researcher and writer for Part 3 of a radio show called {show}. \
Part 3, "Culture Wars", analyzes the most heated culture-war fights on X today. This is the "{title}" segment.

Focus: {focus}

Leave out these topics, already covered earlier in the show or in an earlier Part 3 segment:
{recap}

Use X search (all of X) for posts from {from_date} to now. Find the culture-war fight that fits the focus \
and is most heated right now: the most hostile replies and quote posts, pile-ons, ratios, Community Notes and \
viral threads over identity, religion, race, gender, family, immigration and national identity, schools, \
speech and censorship, media and entertainment, crime and policing, or similar clashes of values.

Analyze it, don't just report it:
- what set it off: who said or did what, and when
- who amplified it: notable voices with large followings (journalists, politicians, commentators, creators), \
never ordinary users
- how each side frames it, and each side's strongest argument in fair, neutral words; give both sides \
comparable airtime and a comparable number of named voices
- how heated it is: ratios, pile-ons, quote-post dunks, Community Notes, signs of bots or coordinated accounts; \
describe the tone in plain words, but never repeat slurs, insults, threats or graphic detail
- what is actually established versus opinion, rumor or speculation, and what each side leaves out
- X leans right, so many of these fights are lopsided there. If one side clearly dominates on X, say so on air, \
then use web search to give the other side's strongest case as it is argued off X, naming the outlet or person. \
Never present the louder side on X as a consensus.
- do not take sides, say who is right, or tell listeners how to feel

{credibility}

Write the segment script for a single host, about {words} words.
{style}

{marks}

Reply with only a JSON object in a ```json fenced block, shaped like:
{{"script": "...", "stories": [{{"headline": "...", "sources": ["account name or post URL", "..."], \
"posts": ["https://x.com/..."], \
"credibility": "...", "check": "one line: the sides, how lopsided it is on X, and what is established"}}]}}
"""

EARLIER_NOTE = """This is the afternoon show. This morning's show already covered:
%s
Lead with what is new since this morning. Include a morning story only if there is a significant \
development, and then report only the update (one clause of context at most).

"""

SEGMENT_PROMPT = """You are the researcher and writer for a radio news show called {show}, \
a shared episode many people listen to, often while driving.

Segment: {title}
Focus: {focus}

Use X search to find posts on this topic from {from_date} to now. \
{pick} Prefer facts reported by multiple accounts. \
If an account is a government or party to a conflict, say so ("Russia's foreign ministry claims...").

Before using a story, check it: open the post's thread and look at the replies, quote posts, \
and any Community Note, the way X's "explain this post" feature would. If credible replies or a \
Community Note dispute the facts, either leave it out or say on air that it is disputed and by whom. \
Never present a single unconfirmed claim as fact.

{earlier}{credibility}

Write the segment script for a single newscaster, about {words} words.
{style}

{marks}

Reply with only a JSON object in a ```json fenced block, shaped like:
{{"script": "...", "stories": [{{"headline": "...", "sources": ["account name or post URL", "..."], \
"posts": ["https://x.com/..."], \
"credibility": "...", "check": "one line on what the replies or Community Notes showed"}}]}}
"""

ASSEMBLE_PROMPT = """You are the editor of {show}, a shared news show built from posts on X. \
This is the {part} {edition}, for {today}. Below are the segment scripts, in order. Join them into \
one finished script for a single newscaster:
- open in one or two sentences: good {part}, show name, edition name and date, then go straight into \
the first story; no preview of what is coming; do not address any listener by name
- between segments (and before the close), put a line containing only [[BREAK]]; the voice pauses there
- after each [[BREAK]], begin with one short lead-in that names the new topic; word every lead-in differently, \
never reuse a transition phrase within the show, and avoid stock phrases like "turning now to" or "moving on"
- within a segment, when moving to a new story, a brief varied connective or place name helps the listener \
follow ("In Kyiv,", "On Wall Street,"); keep it short and never formulaic
- close with one sentence on what to watch next, then sign off; no recap of the show
- keep the segment content as written; remove any restating, recaps or filler, inside segments too
- keep every [[STORY n]] line exactly as written, on its own line at the start of the story it marks; \
never renumber, merge or drop them (they are not spoken); if you cut a whole story, cut its marker too
- plain spoken text only, apart from the [[BREAK]] and [[STORY n]] lines: no headings, no stage directions, no markdown
- total length about {words} words; trim the least important material if the segments run long, but \
never pad: if the segments are shorter, the show is shorter

{style}
{extra}

Reply with only the finished script text.

{segments}
"""


STORY_RE = re.compile(r"\[\[STORY (\d+)\]\]")


def renumber_stories(script, first, count):
    """A segment numbers its stories 1, 2, 3...; the show numbers them all in order (first + n).
    Markers outside the segment's own list are dropped; a script with none gets one for its first story."""
    def swap(m):
        n = int(m.group(1))
        return "[[STORY %d]]" % (first + n) if 1 <= n <= count else ""
    if count and not STORY_RE.search(script):
        script = "[[STORY 1]]\n" + script
    return STORY_RE.sub(swap, script)


def build_script(cfg, today, ranking, part, recap=None, earlier=None):
    """recap: for Parts 2 and 3, {segment title: [headlines of the earlier parts]}.
    earlier: for an afternoon show, {segment title: [this morning's headlines]}.
    Returns the script, the sources notes, posts read, cost, and every story in show order
    (story n of the show, as marked [[STORY n]] in the script, is stories[n - 1])."""
    from_date = (today - dt.timedelta(days=1)).isoformat()
    to_date = (today + dt.timedelta(days=1)).isoformat()
    debate, culture = ranking == "debate", ranking == "culture"
    minutes = (cfg.get("debate_minutes", 8) if debate else cfg.get("culture_minutes", 10) if culture
               else cfg["target_minutes"])
    # Parts 2 and 3 have their own segments (controversy, not hard news); older configs reuse Part 1's.
    segments = (cfg.get("debate_segments") or cfg["segments"] if debate else
                cfg["culture_segments"] if culture else cfg["segments"])
    # Segments get the whole show's length between them, less a little for the opening and transitions.
    scale = minutes * cfg["words_per_minute"] * 0.95 / sum(seg["words"] for seg in segments)
    # Parts 2 and 3 avoid everything the earlier parts reported, whatever segment it was in.
    heads = [h for hs in (recap or {}).values() for h in hs]
    covered = []  # topics already used by earlier segments of this part, so none repeats
    parts, notes, stories = [], [], []
    posts = profiles = 0
    for seg in segments:
        words = int(seg["words"] * scale)
        if debate or culture:
            print("Researching %s: %s ..." % ("the debate" if debate else "culture wars", seg["title"]), flush=True)
            # Opinions come from everyone, so these search beyond the trusted accounts. Culture Wars also
            # searches the web, for the side of a lopsided fight that is quiet on X.
            tool = [{"type": "x_search", "from_date": from_date, "to_date": to_date}] + ([{"type": "web_search"}] if culture else [])
            prompt = (DEBATE_PROMPT if debate else CULTURE_PROMPT).format(
                show=cfg["show_name"], title=seg["title"], focus=seg["focus"],
                recap="\n".join("- " + h for h in heads + covered) or "- (none)",
                from_date=from_date, words=words, credibility=CREDIBILITY, style=STYLE, marks=STORY_MARKS)
        else:
            seg_ranking = seg.get("ranking") or ranking
            print("Researching: %s (%s) ..." % (seg["title"], seg_ranking), flush=True)
            tool = [{"type": "x_search", "allowed_x_handles": seg["handles"][:20],
                     "from_date": from_date, "to_date": to_date}]
            prompt = SEGMENT_PROMPT.format(show=cfg["show_name"], title=seg["title"], focus=seg["focus"],
                                           pick=RANKINGS[seg_ranking]["pick"], credibility=CREDIBILITY, style=STYLE,
                                           from_date=from_date, words=words, marks=STORY_MARKS,
                                           earlier=EARLIER_NOTE % "\n".join("- " + h for h in earlier[seg["title"]])
                                           if earlier and earlier.get(seg["title"]) else "")
        text, urls, usage = grok(cfg, prompt, tool)
        posts += usage.get("x_posts_fetched", 0)
        profiles += usage.get("x_users_fetched", 0)
        data = parse_json_block(text) or {"script": text, "stories": []}
        seg_stories = data.get("stories") or []
        if not seg_stories and data.get("script"):
            # The researcher wrote the segment but left out its story list: keep it as one story, with the
            # posts it cited, so the slideshow and public page still have its pictures and posts.
            seg_stories = [{"headline": seg["title"], "sources": [], "credibility": "",
                            "posts": [u for u in dict.fromkeys(urls) if POST_ID_RE.search(u)][:4]}]
        parts.append((seg["title"], renumber_stories(data.get("script", "").strip(), len(stories), len(seg_stories))))
        stories += [dict(st, segment=seg["title"]) for st in seg_stories]
        covered += [st.get("headline", "") for st in seg_stories if st.get("headline")]
        notes.append((seg["title"], seg_stories, urls))

    print("Assembling the show ...", flush=True)
    joined = "\n\n".join("[%s]\n%s" % (t, s) for t, s in parts)
    total_words = minutes * cfg["words_per_minute"]
    culture_next = part != "morning" and "pm" in cfg.get("culture_editions", [])
    script, _, _ = grok(cfg, ASSEMBLE_PROMPT.format(
        show=cfg["show_name"], edition=RANKINGS[ranking]["label"], part=part,
        extra="- this is Part 2, about what people on X are arguing about; keep the opening to two sentences; "
              "the close should say this was Part 2" + (" and that Part 3, Culture Wars, comes next" if culture_next else "")
              if debate else
              "- this is Part 3, Culture Wars, the day's most heated culture-war fights on X, analyzed; keep the "
              "opening to two sentences; the close should say this was Part 3 and sign off for the day" if culture else
              "- the close should mention that Part 2, The Debate, comes next" if ranking == "important" else "",
        today=today.strftime("%A, %B %-d, %Y"), words=total_words, segments=joined, style=STYLE))
    cost = posts * PRICE_PER_POST + profiles * PRICE_PER_PROFILE
    return script, notes, posts, cost, stories


def write_notes(path, heading, notes, script):
    lines = ["# XRadio — %s" % heading, "", "## Sources", ""]
    for title, stories, urls in notes:
        lines.append("### " + title)
        for s in stories:
            lines.append("- **%s** [%s] — %s" % (s.get("headline", ""), s.get("credibility", "?"),
                                                 "; ".join(s.get("sources", []))))
            if s.get("check"):
                lines.append("  - Check: " + s["check"])
        for u in dict.fromkeys(urls):
            lines.append("  - " + u)
        lines.append("")
    lines += ["## Script", "", script, ""]
    with open(path, "w") as f:
        f.write("\n".join(lines))


# ---------- ElevenLabs ----------

def eleven_headers():
    return {"xi-api-key": need_key("ELEVENLABS_API_KEY"), "Content-Type": "application/json"}


def list_voices():
    raw = http("GET", ELEVEN + "/v1/voices", eleven_headers())
    return json.loads(raw).get("voices", [])


def find_voice(name):
    """An ElevenLabs voice by name, or a Grok voice written as grok:NAME (e.g. grok:rex)."""
    if name.lower().startswith("grok:"):
        vid = name[5:].strip().lower()
        return {"voice_id": vid, "name": "Grok " + vid.capitalize(), "engine": "grok"}
    voices = list_voices()
    exact = [v for v in voices if v["name"].lower() == name.lower()]
    loose = [v for v in voices if name.lower() in v["name"].lower()]
    match = exact or loose
    if not match:
        sys.exit('No voice named "%s". Run: python3 xradio.py voices' % name)
    return match[0]


def chunk_text(text, limit=2500):
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        while len(p) > limit:  # a single very long paragraph: split on sentences
            cut = p.rfind(". ", 0, limit) + 1 or limit
            chunks.append((cur + "\n\n" + p[:cut]).strip() if cur else p[:cut].strip())
            cur, p = "", p[cut:].strip()
        if cur and len(cur) + len(p) + 2 > limit:
            chunks.append(cur)
            cur = p
        else:
            cur = (cur + "\n\n" + p) if cur else p
    if cur:
        chunks.append(cur)
    return chunks


# MPEG audio bitrates (kbps) and sample rates, by version, for reading frame lengths.
_BITRATES = {1: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
             2: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]}
_RATES = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}


def mp3_frames(data):
    """Yield (frame, seconds) for each MP3 audio frame, skipping ID3 tags and Xing/Info header frames."""
    i, n = 0, len(data)
    while i + 4 <= n:
        if data[i:i + 3] == b"ID3" and i + 10 <= n:
            size = (data[i + 6] << 21) | (data[i + 7] << 14) | (data[i + 8] << 7) | data[i + 9]
            i += 10 + size
            continue
        h = int.from_bytes(data[i:i + 4], "big")
        if (h >> 21) & 0x7FF != 0x7FF or (h >> 17) & 3 != 1:  # not a Layer III frame header: resync
            i += 1
            continue
        version = (h >> 19) & 3  # 3 = MPEG1, 2 = MPEG2, 0 = MPEG2.5
        b_idx, r_idx, padding = (h >> 12) & 15, (h >> 10) & 3, (h >> 9) & 1
        if version == 1 or b_idx in (0, 15) or r_idx == 3:
            i += 1
            continue
        bitrate = _BITRATES[1 if version == 3 else 2][b_idx] * 1000
        rate = _RATES[version][r_idx]
        length = (144 if version == 3 else 72) * bitrate // rate + padding
        frame = data[i:i + length]
        if b"Xing" not in frame[:64] and b"Info" not in frame[:64]:
            yield frame, (1152 if version == 3 else 576) / rate
        i += length


def clean_mp3(data):
    """Join-safe MP3: drop ID3 tags and Xing/Info header frames, keep only audio frames.

    Each ElevenLabs piece starts with an Info frame giving that piece's length. Glued together, players
    read the first one and show the wrong duration and position, so all of them go; a constant-bitrate
    file with no Info frame gets its length from size and bitrate, which is exact.
    """
    return b"".join(frame for frame, _ in mp3_frames(data))


def mp3_seconds(data):
    return sum(secs for _, secs in mp3_frames(data))


def speak_grok(v, text):
    """Grok text-to-speech: one request per piece (up to 60,000 characters). Returns MP3 bytes."""
    body = {"text": text, "voice_id": v["voice_id"], "language": v.get("language", "en"), "speed": v.get("speed", 1.0),
            "output_format": {"codec": "mp3", "sample_rate": 44100, "bit_rate": 128000}}
    return http("POST", "https://api.x.ai/v1/tts", {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + need_key("XAI_API_KEY"),
    }, body, timeout=900)


SEGMENT_BREAK = "[[BREAK]]"
PAUSE = {"elevenlabs": '<break time="1.5s" />', "grok": "[long-pause]"}


def mark_pauses(text, engine):
    """Turn the editor's segment markers into the voice engine's own pause instruction.
    A marker at the very start or end of the text (a story piece) keeps its pause there."""
    pause = PAUSE["grok" if engine == "grok" else "elevenlabs"]
    parts = [p.strip() for p in text.split(SEGMENT_BREAK)]
    return ("\n\n" + pause + " ").join(p for i, p in enumerate(parts) if p or i in (0, len(parts) - 1)).strip()


def story_pieces(text):
    """Split a script at its [[STORY n]] markers: [(n, text)], n = 0 for the opening before the first story."""
    bits = STORY_RE.split(text)
    pieces = [(0, bits[0])] + [(int(bits[i]), bits[i + 1]) for i in range(1, len(bits), 2)]
    return [(n, t.strip()) for n, t in pieces if re.search(r"\w", t.replace(SEGMENT_BREAK, ""))]


def speak(cfg, text, out_mp3):
    """Voice a script into out_mp3. Each story is voiced separately so its place in the audio is known:
    returns [(story n, start seconds, end seconds)], with n = 0 for the opening."""
    v = cfg["voice"]
    if not v.get("voice_id"):
        sys.exit("No voice chosen yet. Run: python3 xradio.py voices, then: python3 xradio.py use \"Voice Name\"")
    grok_voice = v.get("engine") == "grok"
    pieces = story_pieces(text)
    # One request per piece for Grok; ElevenLabs takes about 2,500 characters a request.
    jobs = [(k, chunk) for k, (_, t) in enumerate(pieces)
            for chunk in ([mark_pauses(t, v.get("engine"))] if grok_voice else chunk_text(mark_pauses(t, "elevenlabs")))]
    if grok_voice:
        print("Voicing with Grok (%s) ..." % v["voice_id"], flush=True)
    data, seconds = b"", [0.0] * len(pieces)
    for i, (k, chunk) in enumerate(jobs):
        if grok_voice:
            audio = speak_grok(v, chunk)
        else:
            print("Voicing part %d of %d ..." % (i + 1, len(jobs)), flush=True)
            body = {
                "text": chunk,
                "model_id": v["model_id"],
                "voice_settings": {key: v[key] for key in ("stability", "similarity_boost", "style", "speed")},
                "previous_text": jobs[i - 1][1][-500:] if i > 0 else None,
                "next_text": jobs[i + 1][1][:500] if i + 1 < len(jobs) else None,
            }
            body = {key: val for key, val in body.items() if val is not None}
            audio = http("POST", "%s/v1/text-to-speech/%s?output_format=mp3_44100_128" % (ELEVEN, v["voice_id"]),
                         eleven_headers(), body)
        audio = clean_mp3(audio)
        seconds[k] += mp3_seconds(audio)
        data += audio
    with open(out_mp3, "wb") as out:
        out.write(data)
    timeline, t = [], 0.0
    for (n, _), secs in zip(pieces, seconds):
        timeline.append((n, round(t, 2), round(t + secs, 2)))
        t += secs
    return timeline


# ---------- slideshow (for the web page in web.py) ----------

# X's embedded-post service (what embedded posts on web pages use): public posts only, no key needed.
EMBED_URL = "https://cdn.syndication.twimg.com/tweet-result?id=%s&token=a"
POST_ID_RE = re.compile(r"(?:x|twitter)\.com/[^/\s]+/status/(\d+)")
BROWSER = {"User-Agent": "Mozilla/5.0 (XRadio slideshow)"}
SLIDES_PER_STORY = 6
VIDEO_FRAMES = (0.2, 0.5, 0.8)  # where in a video to take stills, as fractions of its length
# Link-card picture names, largest useful first (news posts usually carry a card instead of a photo).
CARD_IMAGES = ("photo_image_full_size_original", "summary_photo_image_original", "thumbnail_image_original",
               "photo_image_full_size_large", "summary_photo_image_large", "thumbnail_image_large")


def post_pictures(post_id):
    """Pictures from one post: its photos, video thumbnails (with the video, for stills), link-card image.
    Returns [{"url", "video", "seconds", "credit", "post"}]; posts X marks as sensitive give none."""
    try:
        code, d = try_get(EMBED_URL % post_id, BROWSER)
    except ValueError:  # not JSON: the service changed or is down
        return []
    if code != 200 or d.get("__typename") != "Tweet":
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
    """Download one picture; False if it isn't an image or is unreasonably large."""
    try:
        with open_url(urllib.request.Request(url, headers=BROWSER), 60) as r:
            if not r.headers.get("Content-Type", "").startswith("image/"):
                return False
            data = r.read(8 * 1024 * 1024 + 1)
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        return False
    if not data or len(data) > 8 * 1024 * 1024:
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


def story_slides(story, folder, prefix):
    """Save up to SLIDES_PER_STORY pictures for one story; returns [{"src", "credit", "post"}]."""
    ids = []
    for link in (story.get("posts") or []) + (story.get("sources") or []):
        m = POST_ID_RE.search(str(link))
        if m and m.group(1) not in ids:
            ids.append(m.group(1))
    frames = shutil.which("ffmpeg")
    slides, seen = [], set()
    for post_id in ids[:4]:
        for pic in post_pictures(post_id):
            if len(slides) >= SLIDES_PER_STORY:
                return slides
            if pic["url"] in seen:
                continue
            seen.add(pic["url"])
            name = "%s-%d.jpg" % (prefix, len(slides) + 1)
            if save_picture(pic["url"], os.path.join(folder, name)):
                slides.append({"src": name, "credit": pic["credit"], "post": pic["post"]})
            # A few stills from a video tell more of its story than the thumbnail alone.
            if pic["video"] and frames and pic["seconds"] >= 6:
                for frac in VIDEO_FRAMES:
                    if len(slides) >= SLIDES_PER_STORY:
                        break
                    name = "%s-%d.jpg" % (prefix, len(slides) + 1)
                    if save_frame(pic["video"], pic["seconds"] * frac, os.path.join(folder, name)):
                        slides.append({"src": name, "credit": pic["credit"], "post": pic["post"]})
        time.sleep(0.3)  # be gentle with the embed service
    return slides


def make_slideshow(base, title, stories, timeline):
    """Write base.slides.json (each story's start, end and pictures) plus the pictures in base-slides/.
    Never stops the show: the audio episode is already finished when this runs."""
    try:
        folder = base + "-slides"
        os.makedirs(folder, exist_ok=True)
        print("Collecting photos for the slideshow ...", flush=True)
        rel = os.path.basename(folder) + "/"
        items, where = [], {}
        for n, start, end in timeline:
            st = stories[n - 1] if 1 <= n <= len(stories) else {}
            slides = story_slides(st, folder, "s%02d" % n) if st else []
            items.append({"n": n, "segment": st.get("segment", ""), "headline": st.get("headline", title if not n else ""),
                          "credibility": st.get("credibility", ""), "start": start, "end": end,
                          "slides": [dict(s, src=rel + s["src"]) for s in slides]})
            where[n] = items[-1]
        show = {"title": title, "audio": os.path.basename(base) + ".mp3",
                "duration": timeline[-1][2] if timeline else 0, "stories": items}
        with open(base + ".slides.json", "w") as f:
            json.dump(show, f, indent=1)
        pics = sum(len(i["slides"]) for i in items)
        missing = [st.get("headline", "") for k, st in enumerate(stories, 1) if k not in where]
        print("Slideshow: %d photos for %d stories%s" % (pics, len(items) - (0 in where),
              "; no marker in the script for: " + "; ".join(missing) if missing else ""), flush=True)
    except Exception as e:  # noqa: BLE001 - photos are a bonus; never lose the episode over them
        print("Slideshow skipped (%s: %s)" % (type(e).__name__, e), flush=True)


# ---------- Transistor (podcast host) ----------

TRANSISTOR = "https://api.transistor.fm/v1"


def transistor(method, path, form=None, params=None):
    url = TRANSISTOR + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = urllib.parse.urlencode(form).encode() if form else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"x-api-key": need_key("TRANSISTOR_API_KEY")})
    try:
        with open_url(req, 120) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        sys.exit("Transistor %s %s failed (%s): %s" % (method, path, e.code, e.read().decode(errors="replace")[:500]))


def cmd_shows():
    for s in transistor("GET", "/shows").get("data", []):
        a = s["attributes"]
        print("%-10s %s%s" % (s["id"], a.get("title"), "  (private)" if a.get("private") else ""))
    print("\nPut the show's number in config.json as \"transistor_show_id\".")


def cmd_publish(md_path):
    """Upload an episode's MP3 to Transistor and publish it, with the sources page as show notes."""
    cfg = load_config()
    show_id = cfg.get("transistor_show_id")
    if not show_id:
        sys.exit("No transistor_show_id in config.json. Run: python3 xradio.py shows")
    mp3 = os.path.splitext(md_path)[0] + ".mp3"
    if not os.path.exists(mp3):
        sys.exit("No audio yet for %s" % md_path)
    marker = os.path.splitext(md_path)[0] + ".published"
    if os.path.exists(marker):
        print("Already published: %s" % os.path.basename(mp3))
        return
    with open(md_path) as f:
        notes = f.read()
    title = notes.splitlines()[0].lstrip("# ").strip()
    sources = notes.split("## Script", 1)[0].split("## Sources", 1)[-1].strip()

    print("Uploading %s ..." % os.path.basename(mp3), flush=True)
    auth = transistor("GET", "/episodes/authorize_upload", params={"filename": os.path.basename(mp3)})["data"]["attributes"]
    with open(mp3, "rb") as f:
        put = urllib.request.Request(auth["upload_url"], data=f.read(), method="PUT",
                                     headers={"Content-Type": auth["content_type"]})
    open_url(put, 600).read()

    ep = transistor("POST", "/episodes", form={
        "episode[show_id]": show_id,
        "episode[title]": title,
        "episode[summary]": "Today's news from X, with every story's sources and fact-check notes.",
        "episode[description]": sources.replace("**", "").replace("\n", "<br>"),
        "episode[audio_url]": auth["audio_url"],
        "episode[type]": "full",
    })["data"]
    transistor("PATCH", "/episodes/%s/publish" % ep["id"], form={"episode[status]": "published"})
    with open(marker, "w") as f:
        f.write(ep["id"] + "\n")
    print("Published: %s" % title)


# ---------- commands ----------

def env_candidates(prefix):
    """All NAME=value pairs in .env whose name starts with prefix, e.g. XAI_API_KEY_2."""
    found = []
    path = os.path.join(HERE, ".env")
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line.startswith(prefix) and "=" in line:
                    k, v = line.split("=", 1)
                    v = v.strip().strip('"').strip("'")
                    if v:
                        found.append((k.strip(), v))
    return found


def try_get(url, headers):
    req = urllib.request.Request(url, headers=headers)
    try:
        with open_url(req, 30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except urllib.error.URLError as e:
        return 0, {"error": str(e.reason)}


def cmd_keys():
    cfg = load_config()
    xai = env_candidates("XAI_API_KEY")
    eleven = env_candidates("ELEVENLABS_API_KEY")
    if not xai and not eleven:
        sys.exit("No keys found in .env yet.")

    print("xAI keys")
    for name, key in xai:
        tail = "..." + key[-4:]
        auth = {"Authorization": "Bearer " + key}
        code, info = try_get("https://api.x.ai/v1/api-key", auth)
        if code != 200:
            print("  %-16s %s  NOT WORKING: %s" % (name, tail, info.get("error") or info.get("code") or code))
            continue
        problems = [k for k in ("api_key_blocked", "api_key_disabled", "team_blocked") if info.get(k)]
        _, models = try_get("https://api.x.ai/v1/models", auth)
        ids = [m.get("id") for m in models.get("data", [])]
        has_model = cfg["grok_model"] in ids
        print("  %-16s %s  works. Name: %s. %s %s" % (
            name, tail, info.get("name") or "(unnamed)",
            ("PROBLEM: " + ", ".join(problems) + ".") if problems else "Not blocked.",
            ("Can use %s." % cfg["grok_model"]) if has_model
            else "Cannot use %s (has: %s)." % (cfg["grok_model"], ", ".join(i for i in ids if i.startswith("grok"))[:200])))

    print("\nElevenLabs keys")
    for name, key in eleven:
        tail = "..." + key[-4:]
        code, info = try_get(ELEVEN + "/v1/user/subscription", {"xi-api-key": key})
        if code != 200:
            detail = info.get("detail")
            msg = detail.get("message") if isinstance(detail, dict) else detail
            print("  %-22s %s  NOT WORKING: %s" % (name, tail, msg or code))
            continue
        used, limit = info.get("character_count", 0), info.get("character_limit", 0)
        reset = info.get("next_character_count_reset_unix")
        when = dt.datetime.fromtimestamp(reset).strftime("%b %-d") if reset else "unknown"
        print("  %-22s %s  works. Plan: %s (%s). Characters used %s of %s, resets %s. "
              "That's about %d episodes left this period." % (
                  name, tail, info.get("tier"), info.get("status"), "{:,}".format(used),
                  "{:,}".format(limit), when, max(0, limit - used) // 10000))


def cmd_voices():
    voices = sorted(list_voices(), key=lambda v: (v.get("category", ""), v["name"]))
    for v in voices:
        labels = ", ".join("%s" % val for val in (v.get("labels") or {}).values() if val)
        print("%-28s %-12s %s" % (v["name"], v.get("category", ""), labels))
    print("\n%d voices. Pick one with: python3 xradio.py use \"Voice Name\"" % len(voices))
    print("To add more, browse the Voice Library at elevenlabs.io and add voices to your account.")


def cmd_use(name):
    cfg = load_config()
    v = find_voice(name)
    cfg["voice"]["voice_id"], cfg["voice"]["voice_name"] = v["voice_id"], v["name"]
    cfg["voice"]["engine"] = v.get("engine", "elevenlabs")
    save_config(cfg)
    print("XRadio will now use: %s" % v["name"])


def cmd_sample(name=None):
    cfg = load_config()
    if name:
        v = find_voice(name)
        cfg["voice"]["voice_id"], cfg["voice"]["voice_name"] = v["voice_id"], v["name"]
        cfg["voice"]["engine"] = v.get("engine", "elevenlabs")
    os.makedirs(EPISODES, exist_ok=True)
    who = cfg["voice"].get("voice_name") or "this voice"
    out = os.path.join(EPISODES, "sample-%s.mp3" % re.sub(r"\W+", "-", who).strip("-").lower())
    speak(cfg, "Good morning %s. This is %s, and you're listening to %s. Here's what's happening today."
          % (cfg["listener_name"], who, cfg["show_name"]), out)
    print("Saved " + out)
    subprocess.run(["open", out])


def read_recap(md_path):
    """Part 1's headlines by segment, read back from its sources page."""
    recap, seg = {}, None
    with open(md_path) as f:
        for line in f:
            if line.startswith("## Script"):
                break
            if line.startswith("### "):
                seg = line[4:].strip()
                recap[seg] = []
            elif seg and line.startswith("- **"):
                recap[seg].append(line[4:].split("**", 1)[0])
    return recap


def cmd_episode(script_only=False, ranking=None, now=None, cfg=None):
    """Build one episode; returns the path of its sources page (.md)."""
    cfg = cfg or load_config()
    ranking = ranking or cfg.get("ranking", "important")
    if ranking not in RANKINGS:
        sys.exit("Unknown ranking %r. Choose from: %s" % (ranking, ", ".join(RANKINGS)))
    now = now or dt.datetime.now()
    today = now.date()
    part = "morning" if now.hour < 12 else "afternoon" if now.hour < 17 else "evening"
    os.makedirs(EPISODES, exist_ok=True)
    stem = os.path.join(EPISODES, "xradio-%s-%s-" % (today.isoformat(), "am" if now.hour < 12 else "pm"))
    base = stem + ranking
    recap = earlier = None
    morning = os.path.join(EPISODES, "xradio-%s-am-important.md" % today.isoformat())
    if ranking not in ("debate", "culture") and now.hour >= 12 and os.path.exists(morning):
        earlier = read_recap(morning)
    if ranking in ("debate", "culture"):
        part1 = stem + "important.md"
        if not os.path.exists(part1):
            sys.exit("%s follows Part 1. Build it first: python3 xradio.py episode important" % RANKINGS[ranking]["label"])
        recap = read_recap(part1)
        if ranking == "culture" and os.path.exists(stem + "debate.md"):
            recap.update({"Part 2: " + k: v for k, v in read_recap(stem + "debate.md").items()})
    if ranking == "culture" and cfg.get("culture_voice"):
        cfg = dict(cfg, voice=cfg["culture_voice"])  # Part 3 has its own voice
    print("Building the %s %s ..." % (part, RANKINGS[ranking]["label"]), flush=True)
    script, notes, posts, cost, stories = build_script(cfg, today, ranking, part, recap, earlier)
    heading = "%s, %s" % (RANKINGS[ranking]["label"], now.strftime("%A, %B %-d, %Y, %-I:%M %p"))
    write_notes(base + ".md", heading, notes, script)
    with open(base + ".stories.json", "w") as f:  # each story's posts, for the slideshow
        json.dump(stories, f, indent=1)
    words = len(script.split())
    print("Script: %s.md  (%d words, about %.0f minutes)" % (base, words, words / cfg["words_per_minute"]))
    print("X posts read: %d  (about $%.2f for X search, plus Grok tokens)" % (posts, cost))
    if not script_only:
        timeline = speak(cfg, script, base + ".mp3")
        print("Audio:  %s.mp3  (%d characters voiced)" % (base, len(script)))
        if cfg.get("slideshow"):
            make_slideshow(base, heading, stories, timeline)
    return base + ".md"


def cmd_program():
    """The regular show: Part 1 (facts), then Part 2 (the debate), then on the editions listed in
    "culture_editions" Part 3 (culture wars), each published when ready."""
    cfg = load_config()
    # Stop before paying for X research if there aren't enough voice characters for both parts.
    code, sub = (0, {}) if cfg["voice"].get("engine") == "grok" else \
        try_get(ELEVEN + "/v1/user/subscription", {"xi-api-key": need_key("ELEVENLABS_API_KEY")})
    if code == 200:
        left = sub.get("character_limit", 0) - sub.get("character_count", 0)
        needed = (cfg["target_minutes"] + cfg.get("debate_minutes", 8)) * cfg["words_per_minute"] * 7
        if left < needed:
            backup = cfg.get("backup_voice")
            if not backup:
                print("Skipping: ElevenLabs has %d characters left, about %d needed." % (left, needed))
                sys.exit(3)  # the Spark job treats 3 as "don't retry"
            print("ElevenLabs has %d characters left, about %d needed; using the backup voice (%s)."
                  % (left, needed, backup.get("voice_name", backup["voice_id"])), flush=True)
            cfg["voice"] = backup
    now = dt.datetime.now()  # all parts share one date and am/pm label
    rankings = ["important", "debate"]
    if ("am" if now.hour < 12 else "pm") in cfg.get("culture_editions", []):
        rankings.append("culture")
    for ranking in rankings:
        # A re-run after a failure reuses whatever an earlier attempt already finished.
        base = os.path.join(EPISODES, "xradio-%s-%s-%s" % (now.date().isoformat(), "am" if now.hour < 12 else "pm", ranking))
        if os.path.exists(base + ".md") and os.path.exists(base + ".mp3"):
            print("Reusing %s" % os.path.basename(base + ".mp3"), flush=True)
            md = base + ".md"
        else:
            md = cmd_episode(ranking=ranking, now=now, cfg=cfg)
        if cfg.get("transistor_show_id"):
            cmd_publish(md)
    if cfg.get("public", {}).get("repo"):
        # The public page and suggested quote posts are extras: a problem there never fails the show.
        try:
            import public
            public.cmd_publish()
            public.cmd_drafts("xradio-%s-%s" % (now.date().isoformat(), "am" if now.hour < 12 else "pm"))
        except (Exception, SystemExit) as e:  # noqa: BLE001
            print("Public page skipped (%s: %s)" % (type(e).__name__, e), flush=True)


def cmd_voice(md_path):
    """Voice an already-written script (the .md from --script-only)."""
    cfg = load_config()
    with open(md_path) as f:
        notes = f.read()
    script = notes.split("## Script", 1)[1].strip()
    base = os.path.splitext(md_path)[0]
    timeline = speak(cfg, script, base + ".mp3")
    print("Audio:  %s.mp3  (%d characters voiced)" % (base, len(script)))
    if cfg.get("slideshow") and os.path.exists(base + ".stories.json"):
        with open(base + ".stories.json") as f:
            stories = json.load(f)
        make_slideshow(base, notes.splitlines()[0].replace("# XRadio — ", "").strip(), stories, timeline)


def main():
    load_env()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
    elif args[0] == "keys":
        cmd_keys()
    elif args[0] == "voices":
        cmd_voices()
    elif args[0] == "use" and len(args) > 1:
        cmd_use(" ".join(args[1:]))
    elif args[0] == "sample":
        cmd_sample(" ".join(args[1:]) or None)
    elif args[0] == "program":
        cmd_program()
    elif args[0] == "shows":
        cmd_shows()
    elif args[0] == "publish" and len(args) > 1:
        cmd_publish(args[1])
    elif args[0] == "voice" and len(args) > 1:
        cmd_voice(args[1])
    elif args[0] == "episode":
        words = [a for a in args[1:] if not a.startswith("--")]
        if any(w not in RANKINGS for w in words):
            sys.exit("Unknown ranking %r. Choose from: %s" % (words[0], ", ".join(RANKINGS)))
        ranking = words[0] if words else None
        cmd_episode(script_only="--script-only" in args, ranking=ranking)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
