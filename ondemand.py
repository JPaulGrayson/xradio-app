#!/usr/bin/env python3
"""XRadio on demand: short shows made when Paul asks for one from the car page (web.py).

  python3 ondemand.py topic TOPIC_ID      a show on one of the topics in config.json "ondemand" "topics",
                                          its stories ranked by how many of the topic's experts post about them
  python3 ondemand.py ask "any topic"     a show on a topic typed in (all of X; experts if it names a topic)
  python3 ondemand.py deeper SHOW_ID N    a deep dive on story N of an earlier show
  python3 ondemand.py status              today's on-demand spending and the jobs on record

Experts: each topic has a list of X accounts (people and organizations who know the field). They are
searched up to 20 at a time (X search's limit); a story's rank is the number of different experts posting
about it, the way Aligned News ranks AI stories.

Spending: every show's X search cost (plus a flat allowance for Grok's writing and voice) is added to
episodes/ondemand-spend.json; a new show is refused once today's total reaches "daily_limit_usd".
Shows are saved as episodes/xradio-DATE-od-tHHMMSS.* and appear in the page's "On demand" list.
"""
import concurrent.futures
import datetime as dt
import fcntl
import json
import os
import re
import sys
import time

# Paul's time, for show titles and the daily limit (the Spark's clock is UTC; the web page imports this too).
if not os.environ.get("TZ"):
    os.environ["TZ"] = "America/Chicago"
    time.tzset()

import aligned
import prompts
import slides
import voice
from common import EPISODES, STORY_RE, grok, load_config, load_env, parse_json_block, write_json

PRICE_PER_POST = 5.0 / 1000
PRICE_PER_PROFILE = 10.0 / 1000
EXTRA_PER_SHOW = 0.30   # Grok's writing tokens and the voice, roughly
HANDLES_PER_SEARCH = 20  # X search's limit for allowed_x_handles
SPEND = os.path.join(EPISODES, "ondemand-spend.json")
JOBS = os.path.join(EPISODES, "ondemand-jobs.json")
LOCK = os.path.join(EPISODES, "ondemand.lock")

DEFAULTS = {"daily_limit_usd": 5.0, "max_per_day": 12, "minutes": 7, "deeper_minutes": 5, "topics": []}


def settings(cfg):
    return dict(DEFAULTS, **(cfg.get("ondemand") or {}))


# ---------- spending and jobs ----------

def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def today_key():
    return dt.date.today().isoformat()


def spent_today():
    day = read_json(SPEND, {}).get(today_key(), {})
    return float(day.get("usd", 0)), int(day.get("shows", 0))


def add_spend(usd):
    data = read_json(SPEND, {})
    day = data.setdefault(today_key(), {"usd": 0, "shows": 0})
    day["usd"] = round(day["usd"] + usd, 2)
    day["shows"] += 1
    for k in sorted(data)[:-30]:  # a month of history is plenty
        del data[k]
    write_json(SPEND, data)


def can_start(cfg):
    """None if a new show may start now, else the reason it can't (for the page)."""
    s = settings(cfg)
    usd, shows = spent_today()
    if usd >= s["daily_limit_usd"]:
        return "Today's on-demand limit ($%.2f) is used up. More tomorrow." % s["daily_limit_usd"]
    if shows >= s["max_per_day"]:
        return "That's %d on-demand shows today, the daily most. More tomorrow." % shows
    if any(j["state"] == "making" and not stale(j) for j in read_json(JOBS, [])):
        return "A show is already being made. It will be ready in a few minutes."
    return None


def stale(job):
    """A job that has been "making" for over 20 minutes died without saying so."""
    try:
        return (dt.datetime.now() - dt.datetime.fromisoformat(job["started"])).total_seconds() > 1200
    except (KeyError, ValueError):
        return True


def record_job(job_id, **fields):
    jobs = read_json(JOBS, [])
    for j in jobs:
        if j["id"] == job_id:
            j.update(fields)
            break
    else:
        jobs.append(dict(fields, id=job_id))
    write_json(JOBS, jobs[-20:])


def recent_jobs(hours=12):
    cutoff = dt.datetime.now() - dt.timedelta(hours=hours)
    out = []
    for j in read_json(JOBS, []):
        try:
            if dt.datetime.fromisoformat(j["started"]) < cutoff:
                continue
        except (KeyError, ValueError):
            continue
        if j["state"] == "making" and stale(j):
            j = dict(j, state="failed", error="It stopped without finishing.")
        out.append(j)
    return out


# ---------- experts ----------

def topic_by_id(cfg, topic_id):
    return next((t for t in settings(cfg)["topics"] if t["id"] == topic_id), None)


