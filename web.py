#!/usr/bin/env python3
"""XRadio web page: the latest shows as photo slideshows, made for the Tesla browser.

  python3 web.py passcode     choose the page's passcode (asked for, never shown; saved as a hash in .env)
  python3 web.py [PORT]       serve on 127.0.0.1:PORT (default 8766); Tailscale Funnel makes it public

The page lists the shows that have a slideshow (episodes/NAME.slides.json, made by xradio.py with
"slideshow": true) and plays each one with its photos changing as the stories are read.
Uses only the Python standard library.
"""
import getpass
import hashlib
import hmac
import html
import http.server
import json
import re
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse

import ondemand
from common import ENV, EPISODES, HERE, PROGRAM, load_config, read_env, split_episode

PAGE = os.path.join(HERE, "web", "index.html")
# Tailscale Funnel publishes the page under this path and strips it before passing requests on; the pages
# pin their links to it with <base href="/xradio/">. Requests that still carry it (local testing) work too.
PREFIX = "/xradio"
COOKIE = "xradio"
SHOWS_LISTED = 20
TYPES = {".mp3": "audio/mpeg", ".jpg": "image/jpeg", ".png": "image/png", ".json": "application/json"}


# ---------- passcode ----------

def set_env(values):
    """Replace or add NAME=value lines in .env, keeping everything else as it is."""
    lines = open(ENV).read().splitlines() if os.path.exists(ENV) else []
    lines = [l for l in lines if l.split("=", 1)[0].strip() not in values]
    lines += ["%s=%s" % kv for kv in values.items()]
    fd = os.open(ENV, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")


def hash_passcode(passcode, salt):
    return hashlib.pbkdf2_hmac("sha256", passcode.encode(), bytes.fromhex(salt), 200000).hex()


def cmd_passcode():
    first = getpass.getpass("New passcode for the XRadio page: ").strip()
    if len(first) < 6:
        sys.exit("Use at least 6 characters.")
    if getpass.getpass("Type it again: ").strip() != first:
        sys.exit("They don't match; nothing changed.")
    salt = secrets.token_hex(16)
    # A new secret also signs out any browser that used the old passcode.
    set_env({"XRADIO_WEB_PASSCODE": salt + "$" + hash_passcode(first, salt),
             "XRADIO_WEB_SECRET": secrets.token_hex(32)})
    print("Saved. Restart the page to use it:  systemctl --user restart xradio-web")


# ---------- server ----------

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "XRadio"
    failures = []  # times of recent wrong passcodes, shared by all requests

    def log_message(self, fmt, *args):  # one short line per request, without query strings
        sys.stderr.write("%s %s\n" % (self.command, self.path.split("?", 1)[0]))

    # --- helpers ---

    def route(self):
        path = urllib.parse.urlsplit(self.path).path
        if path.startswith(PREFIX + "/") or path == PREFIX:
            path = path[len(PREFIX):]
        return path or "/"

    def signed_in(self):
        token = hmac.new(self.server.secret.encode(), b"signed-in", "sha256").hexdigest()
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE and hmac.compare_digest(value, token):
                return True
        return False

    def send(self, code, body, ctype="text/html; charset=utf-8", headers=None):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_file(self, path):
        """A file from episodes/, with Range support so the audio can be seeked."""
        size = os.path.getsize(path)
        start, end = 0, size - 1
        rng = self.headers.get("Range", "")
        if rng.startswith("bytes="):
            a, _, b = rng[6:].split(",")[0].partition("-")
            try:
                if a:
                    start, end = int(a), min(int(b) if b else size - 1, size - 1)
                else:
                    start = max(0, size - int(b))
            except ValueError:
                start, end = 0, size - 1
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.end_headers()
                return
        self.send_response(206 if rng.startswith("bytes=") else 200)
        self.send_header("Content-Type", TYPES[os.path.splitext(path)[1]])
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if rng.startswith("bytes="):
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):  # the player moved on
                    return
                left -= len(chunk)

    # --- pages ---

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = self.route()
        if path == "/" and urllib.parse.urlsplit(self.path).path == PREFIX:
            # Relative links need the trailing slash.
            return self.send(301, "", headers={"Location": PREFIX + "/"})
        if not self.signed_in():
            if path == "/":
                return self.send(200, LOGIN % "")
            return self.send(401, "Sign in first.", "text/plain")
        if path == "/":
            with open(PAGE, "rb") as f:
                return self.send(200, f.read())
        if path == "/api/shows":
            return self.send(200, json.dumps(show_index()), "application/json")
        if path == "/api/show":
            sid = (urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("id") or [""])[0]
            show = read_show(sid) if re.fullmatch(r"[a-z0-9-]+", sid) else None
            if show:
                return self.send(200, json.dumps(show), "application/json")
        if path == "/api/ondemand":
            return self.send(200, json.dumps(ondemand_state()), "application/json")
        if path == "/posts":
            return self.send(200, posts_page())
        if path.startswith("/media/"):
            rel = urllib.parse.unquote(path[len("/media/"):])
            full = os.path.realpath(os.path.join(EPISODES, rel))
            if (full.startswith(os.path.realpath(EPISODES) + os.sep) and os.path.isfile(full)
                    and os.path.splitext(full)[1] in TYPES):
                return self.send_file(full)
        self.send(404, "Not found.", "text/plain")

    def do_POST(self):
        if self.route() == "/api/make":
            if not self.signed_in():
                return self.send(401, "Sign in first.", "text/plain")
            try:
                length = min(int(self.headers.get("Content-Length") or 0), 4096)
                req = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                req = None
            if not isinstance(req, dict) or "application/json" not in self.headers.get("Content-Type", ""):
                return self.send(400, json.dumps({"error": "Bad request."}), "application/json")
            code, reply = start_show(req)
            return self.send(code, json.dumps(reply), "application/json")
        if self.route() != "/login":
            return self.send(404, "Not found.", "text/plain")
        now = time.time()
        Handler.failures = [t for t in Handler.failures if now - t < 600]
        if len(Handler.failures) >= 10:
            return self.send(429, LOGIN % "Too many tries. Wait ten minutes.")
        try:
            length = min(int(self.headers.get("Content-Length") or 0), 4096)
        except ValueError:
            length = 0
        form = urllib.parse.parse_qs(self.rfile.read(length).decode(errors="replace"))
        passcode = (form.get("passcode") or [""])[0].strip()
        salt, _, want = self.server.passcode.partition("$")
        if not hmac.compare_digest(hash_passcode(passcode, salt), want):
            Handler.failures.append(now)
            time.sleep(1)
            return self.send(200, LOGIN % "That passcode didn't work.")
        token = hmac.new(self.server.secret.encode(), b"signed-in", "sha256").hexdigest()
        # A year, so the car stays signed in.
        cookie = "%s=%s; Path=/; Max-Age=31536000; HttpOnly; Secure; SameSite=Lax" % (COOKIE, token)
        self.send(303, "", headers={"Location": "./", "Set-Cookie": cookie})


