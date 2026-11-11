#!/usr/bin/env python3
"""The public XRadio car page: a copy of the private Tesla page (web/index.html) on GitHub Pages.

  python3 carpage.py build      rebuild carpage-site/ and carpage-yt-site/ from the last few days
  python3 carpage.py publish    build, then upload both to GitHub Pages (replaces what's there)

Two sites, so a complaint about the YouTube show can only ever take down the YouTube repository:
  - jpaulgrayson.github.io/xradio: the page, shows.json and the X shows' photos. Their audio is the
    copy PartyLine already publishes (public.py), so it isn't uploaded twice. latest.json is the
    newest show's opening picture, for the preview on the JPG Apps page.
  - jpaulgrayson.github.io/xradio-yt: the YouTube shows' audio, stills and their own shows.json.
The private page, its passcode and the "Suggested posts" screen stay on the Spark.
Settings: "carpage" in config.json (days kept, repositories). Run after public.py publish.
"""
import json
import os
import re
import shutil
import sys

import common as c
import public

SITE = os.path.join(c.HERE, "carpage-site")
REPO = os.path.join(c.HERE, "carpage-repo.git")
YT_SITE = os.path.join(c.HERE, "carpage-yt-site")
YT_REPO = os.path.join(c.HERE, "carpage-yt-repo.git")
PAGE = os.path.join(c.HERE, "web", "index.html")
# Stories whose photo shouldn't be the first thing a new visitor sees: politics, war, violence, disasters.
# The JPG Apps page and any ad landing here, so the opening picture stays neutral. It reads only the words.
RISKY = re.compile(r"\b(trump|biden|harris|vance|obama|netanyahu|putin|zelensk\w*|xi|hegseth|rubio|election\w*|midterm\w*|"
                   r"vot\w+|ballot\w*|congress\w*|senat\w+|house|republican\w*|democrat\w*|gop|president\w*|minister\w*|"
                   r"politic\w*|government|immigra\w+|ice|abortion|gun\w*|war\w*|conflict\w*|military|army|troops?|missile\w*|"
                   r"drone\w*|strike\w*|attack\w*|bomb\w*|shoot\w*|shot|kill\w*|dead|death\w*|die[sd]?|murder\w*|crash\w*|"
                   r"terror\w*|hostage\w*|protest\w*|riot\w*|cyclone\w*|hurricane\w*|earthquake\w*|flood\w*|wildfire\w*|"
                   r"iran\w*|russia\w*|ukrain\w*|kremlin|israel\w*|gaza|hamas|hezbollah|hormuz|north korea\w*)\b", re.I)


def carpage_cfg(cfg):
    return dict({"days": 4, "base_url": "", "yt_url": "../xradio-yt/"}, **cfg.get("carpage", {}))


def recent_shows(days):
    """(name, show) for the newest slideshow shows within `days` editions' dates, newest first."""
    names = sorted((n for n in os.listdir(c.EPISODES) if n.endswith(".slides.json")), reverse=True)
    dates = sorted({c.split_episode(n[:-len(".slides.json")])[1] for n in names
                    if c.split_episode(n[:-len(".slides.json")])}, reverse=True)[:days]
    out = []
    for name in names:
        sid = name[:-len(".slides.json")]
        parts = c.split_episode(sid)
        if not parts or parts[1] not in dates or not sid.startswith("xradio-"):
            continue  # test shows and older days stay off the public page
        try:
            with open(os.path.join(c.EPISODES, name)) as f:
                out.append((sid, parts, json.load(f)))
        except (OSError, ValueError):
            continue
    return out


def copy_slides(show, sid, dest, url_prefix):
    """Hard-link the show's photos into dest and point each slide at its public address."""
    for story in show["stories"]:
        for sl in story["slides"]:
            src = os.path.join(c.EPISODES, sl["src"])
            if not os.path.isfile(src):
                continue
            rel = "%s/%s" % (sid, os.path.basename(sl["src"]))
            os.makedirs(os.path.join(dest, sid), exist_ok=True)
            public.link_or_copy(src, os.path.join(dest, rel))
            sl["url"] = url_prefix + rel
            del sl["src"]
    for story in show["stories"]:  # slides whose file is missing would only show as broken
        story["slides"] = [sl for sl in story["slides"] if "url" in sl]


