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
  python3 xradio.py program              the regular show: Parts 1, 2 (and 3 on "culture_editions"),
                                         published to Transistor and to the public pages (public.py)
  python3 xradio.py episode --script-only   write the script but skip the voice
  python3 xradio.py voice episodes/xradio-DATE.md   voice a script written earlier
  python3 xradio.py shows                list your Transistor shows (to find the show number)
  python3 xradio.py publish episodes/xradio-DATE.md  upload that episode to Transistor and publish it

Settings live in config.json, API keys in .env. Output goes to episodes/.
With "slideshow": true in config.json, each episode also gets photos from its posts and a timing file
(episodes/NAME.slides.json) for the web page in web.py.

The code: prompts.py (what Grok is asked), voice.py (text-to-speech and MP3), slides.py (photos),
transistor.py (podcast host), public.py (PartyLine pages), web.py (the car page), common.py (shared).
Uses only the Python standard library, plus ffmpeg for still frames from video posts (skipped without it).
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys

import aligned
import carpage
import prompts
import public
import slides
import transistor
import voice
from common import (EPISODES, STORY_RE, XAI, day_part, edition_id, env_candidates, episode_base, grok,
                    load_config, load_env, parse_json_block, program_parts, save_config, split_episode,
                    try_get, write_json)
from prompts import RANKINGS

# Approximate prices, used only for the cost line printed after each run.
PRICE_PER_POST = 5.0 / 1000
PRICE_PER_PROFILE = 10.0 / 1000

# How Parts 2 and 3 differ from Part 1 (and from the one-off editions, which are made like Part 1):
# they search all of X for arguments instead of trusted accounts for news, and leave out what came before.
OPINION_PARTS = {
    "debate": {"prompt": prompts.DEBATE_PROMPT, "segments": "debate_segments", "minutes": ("debate_minutes", 8),
               "doing": "the debate", "needs": "important", "also_after": ()},
    # Culture Wars also searches the web, for the side of a lopsided fight that is quiet on X.
    "culture": {"prompt": prompts.CULTURE_PROMPT, "segments": "culture_segments", "minutes": ("culture_minutes", 10),
                "doing": "culture wars", "needs": "important", "also_after": ("debate",), "web": True,
                "voice": "culture_voice"},
}


def part_minutes(cfg, ranking):
    key, default = OPINION_PARTS[ranking]["minutes"] if ranking in OPINION_PARTS else ("target_minutes", 15)
    return cfg.get(key, default)


def voice_for(cfg, ranking):
    """The voice settings for one part: Part 3 has its own voice ("culture_voice")."""
    own = OPINION_PARTS.get(ranking, {}).get("voice")
    return (own and cfg.get(own)) or cfg["voice"]


# ---------- the script ----------

def renumber_stories(script, first, count):
    """A segment numbers its stories 1, 2, 3...; the show numbers them all in order (first + n).
    Markers outside the segment's own list are dropped; a script with none gets one for its first story."""
    def swap(m):
        n = int(m.group(1))
        return "[[STORY %d]]" % (first + n) if 1 <= n <= count else ""
    if count and not STORY_RE.search(script):
        script = "[[STORY 1]]\n" + script
    return STORY_RE.sub(swap, script)


def clean_markers(script, count):
    """The editor sometimes repeats a story marker or invents one: keep only the first marker for each of
    stories 1..count, so every story has one place in the audio."""
    seen = set()

    def keep(m):
        n = int(m.group(1))
        if 1 <= n <= count and n not in seen:
            seen.add(n)
            return m.group(0)
        return ""
    return STORY_RE.sub(keep, script)


def lines(items):
    return "\n".join("- " + h for h in items)


