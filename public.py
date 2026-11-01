#!/usr/bin/env python3
"""XRadio Read-Along (formerly PartyLine for X): public pages for XRadio's shows, for reading along and sharing
on X. Each story with its fact check and the original posts, plus the audio. Same address as before (/partyline).

  python3 public.py build      rebuild site/ from the episodes of the last few days that have slideshows
  python3 public.py publish    build, then upload site/ to GitHub Pages (replaces what's there)
  python3 public.py drafts ID  draft quote posts for one edition (e.g. xradio-2026-10-26-am) into episodes/

Each edition (one date and am/pm) gets one page: every part's audio, and for every story its headline,
rating, fact-check line and the original posts, embedded the way X provides for showing posts on other
sites (no copied photos). "Play this story" jumps the audio to where the story starts.
Settings: "public" in config.json. Uses only the Python standard library.
"""
import concurrent.futures
import datetime as dt
import html
import json
import os
import shutil
import subprocess
import sys

import common as c
import slides
from prompts import RANKINGS

SITE = os.path.join(c.HERE, "site")
# The publishing repository, kept between runs: Git then uploads only files GitHub doesn't have yet
# (the new shows), not the whole week's audio every time.
REPO = os.path.join(c.HERE, "site-repo.git")
PARTS = tuple((r, RANKINGS[r]["label"]) for r in c.PROGRAM)
EMBEDS_PER_STORY = 2
LOOKUPS_PER_STORY = EMBEDS_PER_STORY + 2  # a spare or two, for posts that are gone


def public_cfg(cfg):
    p = dict({"name": "XRadio Read-Along", "days": 7, "audio": True}, **cfg.get("public", {}))
    p["base_url"] = p.get("base_url", "").rstrip("/")
    return p


def extras(pub):
    """Footer links (feedback form, JPG Apps home) and the visitor counter, each only when config sets it."""
    e = html.escape
    links = []
    if pub.get("car_url"):
        links.append('<a href="%s">Car view (photo slideshow)</a>' % e(pub["car_url"]))
    if pub.get("feedback_url"):
        links.append('<a href="%s">Send feedback</a>' % e(pub["feedback_url"]))
    if pub.get("home_url"):
        links.append('<a href="%s">More from JPG Apps</a>' % e(pub["home_url"]))
    counter = ""
    if pub.get("goatcounter"):
        # GoatCounter: page views only, no cookies, so no consent banner is needed.
        counter = '<script data-goatcounter="%s" async src="https://gc.zgo.at/count.js"></script>' % e(pub["goatcounter"])
    return " · ".join(links), counter


def editions(days):
    """{edition id: {ranking: base path}} for recent episodes of the program that have slideshows."""
    found = {}
    cutoff = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    for name in os.listdir(c.EPISODES):
        if name.endswith(".slides.json"):
            base = name[:-len(".slides.json")]
            eid, day, _, ranking = c.split_episode(base) or (None, "", "", "")
            if ranking in c.PROGRAM and day >= cutoff:
                found.setdefault(eid, {})[ranking] = os.path.join(c.EPISODES, base)
    return found


def load_part(base):
    """A part's slideshow (story times) and its stories list; story n is stories[n - 1]."""
    with open(base + ".slides.json") as f:
        show = json.load(f)
    stories = []
    if os.path.exists(base + ".stories.json"):
        with open(base + ".stories.json") as f:
            stories = json.load(f)
    return show, stories


def part_stories(base):
    """[(slideshow item, story)] for each story of a part, leaving out the opening."""
    show, stories = load_part(base)
    return show, [(item, stories[item["n"] - 1] if item["n"] <= len(stories) else {})
                  for item in show["stories"] if item["n"]]


def story_posts(item, story):
    """The posts behind a story, most relevant first: the ones the researcher listed, then the photos' posts."""
    return slides.post_ids((story.get("posts") or []) + [s.get("post", "") for s in item.get("slides", [])])


def post_info(pid):
    """Author, text and date of a public post (None if it's gone or marked sensitive), from X's embed service."""
    d = slides.post_data(pid)
    user = (d or {}).get("user") or {}
    if not d or not user or d.get("possibly_sensitive"):
        return None
    return {"id": pid, "name": user.get("name", ""), "handle": user.get("screen_name", ""),
            "text": d.get("text", ""), "date": d.get("created_at", "")}