def story_picture(story):
    """A story's best single picture, or None. A video's first stills are often its title card, so take a later one."""
    pictures = [sl for sl in story["slides"] if not sl.get("card")]
    if not pictures:
        return None
    return pictures[len(pictures) // 3] if "at" in pictures[0] else pictures[0]


def pick_cover(show):
    """The picture a show opens on: the picture of the first story that isn't in RISKY, or None."""
    for story in show["stories"]:
        pick = story_picture(story)
        if story["n"] and pick and not RISKY.search(story["headline"] + " " + story["segment"]):
            return dict(pick, headline=story["headline"])
    return None


def latest_show(shows):
    """What the JPG Apps page plays: the newest show with a cover (shows is newest first), with one picture
    per story so its card can follow along."""
    for show in shows:
        if show.get("cover"):
            chapters = []
            for story in show["stories"]:
                if story["n"]:
                    pick = story_picture(story) or {}
                    chapters.append({"start": story["start"], "headline": story["headline"], "url": pick.get("url"),
                                     "credit": pick.get("credit"), "site": pick.get("site")})
            return {"id": show["id"], "title": show["title"], "ranking": show["ranking"], "duration": show["duration"],
                    "audioUrl": show["audioUrl"], "cover": show["cover"], "chapters": chapters}
    return None


def public_page(cfg, lists):
    pub, page = public.public_cfg(cfg), open(PAGE).read()
    links = ['<a class="show" href="%s"><div class="t">%s</div><div class="d">%s</div></a>' % args for args in (
        (pub.get("base_url"), "Read along", "This show's stories, fact checks and original posts"),
        (pub.get("feedback_url"), "Send feedback", "Tell us what worked and what broke"),
        (pub.get("home_url"), "More from JPG Apps", "Quack, Turai and more"),
    ) if args[0]]
    links[0] = links[0].replace('<a class="show"', '<a class="show" id="readAlong"', 1) if pub.get("base_url") else links[0]
    page = re.sub(r"<!-- private -->.*?<!-- /private -->", "\n  ".join(links), page, flags=re.S)
    page = page.replace("<body>", '<body data-lists="%s">' % " ".join(lists), 1)
    if pub.get("goatcounter"):
        page = page.replace("</body>", '<script data-goatcounter="%s" async src="https://gc.zgo.at/count.js">'
                                       '</script>\n</body>' % pub["goatcounter"], 1)
    return page


def fresh(path):
    shutil.rmtree(path + ".new", ignore_errors=True)
    os.makedirs(path + ".new")
    with open(os.path.join(path + ".new", ".nojekyll"), "w"):
        pass  # GitHub Pages: serve the files as they are
    return path + ".new"


def swap(path):
    shutil.rmtree(path, ignore_errors=True)
    os.rename(path + ".new", path)


def cmd_build():
    cfg = c.load_config()
    car = carpage_cfg(cfg)
    site, yt_site = fresh(SITE), fresh(YT_SITE)
    x_shows, yt_shows = [], []
    for sid, (eid, _date, half, ranking), show in recent_shows(car["days"]):
        show = dict(show, id=sid, edition=eid.replace("xradio-", ""), ranking=ranking)
        if half == "yt":  # every YouTube show (youtube, ai, conflicts ...) goes on the YouTube site
            public.link_or_copy(os.path.join(c.EPISODES, show["audio"]), os.path.join(yt_site, sid + ".mp3"))
            show["audioUrl"] = car["yt_url"] + sid + ".mp3"
            copy_slides(show, sid, yt_site, car["yt_url"])
            show["cover"] = pick_cover(show)
            yt_shows.append(show)
            continue
        # Only the regular program goes public (one-off shows, e.g. the Nov 10 team edition, stay private).
        if ranking not in c.PROGRAM:
            continue
        # The audio is PartyLine's copy of this part: e/EDITION/partN.mp3, N in program order.
        part = "e/%s/part%d.mp3" % (show["edition"], c.PROGRAM.index(ranking) + 1)
        if not os.path.isfile(os.path.join(public.SITE, part)):
            continue  # PartyLine doesn't have it (yet), so there'd be nothing to play
        show["audioUrl"] = "../partyline/" + part
        show["readUrl"] = "../partyline/e/%s/#part%d" % (show["edition"], c.PROGRAM.index(ranking) + 1)
        copy_slides(show, sid, site, "")
        show["cover"] = pick_cover(show)
        x_shows.append(show)
    x_shows.sort(key=lambda s: c.PROGRAM.index(s["ranking"]))
    x_shows.sort(key=lambda s: s["edition"], reverse=True)
    for folder, shows in ((site, x_shows), (yt_site, yt_shows)):
        with open(os.path.join(folder, "shows.json"), "w") as f:
            json.dump(shows, f)
    newest = sorted(x_shows + yt_shows, key=lambda s: s["edition"], reverse=True)  # the page's own order
    with open(os.path.join(site, "latest.json"), "w") as f:
        json.dump(latest_show(newest), f)
    with open(os.path.join(site, "index.html"), "w") as f:
        f.write(public_page(cfg, ["shows.json", car["yt_url"] + "shows.json"]))
    swap(SITE)
    swap(YT_SITE)
    print("Built the public car page: %d X shows, %d YouTube shows" % (len(x_shows), len(yt_shows)))


def cmd_publish():
    car = carpage_cfg(c.load_config())
    if not car.get("repo") or not car.get("yt_repo"):
        sys.exit('No "repo" and "yt_repo" under "carpage" in config.json.')
    cmd_build()
    public.push_site(SITE, REPO, car["repo"], car["base_url"])
    public.push_site(YT_SITE, YT_REPO, car["yt_repo"], car["base_url"] + "-yt")


def main():
    c.load_env()
    args = sys.argv[1:]
    if args[:1] == ["build"]:
        cmd_build()
    elif args[:1] == ["publish"]:
        cmd_publish()
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