def match_topic(cfg, text):
    """The preset topic a typed request names (by its id or title), if any."""
    low = text.lower()
    for t in settings(cfg)["topics"]:
        # An index topic ("Aligned News AI") matches only by its id: "news" would match everything.
        words = [t["id"]] + ([] if t.get("index") else re.findall(r"[a-z]{4,}", t["title"].lower()))
        if any(re.search(r"\b%s\b" % re.escape(w), low) for w in words):
            return t
    return None


def chunks(items, size):
    return [items[i:i + size] for i in range(0, len(items), size)]


def scan_experts(cfg, topic, focus, from_date, to_date, usage):
    """Each group of up to 20 experts: what they posted about. Returns candidate stories with the experts
    (handles) behind each and their post URLs."""
    found = []
    groups = chunks(list(dict.fromkeys(topic["experts"])), HANDLES_PER_SEARCH)
    print("Scanning %d experts in %d groups ..." % (sum(map(len, groups)), len(groups)), flush=True)

    def scan(group):
        tools = [{"type": "x_search", "allowed_x_handles": group, "from_date": from_date, "to_date": to_date}]
        return grok(cfg, prompts.EXPERT_SCAN.format(topic=topic["title"], focus=focus, from_date=from_date), tools)
    with concurrent.futures.ThreadPoolExecutor(len(groups)) as pool:
        replies = list(pool.map(scan, groups))
    for group, (text, _, use) in zip(groups, replies):
        tally(usage, use)
        data = parse_json_block(text) or {}
        for st in data.get("stories") or []:
            if isinstance(st, dict) and st.get("headline"):
                experts = [h.lstrip("@") for h in st.get("experts") or [] if isinstance(h, str)]
                found.append({"headline": str(st["headline"]), "summary": str(st.get("summary", "")),
                              "experts": [h for h in experts if h.lower() in {g.lower() for g in group}] or experts,
                              "posts": [p for p in st.get("posts") or [] if isinstance(p, str)][:6]})
    return found


def rank_stories(cfg, found, count, usage):
    """Merge the same story found by different groups and rank by how many experts posted about it."""
    if not found:
        return []
    listing = "\n".join("%d. %s | %s | experts: %s" % (i, f["headline"], f["summary"], ", ".join(f["experts"]))
                        for i, f in enumerate(found, 1))
    text, _, use = grok(cfg, prompts.EXPERT_MERGE.format(stories=listing))
    tally(usage, use)
    data = parse_json_block(text) or {}
    ranked = []
    for group in data.get("groups") or []:
        idx = [n for n in group.get("items") or [] if isinstance(n, int) and 1 <= n <= len(found)]
        if not idx:
            continue
        experts = list(dict.fromkeys(h.lower() for n in idx for h in found[n - 1]["experts"]))
        posts = list(dict.fromkeys(p for n in idx for p in found[n - 1]["posts"]))
        ranked.append({"headline": str(group.get("headline") or found[idx[0] - 1]["headline"]),
                       "summary": found[idx[0] - 1]["summary"], "experts": experts, "posts": posts[:8]})
    if not ranked:  # the merge failed: every story stands alone
        ranked = [dict(f, experts=[h.lower() for h in f["experts"]]) for f in found]
    ranked.sort(key=lambda r: len(r["experts"]), reverse=True)
    return ranked[:count]


def tally(usage, use):
    usage["posts"] += use.get("x_posts_fetched", 0)
    usage["profiles"] += use.get("x_users_fetched", 0)


# ---------- building ----------

def new_base(now):
    return os.path.join(EPISODES, "xradio-%s-od-t%s" % (now.date().isoformat(), now.strftime("%H%M%S")))


def write_story_list(cfg, prompt, tools, usage):
    """One Grok call that researches and writes: returns (script, stories)."""
    text, urls, use = grok(cfg, prompt, tools)
    tally(usage, use)
    data = parse_json_block(text) or {"script": text, "stories": []}
    stories = [st for st in data.get("stories") or [] if isinstance(st, dict)]
    script = str(data.get("script", "")).strip()
    if len(stories) > 1 and len(set(STORY_RE.findall(script))) < len(stories):
        script = add_markers(cfg, script, stories) or script
    if not stories:
        cited = [u for u in dict.fromkeys(urls) if slides.POST_ID_RE.search(u)]
        stories = [{"headline": "", "credibility": "", "posts": cited[:slides.MAX_SLIDES]}]
        if not STORY_RE.search(script):
            script = "[[STORY 1]]\n" + script
    # Keep the first marker for each story only, as the regular show does.
    seen = set()

    def keep(m):
        n = int(m.group(1))
        if 1 <= n <= len(stories) and n not in seen:
            seen.add(n)
            return m.group(0)
        return ""
    return STORY_RE.sub(keep, script), stories