def read_show(sid):
    """One show with its stories and photos, or None if it has no slideshow or audio."""
    try:
        with open(os.path.join(EPISODES, sid + ".slides.json")) as f:
            show = json.load(f)
    except (OSError, ValueError):
        return None
    if not os.path.exists(os.path.join(EPISODES, show.get("audio", ""))):
        return None
    # "edition" (date and am/pm) lets the page play one part straight into the next.
    eid, _, _, ranking = split_episode(sid) or (sid, "", "", "")
    return dict(show, id=sid, edition=eid, ranking=ranking)


def list_shows(limit=SHOWS_LISTED, skip_tests=False):
    """The newest shows that have a slideshow, newest first."""
    names = sorted((n for n in os.listdir(EPISODES) if n.endswith(".slides.json")
                    and not (skip_tests and n.startswith("test-"))), reverse=True)
    shows = [s for s in (read_show(n[:-len(".slides.json")]) for n in names[:limit]) if s]
    # Newest edition first; within one, the program's order (Part 1, then 2, then 3).
    shows.sort(key=lambda s: PROGRAM.index(s["ranking"]) if s["ranking"] in PROGRAM else len(PROGRAM))
    shows.sort(key=lambda s: s["edition"], reverse=True)
    return shows


BRIEF_KEYS = ("id", "title", "edition", "ranking", "audio", "duration")


def show_index():
    """Every stored show for the page: the newest in full, older ones as a name and length only
    (the page fetches /api/show?id= when one is picked), so the list stays small for the car."""
    shows = list_shows(limit=10 ** 6, skip_tests=True)
    return shows[:SHOWS_LISTED] + [dict({k: s[k] for k in BRIEF_KEYS if k in s}, brief=True) for s in shows[SHOWS_LISTED:]]


# ---------- on demand ----------

MAKING = threading.Lock()  # one check-and-start at a time


def ondemand_state():
    cfg = load_config()
    s = ondemand.settings(cfg)
    usd, shows = ondemand.spent_today()
    return {"topics": [{"id": t["id"], "title": t["title"], "experts": len(t.get("experts", [])), "index": t.get("index", "")} for t in s["topics"]],
            "jobs": ondemand.recent_jobs(), "spent": round(usd, 2), "limit": s["daily_limit_usd"], "shows": shows}


