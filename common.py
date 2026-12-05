"""Shared pieces of XRadio: folders, settings, API keys, network calls, Grok, and edition names.
Uses only the Python standard library."""
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
EPISODES = os.path.join(HERE, "episodes")
ENV = os.path.join(HERE, ".env")
CONFIG = os.path.join(HERE, "config.json")
XAI = "https://api.x.ai/v1"

# The regular program, in order. Part 3 runs only on the editions listed in "culture_editions".
PROGRAM = ("important", "debate", "culture")

# Script markers, never spoken: [[STORY n]] starts story n of the show, [[BREAK]] is a pause between segments.
STORY_RE = re.compile(r"\[\[STORY (\d+)\]\]")
SEGMENT_BREAK = "[[BREAK]]"


# ---------- settings and keys ----------

def read_env():
    """NAME=value pairs from .env, in file order (quotes around a value are dropped)."""
    pairs = []
    if os.path.exists(ENV):
        with open(ENV) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    pairs.append((k.strip(), v.strip().strip('"').strip("'")))
    return pairs


def load_env():
    for k, v in read_env():
        os.environ.setdefault(k, v)


def env_candidates(prefix):
    """Every non-empty key in .env whose name starts with prefix, e.g. XAI_API_KEY and XAI_API_KEY_2."""
    return [(k, v) for k, v in read_env() if k.startswith(prefix) and v]


def need_key(name):
    val = os.environ.get(name, "")
    if not val:
        sys.exit("Missing %s. Copy .env.example to .env and paste your key into it." % name)
    return val


def load_config():
    with open(CONFIG) as f:
        return json.load(f)