def look_up(pids):
    """Fetch many posts at once (each is then remembered for the rest of the run)."""
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        list(pool.map(slides.post_data, dict.fromkeys(pids)))


def render_embed(p):
    """X's own embed markup: widgets.js turns it into the post; without it, it still reads as a quoted post."""
    e = html.escape
    try:
        when = dt.datetime.strptime(p["date"][:10], "%Y-%m-%d").strftime("%B %-d, %Y")
    except ValueError:
        when = "View on X"
    return ('<blockquote class="twitter-tweet" data-dnt="true" data-theme="dark"><p>%s</p>&mdash; %s (@%s) '
            '<a href="https://twitter.com/%s/status/%s">%s</a></blockquote>'
            % (e(p["text"]), e(p["name"]), e(p["handle"]), e(p["handle"]), p["id"], e(when)))


def edition_title(eid):
    day, half = eid[-13:-3], eid[-2:]  # xradio-YYYY-MM-DD-am
    return "%s · %s edition" % (dt.date.fromisoformat(day).strftime("%A, %B %-d, %Y"),
                                "Morning" if half == "am" else "Afternoon")


def clock(secs):
    secs = int(secs)
    return "%d:%02d" % (secs // 60, secs % 60)


def render_story(part_no, item, story):
    e = html.escape
    anchor = "p%d-s%d" % (part_no, item["n"])
    cred = item.get("credibility", "")
    kind = ("disputed" if "disputed" in cred else "divided" if "divided" in cred else
            "single" if "single" in cred else "confirmed" if "confirmed" in cred else "")
    found = [p for p in map(post_info, story_posts(item, story)[:LOOKUPS_PER_STORY]) if p]
    embeds = "".join(render_embed(p) for p in found[:EMBEDS_PER_STORY])
    check = story.get("check", "")
    return """<article class="story" id="%s" data-part="%d" data-start="%.2f" data-end="%.2f">
<div class="meta"><span class="seg">%s</span>%s<button class="jump" data-part="%d" data-start="%.2f">&#9654; Play this story <span>%s</span></button></div>
<h3>%s</h3>%s<div class="posts">%s</div></article>""" % (
        anchor, part_no, item["start"], item["end"], e(item.get("segment", "")),
        '<span class="tag %s">%s</span>' % (kind, e(cred)) if cred else "", part_no, item["start"], clock(item["start"]),
        e(item["headline"]), '<p class="check">%s</p>' % e(check) if check else "", embeds)


def build_page(pub, eid, parts, folder):
    e = html.escape
    sections = []
    for part_no, (ranking, label) in enumerate(PARTS, 1):
        base = parts.get(ranking)
        if not base:
            continue
        _, stories = part_stories(base)
        audio = ""
        if pub["audio"]:
            name = "part%d.mp3" % part_no
            link_or_copy(base + ".mp3", os.path.join(folder, name))
            audio = '<audio id="audio%d" controls preload="none" src="%s"></audio>' % (part_no, name)
        cards = "\n".join(render_story(part_no, item, story) for item, story in stories)
        sections.append('<section class="part" id="part%d"><h2>%s</h2>%s\n%s</section>'
                        % (part_no, e(label), audio, cards))
    title = edition_title(eid)
    links, counter = extras(pub)
    with open(os.path.join(folder, "index.html"), "w") as f:
        f.write(PAGE.format(name=e(pub["name"]), title=e(title), sections="\n".join(sections),
                            links=(" · " + links) if links else "", counter=counter,
                            desc=e("Today's news and debates from X, read aloud, with the original posts.")))


def link_or_copy(src, dst):
    """The site's audio is the episodes' own files, hard-linked where the disk allows (no extra space)."""
    try:
        os.link(src, dst)
    except OSError:
        shutil.copyfile(src, dst)


def cmd_build():
    pub = public_cfg(c.load_config())
    eds = {eid: parts for eid, parts in editions(pub["days"]).items()
           if pub.get("include_tests") or not eid.startswith("test-")}
    look_up(pid for parts in eds.values() for base in parts.values()
            for item, story in part_stories(base)[1] for pid in story_posts(item, story)[:LOOKUPS_PER_STORY])
    tmp = SITE + ".new"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    rows = []
    for eid in sorted(eds, reverse=True):
        folder = os.path.join(tmp, "e", eid.replace("xradio-", ""))
        os.makedirs(folder)
        build_page(pub, eid, eds[eid], folder)
        rows.append('<li><a href="e/%s/">%s</a></li>' % (eid.replace("xradio-", ""), html.escape(edition_title(eid))))
    with open(os.path.join(tmp, "index.html"), "w") as f:
        links, counter = extras(pub)
        f.write(INDEX.format(name=html.escape(pub["name"]), rows="\n".join(rows) or "<li>No shows yet.</li>",
                             links=('<p class="links">%s</p>' % links) if links else "", counter=counter))
    with open(os.path.join(tmp, ".nojekyll"), "w"):
        pass  # GitHub Pages: serve the files as they are
    shutil.rmtree(SITE, ignore_errors=True)
    os.rename(tmp, SITE)
    print("Built %s: %d editions" % (SITE, len(rows)))


def git(*args, capture=False, repo=REPO, site=SITE):
    cmd = ["git", "--git-dir", repo, "--work-tree", site, "-c", "user.name=XRadio publisher",
           "-c", "user.email=xradio-publisher@users.noreply.github.com"] + list(args)
    done = subprocess.run(cmd, check=True, timeout=900, stdout=subprocess.PIPE if capture else None, text=True)
    return (done.stdout or "").strip()


def cmd_publish():
    """Build, then replace the GitHub Pages branch with site/ as a single commit with no history, so the
    repository only ever holds the last few days (old audio doesn't pile up there)."""
    pub = public_cfg(c.load_config())
    if not pub.get("repo"):
        sys.exit('No "repo" under "public" in config.json.')
    cmd_build()
    push_site(SITE, REPO, pub["repo"], pub["base_url"])


def push_site(site, repo, remote, label):
    """Replace the remote's main branch with site/ as one commit (also used by carpage.py)."""
    g = lambda *a, **k: git(*a, repo=repo, site=site, **k)
    if not os.path.isdir(repo):
        g("init", "-q", "-b", "main")
    g("add", "-A")
    tree = g("write-tree", capture=True)
    if has_main(repo) and tree == g("rev-parse", "main^{tree}", capture=True):
        print("Nothing new to publish to %s" % (label or remote))
        return
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    commit = g("commit-tree", tree, "-m", "Shows as of %s" % stamp, capture=True)
    g("update-ref", "refs/heads/main", commit)
    # Git sends only what GitHub lacks: it compares against GitHub's current commit, the one made last time.
    g("push", "-q", "-f", remote, "main")
    # Forget older commits and the files only they used.
    g("reflog", "expire", "--expire=now", "--all")
    g("gc", "-q", "--prune=now")
    print("Published to %s" % (label or remote))


def has_main(repo=REPO):
    return subprocess.run(["git", "--git-dir", repo, "rev-parse", "-q", "--verify", "main"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


DRAFT_PROMPT = """You help the host of {name}, a show that reads the day's news and debates from X aloud and \
shows the original posts on a web page. The host will post a few quote posts by hand to let people who \
were featured know, and to invite listeners.

Below are the stories in one edition, with the posts each story used (author name, handle, post link). \
Pick up to {count} posts written by individual people with a public voice (journalists, commentators, \
analysts, creators, legislators), never news organizations, wire services, companies, government agencies, \
or the official accounts of heads of state, ministers or governments. Prefer voices from Part 2 (The Debate) and Part 3 (Culture Wars), and \
pick different people from different stories. Fewer drafts, or none, is fine if no post fits.

For each, write the quote post text: at most 220 characters, plain and neutral, saying that the show \
featured their post and in what story, without praising or attacking anyone, with no hashtags and no \
emoji, and ending with the story link given. Never imply that X or the person endorses the show.

Reply with only a JSON object in a ```json fenced block:
{{"drafts": [{{"post": "post link", "author": "@handle", "text": "..."}}]}}

{stories}
"""


def cmd_drafts(eid):
    cfg = c.load_config()
    pub = public_cfg(cfg)
    eds = editions(pub["days"])
    if eid not in eds:
        sys.exit("No recent edition %s. Recent: %s" % (eid, ", ".join(sorted(eds))))
    lines = []
    for part_no, (ranking, label) in enumerate(PARTS, 1):
        if ranking not in eds[eid]:
            continue
        for item, story in part_stories(eds[eid][ranking])[1]:
            link = "%s/e/%s/#p%d-s%d" % (pub["base_url"], eid.replace("xradio-", ""), part_no, item["n"])
            lines.append("[%s] %s\n  story link: %s" % (label, item["headline"], link))
            for p in filter(None, map(post_info, story_posts(item, story)[:4])):
                lines.append("  post: https://x.com/%s/status/%s by %s (@%s)" % (p["handle"], p["id"], p["name"], p["handle"]))
    text, _, _ = c.grok(cfg, DRAFT_PROMPT.format(name=pub["name"], count=pub.get("drafts", 3), stories="\n".join(lines)))
    drafts = (c.parse_json_block(text) or {}).get("drafts", [])
    drafts = [d for d in drafts if isinstance(d, dict)]
    c.write_json(os.path.join(c.EPISODES, eid + ".drafts.json"),  # for the Posts page in web.py
                 {"edition": edition_title(eid), "drafts": drafts})
    out = os.path.join(c.EPISODES, eid + ".drafts.md")
    with open(out, "w") as f:
        f.write("# Suggested quote posts: %s\n\nPost these by hand, if you like them: open the post, choose "
                "Quote, paste the text.\n\n" % edition_title(eid))
        for d in drafts:
            f.write("- %s %s\n\n  %s\n\n" % (d.get("author", ""), d.get("post", ""), d.get("text", "")))
    print("Wrote %s (%d drafts)" % (out, len(drafts)))
    return out


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{name} · {title}</title>
<meta name="description" content="{desc}">
<meta property="og:title" content="{name} · {title}">
<meta property="og:description" content="{desc}">
<style>
:root {{ --bg: #0b0f14; --card: #121922; --text: #eef2f6; --muted: #9aa7b4; --accent: #3b82f6; --line: #26313d;
  --confirmed: #34d399; --disputed: #f87171; --divided: #fbbf24; }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; background: var(--bg); color: var(--text); font: 17px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }}
main {{ max-width: 760px; margin: 0 auto; padding: 24px 16px 64px; }}
header h1 {{ margin: 0; font-size: 30px; letter-spacing: .01em; }}
header p {{ margin: 4px 0 0; color: var(--muted); }}
h2 {{ margin: 40px 0 12px; font-size: 24px; }}
audio {{ width: 100%; margin: 4px 0 8px; position: sticky; top: 8px; z-index: 2; }}
.story {{ background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 16px; margin: 14px 0;
  transition: border-color .4s; scroll-margin-top: 72px; }}
.story.now {{ border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }}
.meta {{ display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: center; }}
.seg {{ color: var(--accent); text-transform: uppercase; letter-spacing: .1em; font-size: 13px; font-weight: 700; }}
.tag {{ font-size: 13px; padding: 1px 9px; border-radius: 99px; border: 1px solid currentColor; }}
.tag.confirmed {{ color: var(--confirmed); }} .tag.disputed {{ color: var(--disputed); }}
.tag.divided, .tag.single {{ color: var(--divided); }}
.jump {{ margin-left: auto; font: inherit; font-size: 14px; color: var(--text); background: #1c2733; border: 1px solid var(--line);
  border-radius: 99px; padding: 6px 14px; cursor: pointer; }}
.jump span {{ color: var(--muted); margin-left: 4px; }}
h3 {{ margin: 10px 0 6px; font-size: 21px; line-height: 1.3; }}
.check {{ margin: 0 0 8px; color: var(--muted); font-size: 15px; }}
.posts {{ display: grid; gap: 4px; min-width: 0; }}
.twitter-tweet {{ margin: 8px 0 !important; max-width: 100% !important; }}
.twitter-tweet iframe {{ max-width: 100% !important; }}
/* Before X's script loads (or if a browser blocks it), an embed is a plain quoted post. */
blockquote.twitter-tweet {{ border-left: 3px solid var(--line); padding: 4px 0 4px 12px; color: var(--muted); font-size: 15px; }}
blockquote.twitter-tweet p {{ margin: 0 0 4px; color: var(--text); white-space: pre-line; overflow-wrap: anywhere; }}
blockquote.twitter-tweet a {{ color: var(--accent); }}
@media (max-width: 480px) {{ .story {{ padding: 14px 12px; }} .jump {{ margin-left: 0; }} }}
footer {{ margin-top: 48px; color: var(--muted); font-size: 14px; border-top: 1px solid var(--line); padding-top: 16px; }}
footer a {{ color: var(--muted); }}
</style>
</head>
<body>
<main>
<header><h1>{name}</h1><p>{title}</p></header>
{sections}
<footer>
<p>{name} is an independent show produced with AI from public posts on X. Every story links to the original posts.
It is not affiliated with or endorsed by X Corp. or by the people whose posts appear here, and it can make mistakes:
check the original posts before relying on anything.</p>
<p><a href="../../">All recent shows</a>{links}</p>
</footer>
</main>
<script>
// "Play this story": jump that part's audio to the story and play it.
document.querySelectorAll(".jump").forEach(b => b.addEventListener("click", () => {{
  const a = document.getElementById("audio" + b.dataset.part);
  if (!a) return;
  document.querySelectorAll("audio").forEach(o => {{ if (o !== a) o.pause(); }});
  const go = () => {{ a.currentTime = parseFloat(b.dataset.start) + 0.01; a.play(); }};
  // The audio isn't loaded until first played; a jump before that has to wait for it.
  if (a.readyState >= 1) go(); else {{ a.addEventListener("loadedmetadata", go, {{ once: true }}); a.load(); }}
}}));
// Follow along: highlight the story being read and bring it into view.
let shown = null;
document.querySelectorAll("audio").forEach(a => a.addEventListener("timeupdate", () => {{
  if (a.paused) return;
  const part = a.id.replace("audio", ""), t = a.currentTime;
  let found = null;
  document.querySelectorAll('.story[data-part="' + part + '"]').forEach(s => {{ if (parseFloat(s.dataset.start) <= t + 0.05) found = s; }});
  if (found && found !== shown) {{
    if (shown) shown.classList.remove("now");
    found.classList.add("now"); shown = found;
    found.scrollIntoView({{ behavior: "smooth", block: "start" }});
  }}
}}));
// Each part runs into the next.
const players = [...document.querySelectorAll("audio")];
players.forEach((a, i) => {{ if (players[i + 1]) a.addEventListener("ended", () => players[i + 1].play()); }});
</script>
<script async src="https://platform.twitter.com/widgets.js" charset="utf-8"></script>
{counter}
</body>
</html>
"""

INDEX = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{name}</title>
<style>
body {{ margin: 0; background: #0b0f14; color: #eef2f6; font: 18px/1.5 system-ui, -apple-system, sans-serif; }}
main {{ max-width: 760px; margin: 0 auto; padding: 32px 16px; }}
h1 {{ margin: 0 0 4px; }} p {{ color: #9aa7b4; margin: 0 0 24px; }}
ul {{ list-style: none; padding: 0; }} li {{ margin: 0 0 10px; }}
.links a {{ color: #9aa7b4; }}
li a {{ display: block; padding: 16px; border-radius: 12px; background: #121922; border: 1px solid #26313d; color: inherit; text-decoration: none; }}
</style>
</head>
<body><main>
<h1>{name}</h1>
<p>XRadio's shows to read along with: every story with its fact check and the original posts on X, plus the audio. Independent; not affiliated with X Corp.</p>
<ul>
{rows}
</ul>
{links}
</main>{counter}</body>
</html>
"""


def main():
    c.load_env()
    args = sys.argv[1:]
    if args[:1] == ["build"]:
        cmd_build()
    elif args[:1] == ["publish"]:
        cmd_publish()
    elif args[:1] == ["drafts"] and len(args) > 1:
        cmd_drafts(args[1])
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