def segment_request(cfg, seg, ranking, from_date, to_date, words, avoid, earlier):
    """The prompt and search tools for one segment's research."""
    if ranking in OPINION_PARTS:
        spec = OPINION_PARTS[ranking]
        print("Researching %s: %s ..." % (spec["doing"], seg["title"]), flush=True)
        # Opinions come from everyone, so these search beyond the trusted accounts.
        tools = [{"type": "x_search", "from_date": from_date, "to_date": to_date}]
        if spec.get("web"):
            tools.append({"type": "web_search"})
        prompt = spec["prompt"].format(
            show=cfg["show_name"], title=seg["title"], focus=seg["focus"], recap=lines(avoid) or "- (none)",
            from_date=from_date, words=words, credibility=prompts.CREDIBILITY, style=prompts.STYLE,
            marks=prompts.STORY_MARKS) + prompts.SEARCH_BUDGET.format(n=cfg.get("max_turns") or 3)
        return prompt, tools
    seg_ranking = seg.get("ranking") or ranking
    print("Researching: %s (%s) ..." % (seg["title"], seg_ranking), flush=True)
    handles, leads = seg["handles"][:20], ""
    if seg.get("leads") == "aligned":
        picks = aligned.recent(24)[:10]
        if picks:
            print("  with %d Aligned News leads" % len(picks), flush=True)
            leads = prompts.INDEX_LEADS % aligned.listing(picks)
            # Let the search read the lead posts too (X search takes at most 20 accounts).
            extra = [i["handle"] for i in picks if i["handle"] and i["handle"].lower() not in {h.lower() for h in handles}]
            handles = (handles + list(dict.fromkeys(extra)))[:20]
    tools = [{"type": "x_search", "allowed_x_handles": handles, "from_date": from_date, "to_date": to_date}]
    before = (earlier or {}).get(seg["title"])
    prompt = prompts.SEGMENT_PROMPT.format(
        show=cfg["show_name"], title=seg["title"], focus=seg["focus"], pick=RANKINGS[seg_ranking]["pick"],
        credibility=prompts.CREDIBILITY, style=prompts.STYLE, from_date=from_date, words=words,
        marks=prompts.STORY_MARKS, earlier=(prompts.EARLIER_NOTE % lines(before) if before else "") + leads)
    return prompt + prompts.SEARCH_BUDGET.format(n=cfg.get("max_turns") or 3), tools


def build_script(cfg, now, ranking, recap=None, earlier=None):
    """recap: for Parts 2 and 3, {segment title: [headlines of the earlier parts]}.
    earlier: for an afternoon show, {segment title: [this morning's headlines]}.
    Returns the script, the sources notes, posts read, cost, and every story in show order
    (story n of the show, as marked [[STORY n]] in the script, is stories[n - 1])."""
    today = now.date()
    # X search dates are UTC days. The 7 AM show looks back to yesterday (about 31 hours); the 4 PM show only
    # needs today (since 6 PM Central last night), because the morning show already covered the night before.
    from_date = (today - dt.timedelta(days=0 if now.hour >= 12 else 1)).isoformat()
    to_date = (today + dt.timedelta(days=1)).isoformat()
    minutes = part_minutes(cfg, ranking)
    spec = OPINION_PARTS.get(ranking)
    # Parts 2 and 3 have their own segments (controversy, not hard news); older configs reuse Part 1's.
    segments = (cfg.get(spec["segments"]) if spec else None) or cfg["segments"]
    # Segments get the whole show's length between them, less a little for the opening and transitions.
    scale = minutes * cfg["words_per_minute"] * 0.95 / sum(seg["words"] for seg in segments)
    # Parts 2 and 3 avoid everything the earlier parts reported, whatever segment it was in, and every
    # topic an earlier segment of the same part used.
    avoid = [h for hs in (recap or {}).values() for h in hs]
    parts, notes, stories = [], [], []
    posts = profiles = 0
    for seg in segments:
        prompt, tools = segment_request(cfg, seg, ranking, from_date, to_date, int(seg["words"] * scale), avoid, earlier)
        text, urls, usage = grok(cfg, prompt, tools)
        posts += usage.get("x_posts_fetched", 0)
        profiles += usage.get("x_users_fetched", 0)
        data = parse_json_block(text) or {"script": text, "stories": []}
        seg_stories = [st for st in data.get("stories") or [] if isinstance(st, dict)]
        if not seg_stories and data.get("script"):
            # The researcher wrote the segment but left out its story list: keep it as one story, with the
            # posts it cited, so the slideshow and public page still have its pictures and posts.
            cited = [u for u in dict.fromkeys(urls) if slides.POST_ID_RE.search(u)]
            seg_stories = [dict(story_from_script(cfg, data["script"], seg["title"], cited), sources=[])]
        parts.append((seg["title"], renumber_stories(str(data.get("script", "")).strip(), len(stories), len(seg_stories))))
        stories += [dict(st, segment=seg["title"]) for st in seg_stories]
        avoid += [st["headline"] for st in seg_stories if st.get("headline")]
        notes.append((seg["title"], seg_stories, urls))

    print("Assembling the show ...", flush=True)
    extra = prompts.ASSEMBLE_EXTRA.get(ranking, "")
    if ranking == "important" and "debate" not in program_parts(cfg, now):
        extra = prompts.LAST_PART  # no Part 2 this edition
    if ranking == "debate" and "culture" in program_parts(cfg, now):
        extra += prompts.CULTURE_NEXT
    assemble = prompts.ASSEMBLE_PROMPT.format(
        show=cfg["show_name"], edition=RANKINGS[ranking]["label"], part=day_part(now), extra=extra,
        today=today.strftime("%A, %B %-d, %Y"), words=minutes * cfg["words_per_minute"],
        segments="\n\n".join("[%s]\n%s" % (t, s) for t, s in parts), style=prompts.STYLE)
    script, _, _ = grok(cfg, assemble)
    script = keep_story_markers(cfg, assemble, clean_markers(script, len(stories)), parts, len(stories))
    cost = posts * PRICE_PER_POST + profiles * PRICE_PER_PROFILE
    return script, notes, posts, cost, stories