def save_config(cfg):
    with open(CONFIG, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")


def write_json(path, data):
    """Write a JSON file in one step, so the web page never reads a half-written one."""
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


# ---------- network ----------

RETRY_WAITS = (15, 30, 60, 120, 240)  # seconds; about 8 minutes in all
QUICK_WAITS = (5, 15)  # for extras like photos, where waiting minutes isn't worth it


def fetch(req, timeout, waits=RETRY_WAITS, limit=None):
    """Open a URL and read the reply (at most `limit` bytes), riding out network blips (e.g. the Wi-Fi
    reconnecting) and server hiccups, during the download as well as the connection.
    Returns (status, headers, body). HTTP errors other than 429 and 5xx are raised right away."""
    for wait in tuple(waits) + (None,):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.headers, r.read() if limit is None else r.read(limit)
        except urllib.error.HTTPError as e:
            if wait is None or (e.code < 500 and e.code != 429):
                raise
            reason = "HTTP %s" % e.code
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
            if wait is None:
                raise
            reason = str(getattr(e, "reason", "") or e or type(e).__name__)
        print("Network problem (%s); retrying in %d seconds ..." % (reason, wait), flush=True)
        time.sleep(wait)


def call(method, url, headers, body=None, timeout=300):
    """A JSON API request; returns the reply's bytes, or stops with the server's message."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        return fetch(req, timeout)[2]
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:800]
        sys.exit("%s %s failed (%s): %s" % (method, url, e.code, detail))


def try_get(url, headers, waits=RETRY_WAITS, timeout=30):
    """GET a JSON reply without ever stopping: (HTTP status, data), with status 0 and
    {"error": ...} when the server can't be reached or doesn't answer with JSON."""
    req = urllib.request.Request(url, headers=headers)
    try:
        status, _, body = fetch(req, timeout, waits)
        return status, json.loads(body or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except (ValueError, OSError, http.client.HTTPException):
            return e.code, {}
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        return 0, {"error": str(getattr(e, "reason", "") or e)}
    except ValueError:
        return 0, {"error": "not JSON"}


# ---------- Grok ----------

# xAI list prices (USD per million tokens), checked Dec 5, 2026 at docs.x.ai/developers/pricing.
# A request whose prompt reaches LONG_CONTEXT tokens pays double for ALL its tokens.
PRICES = {"grok-4.7": (2.00, 0.50, 6.00), "grok-4.6": (2.00, 0.50, 6.00), "grok-4.5": (2.00, 0.30, 6.00),
          "grok-4.3": (1.25, 0.20, 2.50), "grok-4.20-0309-non-reasoning": (1.25, 0.20, 2.50),
          "grok-4.20-0309-reasoning": (1.25, 0.20, 2.50)}
LONG_CONTEXT = 200000
USAGE_LOG = os.path.join(EPISODES, "xai-usage.jsonl")


def grok_model(cfg, tools):
    """Searching uses "research_model", writing without tools uses "writing_model"; both fall back to
    "grok_model", so deleting the two lines from config.json puts everything back on grok_model."""
    return cfg.get("research_model" if tools else "writing_model") or cfg["grok_model"]


def _tokens(u):
    """(prompt, cached, output, reasoning) from a usage block in either the Responses or Chat style."""
    prompt = u.get("input_tokens", u.get("prompt_tokens", 0)) or 0
    cached = ((u.get("input_tokens_details") or u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    output = u.get("output_tokens", u.get("completion_tokens", 0)) or 0
    reasoning = ((u.get("output_tokens_details") or u.get("completion_tokens_details") or {}).get("reasoning_tokens")
                 or u.get("reasoning_tokens") or 0)
    return prompt, cached, output, reasoning


def token_cost(model, u):
    """Estimated token cost of one request from its usage block (search fees are counted separately)."""
    inp, cached_rate, out = PRICES.get(model, PRICES["grok-4.7"])
    prompt, cached, output, reasoning = _tokens(u)
    # Responses-style output_tokens already include reasoning; Chat-style completion_tokens may not.
    done = output if "output_tokens" in u else output + reasoning
    cost = ((prompt - cached) * inp + cached * cached_rate + done * out) / 1e6
    return cost * (2 if prompt >= LONG_CONTEXT else 1)


def log_usage(model, tools, u):
    """One line per request in episodes/xai-usage.jsonl: tokens, posts and estimated cost (no keys)."""
    tool_use = u.get("server_side_tool_usage_details") or {}
    prompt, cached, output, reasoning = _tokens(u)
    row = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "model": model, "tools": [t["type"] for t in tools or []],
           "prompt": prompt, "cached": cached, "output": output, "reasoning": reasoning,
           "posts": tool_use.get("x_posts_fetched", 0), "profiles": tool_use.get("x_users_fetched", 0)}
    row["usd"] = round(token_cost(model, u) + row["posts"] * 0.005 + row["profiles"] * 0.010, 4)
    if row["prompt"] >= LONG_CONTEXT:
        print("  Note: this request reached %d prompt tokens (double-price tier)." % row["prompt"], flush=True)
    try:
        os.makedirs(EPISODES, exist_ok=True)
        with open(USAGE_LOG, "a") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass  # the log is a nicety; never fail a show over it


def grok(cfg, prompt, tools=None):
    """One Grok request (stateless: one user message, no earlier history).
    With search tools, "max_turns" in config.json caps how many search rounds Grok may take; every round
    re-sends everything found so far, so this is what keeps prompts short and X post fees down.
    Returns (text, cited URLs, server-side tool usage)."""
    model = grok_model(cfg, tools)
    body = {"model": model, "input": [{"role": "user", "content": prompt}]}
    if tools:
        body["tools"] = tools
        if cfg.get("max_turns"):
            body["max_turns"] = cfg["max_turns"]
    raw = call("POST", XAI + "/responses", {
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
                urls += [a["url"] for a in part.get("annotations") or [] if a.get("url")]
    log_usage(model, tools, resp.get("usage") or {})
    usage = (resp.get("usage") or {}).get("server_side_tool_usage_details") or {}
    return "\n".join(text).strip(), urls, usage


def parse_json_block(text):
    """The JSON object in a reply (in a ```json block, or the outermost {...}); None if there isn't one."""
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    candidate = m.group(1) if m else text[text.find("{"):text.rfind("}") + 1]
    try:
        data = json.loads(candidate)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


# ---------- editions ----------
# An edition is one date and am/pm; each part of it is one episode, e.g. xradio-2026-10-26-pm-debate.

def half(now):
    return "am" if now.hour < 12 else "pm"


def day_part(now):
    return "morning" if now.hour < 12 else "afternoon" if now.hour < 17 else "evening"


def edition_id(now, prefix="xradio"):
    return "%s-%s-%s" % (prefix, now.date().isoformat(), half(now))


def episode_base(now, ranking):
    """Path of an episode without its extension: episodes/xradio-DATE-am|pm-RANKING."""
    return os.path.join(EPISODES, "%s-%s" % (edition_id(now), ranking))


EPISODE_RE = re.compile(r"^((?:xradio|test)-(\d{4}-\d\d-\d\d)-(am|pm|yt|od))-([a-z][a-z0-9]*)$")


def split_episode(name):
    """'xradio-2026-10-26-pm-debate' -> ('xradio-2026-10-26-pm', '2026-10-26', 'pm', 'debate'),
    or None if the name isn't an episode's."""
    m = EPISODE_RE.match(name)
    return m.groups() if m else None


def program_parts(cfg, now):
    """The parts the regular program makes for this edition. "debate_editions" (default: both) and
    "culture_editions" (default: none) say which editions get Part 2 and Part 3."""
    when = {"debate": cfg.get("debate_editions", ["am", "pm"]), "culture": cfg.get("culture_editions", [])}
    return [r for r in PROGRAM if r not in when or half(now) in when[r]]
