"""Transistor, the podcast host: list shows, and upload and publish an episode.
Uses only the Python standard library."""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

from common import fetch, need_key

TRANSISTOR = "https://api.transistor.fm/v1"


def transistor(method, path, form=None, params=None):
    url = TRANSISTOR + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = urllib.parse.urlencode(form).encode() if form else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"x-api-key": need_key("TRANSISTOR_API_KEY")})
    try:
        return json.loads(fetch(req, 120)[2] or b"{}")
    except urllib.error.HTTPError as e:
        sys.exit("Transistor %s %s failed (%s): %s" % (method, path, e.code, e.read().decode(errors="replace")[:500]))


def cmd_shows():
    for s in transistor("GET", "/shows").get("data", []):
        a = s["attributes"]
        print("%-10s %s%s" % (s["id"], a.get("title"), "  (private)" if a.get("private") else ""))
    print("\nPut the show's number in config.json as \"transistor_show_id\".")


def cmd_publish(cfg, md_path):
    """Upload an episode's MP3 to Transistor and publish it, with the sources page as show notes."""
    show_id = cfg.get("transistor_show_id")
    if not show_id:
        sys.exit("No transistor_show_id in config.json. Run: python3 xradio.py shows")
    base = os.path.splitext(md_path)[0]
    mp3, marker = base + ".mp3", base + ".published"
    if not os.path.exists(mp3):
        sys.exit("No audio yet for %s" % md_path)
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
    fetch(put, 600)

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