def markers_lost(script, count):
    """True when the joined show kept fewer than half its [[STORY n]] lines. The editor may trim a story or
    two, but on Dec 6, 2026 a cheaper model turned every marker into [[BREAK]], so the slideshow saw one story."""
    return count > 1 and len(set(STORY_RE.findall(script))) < (count + 1) // 2


def keep_story_markers(cfg, assemble, script, parts, count):
    """If joining lost the story markers, join again on "grok_model"; if that loses them too, join the
    segments as written (no opening or close, but every story keeps its marker)."""
    if not markers_lost(script, count):
        return script
    print("The joined show lost its story markers; joining again with %s ..." % cfg["grok_model"], flush=True)
    try:
        again, _, _ = grok(dict(cfg, writing_model=cfg["grok_model"]), assemble)
        again = clean_markers(again, count)
        if not markers_lost(again, count):
            return again
    except Exception as e:  # noqa: BLE001 - the segments themselves are fine
        print("Joining again failed (%s)" % e, flush=True)
    print("Still no markers: using the segments as written", flush=True)
    return clean_markers("\n\n[[BREAK]]\n\n".join(s for _, s in parts), count)


def write_notes(path, heading, notes, script):
    out = ["# XRadio — %s" % heading, "", "## Sources", ""]
    for title, stories, urls in notes:
        out.append("### " + title)
        for s in stories:
            out.append("- **%s** [%s] — %s" % (s.get("headline", ""), s.get("credibility", "?"),
                                               "; ".join(map(str, s.get("sources") or []))))
            if s.get("check"):
                out.append("  - Check: " + s["check"])
        out += ["  - " + u for u in dict.fromkeys(urls)]
        out.append("")
    out += ["## Script", "", script, ""]
    with open(path, "w") as f:
        f.write("\n".join(out))


def read_notes(md_path):
    """(heading, script) of an episode's sources page."""
    with open(md_path) as f:
        notes = f.read()
    heading = notes.splitlines()[0].replace("# XRadio — ", "").strip()
    return heading, notes.split("## Script", 1)[1].strip()


def read_recap(md_path):
    """An episode's headlines by segment, read back from its sources page."""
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


# ---------- commands ----------

def voice_episode(cfg, base, ranking, heading, script, stories):
    """Voice a finished script into base.mp3, then make its slideshow."""
    timeline = voice.speak(voice_for(cfg, ranking), script, base + ".mp3")
    print("Audio:  %s.mp3  (%d characters voiced)" % (base, len(script)))
    if cfg.get("slideshow"):
        slides.make_slideshow(base, heading, stories, timeline)


def cmd_episode(script_only=False, ranking=None, now=None, cfg=None):
    """Build one episode; returns the path of its sources page (.md)."""
    cfg = cfg or load_config()
    ranking = ranking or cfg.get("ranking", "important")
    if ranking not in RANKINGS:
        sys.exit("Unknown ranking %r. Choose from: %s" % (ranking, ", ".join(RANKINGS)))
    now = now or dt.datetime.now()
    os.makedirs(EPISODES, exist_ok=True)
    base = episode_base(now, ranking)
    recap = earlier = None
    spec = OPINION_PARTS.get(ranking)
    if spec:
        first = episode_base(now, spec["needs"]) + ".md"
        if not os.path.exists(first):
            sys.exit("%s follows Part 1. Build it first: python3 xradio.py episode important" % RANKINGS[ranking]["label"])
        recap = read_recap(first)
        for after in spec["also_after"]:
            if os.path.exists(episode_base(now, after) + ".md"):
                recap.update({"%s: %s" % (RANKINGS[after]["label"].split(":")[0], k): v
                              for k, v in read_recap(episode_base(now, after) + ".md").items()})
    elif now.hour >= 12:
        morning = episode_base(now.replace(hour=7), "important") + ".md"
        if os.path.exists(morning):
            earlier = read_recap(morning)
    print("Building the %s %s ..." % (day_part(now), RANKINGS[ranking]["label"]), flush=True)
    script, notes, posts, cost, stories = build_script(cfg, now, ranking, recap, earlier)
    heading = "%s, %s" % (RANKINGS[ranking]["label"], now.strftime("%A, %B %-d, %Y, %-I:%M %p"))
    write_notes(base + ".md", heading, notes, script)
    write_json(base + ".stories.json", stories)  # each story's posts, for the slideshow
    words = len(script.split())
    print("Script: %s.md  (%d words, about %.0f minutes)" % (base, words, words / cfg["words_per_minute"]))
    print("X posts read: %d  (about $%.2f for X search, plus Grok tokens)" % (posts, cost))
    if not script_only:
        voice_episode(cfg, base, ranking, heading, script, stories)
    return base + ".md"