def start_show(req):
    """Start building an on-demand show in the background: (HTTP status, reply for the page)."""
    cfg = load_config()
    kind = req.get("kind")
    if kind == "topic" and ondemand.topic_by_id(cfg, str(req.get("topic", ""))):
        args, label = [str(req["topic"])], ondemand.topic_by_id(cfg, str(req["topic"]))["title"]
    elif kind == "ask":
        text = re.sub(r"[\x00-\x1f]+", " ", str(req.get("text", ""))).strip()[:120]
        if len(text) < 3:
            return 400, {"error": "Type a topic first."}
        args, label = [text], text
    elif kind == "deeper" and re.fullmatch(r"[a-z0-9-]+", str(req.get("show", ""))) and isinstance(req.get("n"), int):
        if not os.path.exists(os.path.join(EPISODES, req["show"] + ".slides.json")):
            return 404, {"error": "That show is gone."}
        args, label = [req["show"], str(req["n"])], "Deeper: " + str(req.get("headline", "this story"))[:90]
    else:
        return 400, {"error": "Bad request."}
    with MAKING:
        refusal = ondemand.can_start(cfg)
        if refusal:
            return 409, {"error": refusal}
        job = time.strftime("job%Y%m%d%H%M%S")
        logs = os.path.join(EPISODES, "ondemand-logs")
        os.makedirs(logs, exist_ok=True)
        ondemand.record_job(job, state="making", kind=kind, label=label,
                            started=time.strftime("%Y-%m-%dT%H:%M:%S"))
        with open(os.path.join(logs, job + ".log"), "w") as log:
            subprocess.Popen([sys.executable, os.path.join(HERE, "ondemand.py"), kind] + args, cwd=HERE,
                             env=dict(os.environ, XRADIO_JOB=job, PYTHONUNBUFFERED="1"),
                             stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    return 200, {"job": job, "label": label}


def posts_page(editions=4):
    """Suggested quote posts (from public.py drafts), newest edition first. "Post on X" opens X's own
    compose screen with the text and the quoted post filled in; nothing is posted until Paul taps Post."""
    e = html.escape
    names = sorted((n for n in os.listdir(EPISODES) if n.endswith(".drafts.json")), reverse=True)[:editions]
    blocks = []
    for name in names:
        try:
            with open(os.path.join(EPISODES, name)) as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        items = []
        for d in data.get("drafts", []):
            intent = "https://x.com/intent/post?" + urllib.parse.urlencode({"text": d.get("text", ""), "url": d.get("post", "")})
            items.append('<li><div class="who">%s</div><p>%s</p><a class="go" href="%s" target="_blank" rel="noopener">'
                         'Post on X</a> <a href="%s" target="_blank" rel="noopener">See their post</a></li>'
                         % (e(d.get("author", "")), e(d.get("text", "")), e(intent), e(d.get("post", ""))))
        blocks.append("<h2>%s</h2><ul>%s</ul>" % (e(data.get("edition", name)),
                                                    "".join(items) or "<li>No posts fit this edition.</li>"))
    return POSTS % ("".join(blocks) or "<p>No suggestions yet. They appear after each show.</p>")


POSTS = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><base href="/xradio/"><title>XRadio posts</title>
<style>
body{margin:0;background:#0b0f14;color:#eef2f6;font:18px/1.45 system-ui,-apple-system,sans-serif}
main{max-width:720px;margin:0 auto;padding:20px 16px 48px}
h1{margin:0 0 4px}.note{color:#9aa7b4;margin:0 0 8px}h2{font-size:20px;margin:28px 0 10px}
ul{list-style:none;padding:0;margin:0}li{background:#121922;border:1px solid #26313d;border-radius:14px;padding:16px;margin:0 0 12px}
.who{color:#3b82f6;font-weight:700}p{margin:6px 0 12px}a{color:#9aa7b4}
a.go{display:inline-block;background:#3b82f6;color:#fff;text-decoration:none;font-weight:600;padding:10px 18px;border-radius:99px;margin-right:12px}
</style></head><body><main><h1>Suggested posts</h1>
<p class="note">Quote posts for people featured in recent shows. "Post on X" opens X with the text filled in;
change anything you like, and nothing is posted until you tap Post there.</p>
%s<p class="note"><a href="./">Back to the shows</a></p></main></body></html>"""


LOGIN = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><base href="/xradio/"><title>XRadio</title>
<style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:#0b0f14;color:#e8edf2;font:22px/1.4 system-ui,-apple-system,sans-serif}
form{display:flex;flex-direction:column;gap:18px;width:min(420px,90vw)}
h1{margin:0;font-size:40px;letter-spacing:.02em}
input,button{font:inherit;padding:18px 20px;border-radius:14px;border:1px solid #2b3642}
input{background:#121922;color:inherit}
button{background:#3b82f6;color:#fff;border:0;font-weight:600}
p{margin:0;color:#f87171;min-height:1.4em}
</style></head><body>
<form method="post" action="login"><h1>XRadio</h1>
<input type="password" name="passcode" placeholder="Passcode" autocomplete="current-password" autofocus>
<button type="submit">Sign in</button><p>%s</p></form>
</body></html>"""


def main():
    args = sys.argv[1:]
    if args and args[0] == "passcode":
        return cmd_passcode()
    if args and args[0] in ("-h", "--help", "help"):
        return print(__doc__)
    env = dict(read_env())
    if not env.get("XRADIO_WEB_PASSCODE") or not env.get("XRADIO_WEB_SECRET"):
        sys.exit("No passcode yet. Run: python3 web.py passcode")
    port = int(args[0]) if args else 8766
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.passcode, server.secret = env["XRADIO_WEB_PASSCODE"], env["XRADIO_WEB_SECRET"]
    print("XRadio page on http://127.0.0.1:%d%s/" % (port, PREFIX), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