def add_markers(cfg, script, stories):
    """The writer left out the [[STORY n]] lines: ask Grok (no search, cheap) to put them in, so the show
    gets its story list and photos. None if that fails or changes the words."""
    heads = "\n".join("%d. %s" % (i, st.get("headline", "")) for i, st in enumerate(stories, 1))
    try:
        text, _, _ = grok(cfg, prompts.ADD_MARKERS.format(stories=heads, script=STORY_RE.sub("", script)))
    except (Exception, SystemExit) as e:  # noqa: BLE001 - the show still works without markers
        print("Couldn't add story markers (%s)" % e, flush=True)
        return None
    words = lambda t: re.sub(r"\W+", "", STORY_RE.sub("", t)).lower()
    if not STORY_RE.search(text) or abs(len(words(text)) - len(words(script))) > 0.03 * len(words(script)):
        print("Story markers not added (the reply changed the script)", flush=True)
        return None
    return text.strip()


def finish(cfg, base, heading, script, stories, usage, segment):
    if not script.strip():
        raise RuntimeError("Grok wrote no script.")
    for st in stories:
        st.setdefault("segment", segment)
        st["headline"] = st.get("headline") or heading.split(",")[0]
    with open(base + ".md", "w") as f:
        f.write("# XRadio — %s\n\n## Script\n\n%s\n" % (heading, script))
    write_json(base + ".stories.json", stories)
    words = len(script.split())
    print("Script: %s.md  (%d words, about %.0f minutes)" % (base, words, words / cfg["words_per_minute"]), flush=True)
    timeline = voice.speak(cfg["voice"], script, base + ".mp3")
    print("Audio:  %s.mp3  (%d characters voiced)" % (base, len(script)), flush=True)
    slides.make_slideshow(base, heading, stories, timeline)
    cost = usage["posts"] * PRICE_PER_POST + usage["profiles"] * PRICE_PER_PROFILE + EXTRA_PER_SHOW
    print("X posts read: %d  (about $%.2f with writing and voice)" % (usage["posts"], cost), flush=True)
    return cost


def when_words(now):
    return now.strftime("%A, %B %-d, %Y, %-I:%M %p")


def build_topic(cfg, topic=None, asked=None, now=None):
    """A short show on a preset topic (ranked by its experts) or a typed one (all of X)."""
    s = settings(cfg)
    now = now or dt.datetime.now()
    usage = {"posts": 0, "profiles": 0}
    title = topic["title"] if topic else asked.strip()[:80]
    focus = (asked.strip() if asked else "") or (topic or {}).get("focus") or title
    from_date = (now.date() - dt.timedelta(days=(topic or {}).get("days", 2))).isoformat()
    to_date = (now.date() + dt.timedelta(days=1)).isoformat()
    words = int(s["minutes"] * cfg["words_per_minute"])
    base = new_base(now)
    if topic and topic.get("index") == "aligned":
        picks = aligned.recent(24 * topic.get("days", 3), now=now)[:25]
        if not picks:
            raise RuntimeError("The Aligned News feed has no recent stories (or couldn't be reached).")
        prompt = prompts.INDEX_WRITE.format(show=cfg["show_name"], title=title, when=when_words(now),
                                            stories=aligned.listing(picks), count=min(s.get("stories", 5), len(picks)),
                                            words=words, credibility=prompts.CREDIBILITY, style=prompts.STYLE,
                                            marks=prompts.STORY_MARKS)
        tools = [{"type": "x_search", "from_date": from_date, "to_date": to_date}]
        print("Writing from %d Aligned News stories ..." % len(picks), flush=True)
        script, stories = write_story_list(cfg, prompt, tools, usage)
        for st in stories:
            st["segment"] = "Aligned News"
    elif topic and topic.get("experts"):
        ranked = rank_stories(cfg, scan_experts(cfg, topic, focus, from_date, to_date, usage), s.get("stories", 5), usage)
        if not ranked:
            raise RuntimeError("The experts haven't posted about this lately.")
        listing = "\n".join("%d. %s (%d experts: %s)\n   %s\n   posts: %s" % (
            i, r["headline"], len(r["experts"]), ", ".join("@" + h for h in r["experts"][:8]), r["summary"],
            " ".join(r["posts"][:4])) for i, r in enumerate(ranked, 1))
        prompt = prompts.EXPERT_WRITE.format(show=cfg["show_name"], title=title, when=when_words(now), stories=listing,
                                             words=words, credibility=prompts.CREDIBILITY, style=prompts.STYLE,
                                             marks=prompts.STORY_MARKS)
        tools = [{"type": "x_search", "from_date": from_date, "to_date": to_date}]
        print("Writing %d stories ranked by experts ..." % len(ranked), flush=True)
        script, stories = write_story_list(cfg, prompt, tools, usage)
        for st, r in zip(stories, ranked):
            st["experts"] = len(r["experts"])
        segment = lambda st: "%d experts" % st["experts"] if st.get("experts", 0) > 1 else title
        for st in stories:
            st["segment"] = segment(st)
    else:
        prompt = prompts.ASK_PROMPT.format(show=cfg["show_name"], topic=focus, when=when_words(now), from_date=from_date,
                                           words=words, credibility=prompts.CREDIBILITY, style=prompts.STYLE,
                                           marks=prompts.STORY_MARKS)
        tools = [{"type": "x_search", "from_date": from_date, "to_date": to_date}, {"type": "web_search"}]
        print("Researching: %s ..." % focus, flush=True)
        script, stories = write_story_list(cfg, prompt, tools, usage)
    heading = "%s, %s" % (title, when_words(now))
    return base, finish(cfg, base, heading, script, stories, usage, title)