def cmd_voice(md_path, cfg=None):
    """Voice an already-written script (the .md from --script-only, or from a run that stopped)."""
    cfg = cfg or load_config()
    base = os.path.splitext(md_path)[0]
    heading, script = read_notes(md_path)
    stories = []
    if os.path.exists(base + ".stories.json"):
        with open(base + ".stories.json") as f:
            stories = json.load(f)
    ranking = (split_episode(os.path.basename(base)) or ("",) * 4)[3]
    voice_episode(cfg, base, ranking, heading, script, stories)


def cmd_program():
    """The regular show: Part 1 (facts), then Part 2 (the debate), then on the editions listed in
    "culture_editions" Part 3 (culture wars), each published when ready."""
    cfg = load_config()
    now = dt.datetime.now()  # all parts share one date and am/pm label
    rankings = program_parts(cfg, now)
    # Stop before paying for X research if there aren't enough ElevenLabs characters for the parts
    # still to be voiced with it.
    todo = [r for r in rankings if not os.path.exists(episode_base(now, r) + ".mp3")]
    eleven = [r for r in todo if not voice.is_grok(voice_for(cfg, r))]
    left = voice.eleven_characters_left() if eleven else None
    if left is not None:
        needed = sum(part_minutes(cfg, r) for r in eleven) * cfg["words_per_minute"] * 7
        if left < needed:
            backup = cfg.get("backup_voice")
            if not backup:
                print("Skipping: ElevenLabs has %d characters left, about %d needed." % (left, needed))
                sys.exit(3)  # the Spark job treats 3 as "don't retry"
            print("ElevenLabs has %d characters left, about %d needed; using the backup voice (%s)."
                  % (left, needed, backup.get("voice_name", backup["voice_id"])), flush=True)
            cfg["voice"] = backup
    for ranking in rankings:
        # A re-run after a failure reuses whatever an earlier attempt already finished.
        base = episode_base(now, ranking)
        md = base + ".md"
        if os.path.exists(md) and os.path.exists(base + ".mp3"):
            print("Reusing %s" % os.path.basename(base + ".mp3"), flush=True)
        elif os.path.exists(md):
            print("Voicing the script an earlier attempt wrote: %s" % os.path.basename(md), flush=True)
            cmd_voice(md, cfg)
        else:
            cmd_episode(ranking=ranking, now=now, cfg=cfg)
        if cfg.get("transistor_show_id"):
            transistor.cmd_publish(cfg, md)
    if cfg.get("public", {}).get("repo"):
        # The public page and suggested quote posts are extras: a problem there never fails the show.
        try:
            public.cmd_publish()
            public.cmd_drafts(edition_id(now))
        except (Exception, SystemExit) as e:  # noqa: BLE001
            print("Public page skipped (%s: %s)" % (type(e).__name__, e), flush=True)
    if cfg.get("carpage", {}).get("repo"):
        try:
            carpage.cmd_publish()
        except (Exception, SystemExit) as e:  # noqa: BLE001
            print("Public car page skipped (%s: %s)" % (type(e).__name__, e), flush=True)