def build_deeper(cfg, show_id, n, now=None):
    """A deep dive on story n of an earlier show."""
    s = settings(cfg)
    now = now or dt.datetime.now()
    if not re.fullmatch(r"[a-z0-9-]+", show_id):
        raise RuntimeError("Unknown show.")
    shown = read_json(os.path.join(EPISODES, show_id + ".slides.json"), {})
    told = read_json(os.path.join(EPISODES, show_id + ".stories.json"), [])
    entry = next((st for st in shown.get("stories", []) if st.get("n") == n), None)
    if not entry:
        raise RuntimeError("That story isn't in the show.")
    original = told[n - 1] if 1 <= n <= len(told) else {}
    usage = {"posts": 0, "profiles": 0}
    from_date = (now.date() - dt.timedelta(days=7)).isoformat()
    to_date = (now.date() + dt.timedelta(days=1)).isoformat()
    prompt = prompts.DEEPER_PROMPT.format(
        show=cfg["show_name"], headline=entry["headline"], when=when_words(now),
        check=original.get("check", ""), sources="; ".join(map(str, original.get("sources") or [])),
        posts=" ".join(original.get("posts") or []), from_date=from_date,
        words=int(s["deeper_minutes"] * cfg["words_per_minute"]), credibility=prompts.CREDIBILITY,
        style=prompts.STYLE, marks=prompts.STORY_MARKS)
    tools = [{"type": "x_search", "from_date": from_date, "to_date": to_date}, {"type": "web_search"}]
    print("Going deeper: %s ..." % entry["headline"], flush=True)
    script, stories = write_story_list(cfg, prompt, tools, usage)
    base = new_base(now)
    heading = "Deeper: %s, %s" % (entry["headline"][:90], when_words(now))
    return base, finish(cfg, base, heading, script, stories, usage, "Going deeper")


def run_job(kind, args):
    """Build one show, recording it in the jobs file (for the page) and the spend ledger."""
    load_env()
    cfg = load_config()
    os.makedirs(EPISODES, exist_ok=True)
    with open(LOCK, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            sys.exit("Another on-demand show is being made.")
        job_id = os.environ.get("XRADIO_JOB") or dt.datetime.now().strftime("job%H%M%S")
        if not os.environ.get("XRADIO_JOB"):  # started by hand, not from the page
            refusal = can_start(cfg)
            if refusal:
                sys.exit(refusal)
            record_job(job_id, state="making", kind=kind, label=" ".join(args),
                       started=dt.datetime.now().isoformat(timespec="seconds"))
        try:
            if kind == "topic":
                topic = topic_by_id(cfg, args[0])
                if not topic:
                    raise RuntimeError("Unknown topic %r." % args[0])
                base, cost = build_topic(cfg, topic=topic)
            elif kind == "ask":
                base, cost = build_topic(cfg, topic=match_topic(cfg, args[0]), asked=args[0])
            else:
                base, cost = build_deeper(cfg, args[0], int(args[1]))
        except (Exception, SystemExit) as e:  # noqa: BLE001 - API errors stop with SystemExit; the page shows why
            add_spend(EXTRA_PER_SHOW)
            record_job(job_id, state="failed", error=(str(e) or type(e).__name__)[:200],
                       finished=dt.datetime.now().isoformat(timespec="seconds"))
            raise
        add_spend(cost)
        record_job(job_id, state="ready", show=os.path.basename(base), cost=round(cost, 2),
                   finished=dt.datetime.now().isoformat(timespec="seconds"))


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help", "help"):
        return print(__doc__)
    if args[0] == "status":
        usd, shows = spent_today()
        print("Today: %d on-demand shows, about $%.2f of $%.2f" % (shows, usd, settings(load_config())["daily_limit_usd"]))
        for j in recent_jobs(48):
            print(" ", j)
        return
    if args[0] in ("topic", "ask") and len(args) == 2 or args[0] == "deeper" and len(args) == 3:
        return run_job(args[0], args[1:])
    sys.exit(__doc__)


if __name__ == "__main__":
    main()