def story_from_script(cfg, script, title, cited=()):
    """Headline, rating, check line and posts for a segment Grok returned without its story list. Without
    them the slideshow showed the segment title ("The main event") and later segments couldn't avoid its
    topic. cited: every post the search touched, some on other topics; Grok keeps the ones on this story."""
    cited = list(cited)[:40]
    listing = "\n".join(("%d. %s %s" % (i, u, slides.post_summary(u))).strip()
                         for i, u in enumerate(cited, 1)) or "(none)"
    try:
        text, _, _ = grok(cfg, prompts.STORY_FROM_SCRIPT.format(script=script[:12000], posts=listing))
        data = parse_json_block(text) or {}
    except Exception as e:  # noqa: BLE001 - the segment itself is fine; only its label is missing
        print("Couldn't name the segment's story (%s); using its title" % e, flush=True)
        data = {}
    picked = [cited[n - 1] for n in data.get("posts") or [] if isinstance(n, int) and 1 <= n <= len(cited)]
    return {"headline": str(data.get("headline") or title), "credibility": str(data.get("credibility") or ""),
            "check": str(data.get("check") or ""), "posts": (picked or cited)[:slides.MAX_SLIDES]}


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
        code, info = try_get(XAI + "/api-key", auth)
        if code != 200:
            print("  %-16s %s  NOT WORKING: %s" % (name, tail, info.get("error") or info.get("code") or code))
            continue
        problems = [k for k in ("api_key_blocked", "api_key_disabled", "team_blocked") if info.get(k)]
        _, models = try_get(XAI + "/models", auth)
        ids = [m.get("id") for m in models.get("data", [])]
        wanted = list(dict.fromkeys(m for m in (cfg["grok_model"], cfg.get("research_model"), cfg.get("writing_model")) if m))
        missing = [m for m in wanted if m not in ids]
        print("  %-16s %s  works. Name: %s. %s %s" % (
            name, tail, info.get("name") or "(unnamed)",
            ("PROBLEM: " + ", ".join(problems) + ".") if problems else "Not blocked.",
            ("Can use %s." % ", ".join(wanted)) if not missing
            else "Cannot use %s (has: %s)." % (", ".join(missing), ", ".join(i for i in ids if i.startswith("grok"))[:200])))

    print("\nElevenLabs keys")
    for name, key in eleven:
        tail = "..." + key[-4:]
        code, info = try_get(voice.ELEVEN + "/v1/user/subscription", {"xi-api-key": key})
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
    voices = sorted(voice.list_voices(), key=lambda v: (v.get("category", ""), v["name"]))
    for v in voices:
        labels = ", ".join("%s" % val for val in (v.get("labels") or {}).values() if val)
        print("%-28s %-12s %s" % (v["name"], v.get("category", ""), labels))
    print("\n%d voices. Pick one with: python3 xradio.py use \"Voice Name\"" % len(voices))
    print("To add more, browse the Voice Library at elevenlabs.io and add voices to your account.")


def chosen_voice(cfg, name):
    v = voice.find_voice(name)
    return dict(cfg["voice"], voice_id=v["voice_id"], voice_name=v["name"], engine=v.get("engine", "elevenlabs"))


def cmd_use(name):
    cfg = load_config()
    cfg["voice"] = chosen_voice(cfg, name)
    save_config(cfg)
    print("XRadio will now use: %s" % cfg["voice"]["voice_name"])


def cmd_sample(name=None):
    cfg = load_config()
    v = chosen_voice(cfg, name) if name else cfg["voice"]
    os.makedirs(EPISODES, exist_ok=True)
    who = v.get("voice_name") or "this voice"
    out = os.path.join(EPISODES, "sample-%s.mp3" % re.sub(r"\W+", "-", who).strip("-").lower())
    voice.speak(v, "Good morning %s. This is %s, and you're listening to %s. Here's what's happening today."
                % (cfg["listener_name"], who, cfg["show_name"]), out)
    print("Saved " + out)
    if shutil.which("open"):  # macOS: play it
        subprocess.run(["open", out])


def main():
    load_env()
    args = sys.argv[1:]
    cmd = args[0] if args else "help"
    if cmd == "keys":
        cmd_keys()
    elif cmd == "voices":
        cmd_voices()
    elif cmd == "use" and len(args) > 1:
        cmd_use(" ".join(args[1:]))
    elif cmd == "sample":
        cmd_sample(" ".join(args[1:]) or None)
    elif cmd == "program":
        cmd_program()
    elif cmd == "shows":
        transistor.cmd_shows()
    elif cmd == "publish" and len(args) > 1:
        transistor.cmd_publish(load_config(), args[1])
    elif cmd == "voice" and len(args) > 1:
        cmd_voice(args[1])
    elif cmd == "episode":
        words = [a for a in args[1:] if not a.startswith("--")]
        bad = [w for w in words if w not in RANKINGS]
        if bad or len(words) > 1:
            sys.exit("Unknown ranking %r. Choose one of: %s" % ((bad or words)[0], ", ".join(RANKINGS)))
        cmd_episode(script_only="--script-only" in args, ranking=words[0] if words else None)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
