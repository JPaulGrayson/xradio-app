#!/usr/bin/env python3
"""XRadio's tests: python3 tests.py

They use no API keys and spend nothing: Grok, the voices and X's embed service are replaced by stand-ins,
and episodes are written to a temporary folder."""
import datetime as dt
import email.utils
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stdout
from unittest import mock

import carpage
import common
import aligned
import ondemand
import public
import slides
import voice
import web
import xradio
import youtube


def mp3_frame(padding=0):
    """One silent MPEG1 Layer III frame, 128 kbps, 44.1 kHz (417 or 418 bytes, 1152 samples)."""
    header = (0x7FF << 21) | (3 << 19) | (1 << 17) | (1 << 16) | (9 << 12) | (0 << 10) | (padding << 9)
    length = 144 * 128000 // 44100 + padding
    return header.to_bytes(4, "big") + bytes(length - 4)


class ScriptText(unittest.TestCase):
    def test_renumber(self):
        self.assertEqual(xradio.renumber_stories("[[STORY 1]]\na\n[[STORY 2]]\nb\n[[STORY 9]]", 3, 2),
                         "[[STORY 4]]\na\n[[STORY 5]]\nb\n")
        self.assertEqual(xradio.renumber_stories("no markers", 0, 1), "[[STORY 1]]\nno markers")

    def test_clean_markers(self):
        s = "[[STORY 1]] a [[STORY 2]] b [[STORY 2]] c [[STORY 7]] d"
        self.assertEqual(xradio.clean_markers(s, 2), "[[STORY 1]] a [[STORY 2]] b  c  d")

    def test_story_pieces(self):
        s = "Good morning.\n[[STORY 1]]\nOne.\n[[BREAK]]\n[[STORY 2]]\nTwo."
        self.assertEqual(voice.story_pieces(s), [(0, "Good morning."), (1, "One.\n[[BREAK]]"), (2, "Two.")])
        self.assertEqual(voice.story_pieces("[[STORY 1]]\nOnly."), [(1, "Only.")])

    def test_mark_pauses(self):
        self.assertEqual(voice.mark_pauses("a [[BREAK]] b", "grok"), "a\n\n[long-pause] b")
        self.assertEqual(voice.mark_pauses("a\n[[BREAK]]", "elevenlabs"), 'a\n\n<break time="1.5s" />')

    def test_chunks_never_exceed_the_limit(self):
        text = "\n\n".join(["Short paragraph."] * 3 + ["A sentence here. " * 40] + ["x" * 130])
        chunks = voice.chunk_text(text, limit=120)
        self.assertTrue(all(len(c) <= 120 for c in chunks), [len(c) for c in chunks])
        self.assertEqual("".join(text.split()), "".join("".join(chunks).split()))

    def test_parse_json_block(self):
        self.assertEqual(common.parse_json_block('x ```json\n{"a": 1}\n``` y'), {"a": 1})
        self.assertEqual(common.parse_json_block('noise {"a": [1]} noise'), {"a": [1]})
        self.assertIsNone(common.parse_json_block("no json"))
        self.assertIsNone(common.parse_json_block("[1, 2]"))


class Mp3(unittest.TestCase):
    def test_frames_and_seconds(self):
        id3 = b"ID3\x04\x00\x00\x00\x00\x00\x05" + b"tags!"
        info = bytearray(mp3_frame())
        info[36:40] = b"Info"
        data = id3 + bytes(info) + mp3_frame() * 10 + mp3_frame(1) + mp3_frame()[:100]
        audio, secs = voice.clean_mp3(data)
        self.assertEqual(len(audio), 10 * 417 + 418)  # tag, Info frame and the cut-off frame are gone
        self.assertAlmostEqual(secs, 11 * 1152 / 44100)


class Editions(unittest.TestCase):
    def test_names(self):
        am, pm = dt.datetime(2026, 10, 26, 7), dt.datetime(2026, 10, 26, 16)
        self.assertEqual(common.edition_id(am), "xradio-2026-10-26-am")
        self.assertEqual(common.day_part(pm), "afternoon")
        self.assertTrue(common.episode_base(pm, "debate").endswith("xradio-2026-10-26-pm-debate"))
        self.assertEqual(common.split_episode("xradio-2026-10-26-pm-culture"),
                         ("xradio-2026-10-26-pm", "2026-10-26", "pm", "culture"))
        self.assertIsNone(common.split_episode("sample-daniel"))

    def test_program_parts(self):
        cfg = {"culture_editions": ["pm"]}
        self.assertEqual(common.program_parts(cfg, dt.datetime(2026, 1, 1, 7)), ["important", "debate"])
        self.assertEqual(common.program_parts(cfg, dt.datetime(2026, 1, 1, 16)), list(common.PROGRAM))

    def test_voices(self):
        cfg = {"voice": {"voice_id": "daniel"}, "culture_voice": {"voice_id": "leo", "engine": "grok"}}
        self.assertEqual(xradio.voice_for(cfg, "important")["voice_id"], "daniel")
        self.assertEqual(xradio.voice_for(cfg, "culture")["voice_id"], "leo")
        self.assertEqual(xradio.voice_for({"voice": {"voice_id": "d"}}, "culture")["voice_id"], "d")


# ---------- a whole program, with stand-ins for Grok, the voices and X ----------

STORY_POST = "https://x.com/someone/status/%d"


SENT_PROMPTS = []


def fake_grok(cfg, prompt, tools=None):
    """Research prompts get a segment with two stories; the editor's prompt gets the segments joined."""
    SENT_PROMPTS.append(prompt)
    if prompt.startswith("You are the editor"):
        body = prompt.split("Reply with only the finished script text.", 1)[1]
        segs = [s.split("\n", 1)[1] for s in body.strip().split("\n\n[") if "\n" in s]
        # Like the real editor: an opening, breaks between segments, and once in a while a repeated marker.
        return "Good afternoon, this is XRadio.\n" + "\n[[BREAK]]\n".join(segs) + "\n[[STORY 1]]\nWatch this.", [], {}
    if prompt.startswith("You help the host"):
        return '```json\n{"drafts": [{"post": "https://x.com/a/status/1", "author": "@a", "text": "hi"}]}\n```', [], {}
    title = prompt.split('"', 2)[1] if '"' in prompt.split("\n", 1)[0] else "segment"
    n = abs(hash(title)) % 1000
    data = {"script": "[[STORY 1]]\nFirst story of %s. [[STORY 2]]\nSecond story." % title,
            "stories": [{"headline": "%s one" % title, "credibility": "confirmed", "sources": ["Reuters"],
                         "posts": [STORY_POST % n]},
                        {"headline": "%s two" % title, "credibility": "facts disputed", "sources": [], "posts": []}]}
    return "```json\n%s\n```" % json.dumps(data), [STORY_POST % n], {"x_posts_fetched": 10}


def fake_call(method, url, headers, body=None, timeout=300):
    return mp3_frame() * (len(body["text"]) // 10 + 1)  # about 0.026 s of audio per 10 characters


def fake_post(pid):
    return {"__typename": "Tweet", "id_str": pid, "text": "A post <b>&</b>", "created_at": "2026-10-26T10:00:00Z",
            "user": {"name": "Some One", "screen_name": "someone"}, "mediaDetails": []}


class Program(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="xradio-test-")
        episodes = os.path.join(self.tmp, "episodes")
        os.makedirs(episodes)
        with open(os.path.join(common.HERE, "config.json")) as f:
            self.cfg = json.load(f)
        self.cfg.pop("transistor_show_id", None)
        # A fixed full program (Part 2 both editions, Part 3 in the afternoon, ElevenLabs first) so the
        # tests cover every path whatever the live schedule and voice are.
        self.cfg.update(debate_editions=["am", "pm"], culture_editions=["pm"])
        if "eleven_voice_retired" in self.cfg:
            self.cfg["voice"] = self.cfg["eleven_voice_retired"]
        self.cfg["public"] = dict(self.cfg["public"], repo="")
        self.cfg["carpage"] = dict(self.cfg.get("carpage", {}), repo="", yt_repo="")  # never publish from tests
        self.patches = [mock.patch.object(m, "EPISODES", episodes) for m in (common, xradio, web)]
        self.patches += [
            mock.patch.object(xradio, "grok", fake_grok), mock.patch.object(public.c, "grok", fake_grok),
            mock.patch.object(voice, "call", fake_call),
            mock.patch.object(voice, "eleven_characters_left", lambda: 10 ** 6),
            mock.patch.object(slides, "post_data", fake_post),
            mock.patch.object(slides, "save_picture", lambda url, path: False),
            mock.patch.object(xradio, "load_config", lambda: json.loads(json.dumps(self.cfg))),
            mock.patch.object(public.c, "load_config", lambda: json.loads(json.dumps(self.cfg))),
            mock.patch.object(public, "SITE", os.path.join(self.tmp, "site")),
            mock.patch.object(aligned, "fetch", lambda *a, **k: ALIGNED_FEED),  # never the network
            mock.patch.dict(os.environ, {"XAI_API_KEY": "test", "ELEVENLABS_API_KEY": "test"}),
        ]
        for p in self.patches:
            p.start()
        self.episodes = episodes

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp)

    def run_program(self, hour):
        when = dt.datetime.combine(dt.date.today(), dt.time(hour))
        with mock.patch.object(xradio.dt, "datetime", mock.Mock(now=lambda: when)), redirect_stdout(io.StringIO()) as out:
            xradio.cmd_program()
        return when, out.getvalue()

    def test_afternoon_program(self):
        when, out = self.run_program(16)
        for ranking in common.PROGRAM:
            base = common.episode_base(when, ranking)
            for ext in (".md", ".mp3", ".stories.json", ".slides.json"):
                self.assertTrue(os.path.exists(base + ext), base + ext)
            with open(base + ".slides.json") as f:
                show = json.load(f)
            with open(base + ".stories.json") as f:
                stories = json.load(f)
            ns = [s["n"] for s in show["stories"]]
            # Every story once, in order, after the opening; the editor's repeated marker was dropped.
            self.assertEqual(ns, list(range(len(stories) + 1)))
            with open(base + ".mp3", "rb") as f:
                self.assertAlmostEqual(show["duration"], voice.clean_mp3(f.read())[1], 1)
            self.assertTrue(all(a["end"] == b["start"] for a, b in zip(show["stories"], show["stories"][1:])))
        # Part 3 is told what Parts 1 and 2 covered, and Part 2 says that Part 3 comes next.
        self.assertIn("Voicing with Grok (leo)", out)

        # A re-run reuses everything; one that stopped after the script voices it without new research.
        os.remove(common.episode_base(when, "debate") + ".mp3")
        with mock.patch.object(xradio, "build_script", side_effect=AssertionError("researched again")):
            _, out = self.run_program(16)
        self.assertIn("Voicing the script an earlier attempt wrote", out)
        self.assertIn("Reusing xradio-", out)

        # The public site and the suggested posts.
        with redirect_stdout(io.StringIO()):
            public.cmd_build()
            public.cmd_drafts(common.edition_id(when))
        with open(os.path.join(public.SITE, "e", common.edition_id(when)[7:], "index.html")) as f:
            page = f.read()
        self.assertIn('id="audio3"', page)
        self.assertIn("A post &lt;b&gt;&amp;&lt;/b&gt;", page)  # post text is escaped
        with open(os.path.join(self.episodes, common.edition_id(when) + ".drafts.json")) as f:
            self.assertEqual(len(json.load(f)["drafts"]), 1)

        # The car page lists Part 1, 2, 3 of the edition in order.
        shows = web.list_shows()
        self.assertEqual([s["ranking"] for s in shows], list(common.PROGRAM))
        self.assertEqual({s["edition"] for s in shows}, {common.edition_id(when)})

    def test_morning_program_has_no_part_3(self):
        when, _ = self.run_program(7)
        self.assertFalse(os.path.exists(common.episode_base(when, "culture") + ".md"))
        self.assertTrue(os.path.exists(common.episode_base(when, "debate") + ".mp3"))

    def test_debate_editions_choose_when_part_2_runs(self):
        self.cfg.update(debate_editions=["pm"], culture_editions=[])
        SENT_PROMPTS.clear()
        when, _ = self.run_program(7)
        self.assertTrue(os.path.exists(common.episode_base(when, "important") + ".mp3"))
        self.assertFalse(os.path.exists(common.episode_base(when, "debate") + ".md"))
        self.assertEqual(common.program_parts(self.cfg, when.replace(hour=16)), ["important", "debate"])
        assemble = [p for p in SENT_PROMPTS if "comes next" in p or "no other part follows" in p]
        self.assertTrue(assemble and "no other part follows" in assemble[-1] and "Part 2, The Debate, comes next" not in assemble[-1])

    def test_low_credits_switch_to_the_backup_voice(self):
        with mock.patch.object(voice, "eleven_characters_left", lambda: 100):
            _, out = self.run_program(7)
        self.assertIn("using the backup voice", out)


# ---------- the web server ----------

class YouTube(unittest.TestCase):
    def test_durations_and_ages(self):
        self.assertEqual(youtube.seconds_of("PT12M3S"), 723)
        self.assertEqual(youtube.seconds_of("PT1H2S"), 3602)
        self.assertEqual(youtube.seconds_of("P1DT1S"), 86401)
        self.assertEqual(youtube.age_words(30), "yesterday")
        self.assertEqual(youtube.age_words(5), "5 hours ago")

    def test_captions_lose_timings_and_repeats(self):
        vtt = ("WEBVTT\nKind: captions\nLanguage: en\n\n00:00:00.000 --> 00:00:02.000\nHello&nbsp;there\n\n"
               "00:00:02.000 --> 00:00:04.000\nHello there\n<c>and</c> welcome\n")
        self.assertEqual(youtube.vtt_text(vtt), "Hello there and welcome")

    def test_cover_skips_risky_stories_and_cards(self):
        story = lambda n, head, slides, seg="": {"n": n, "headline": head, "segment": seg, "slides": slides}
        pic, card = {"url": "a.jpg"}, {"url": "b.jpg", "card": True}
        show = {"stories": [story(0, "Opening", []), story(1, "Trump says no deal", [pic]),
                            story(2, "Kherson truce ends", [pic], "Russia and Ukraine"),
                            story(3, "Chip maker quote", [card]), story(4, "Marvell buys Lumentum", [card, pic])]}
        self.assertEqual(carpage.pick_cover(show), dict(pic, headline="Marvell buys Lumentum"))
        self.assertIsNone(carpage.pick_cover({"stories": show["stories"][:3]}))
        stills = [{"url": "%d.jpg" % i, "at": i} for i in range(6)]
        self.assertEqual(carpage.pick_cover({"stories": [story(1, "Robots", stills)]})["url"], "2.jpg")
        one = dict(story(1, "Robots", [card, pic]), start=9)
        newest = [{"cover": None}, {"id": "x", "title": "T", "ranking": "ai", "duration": 9, "audioUrl": "a.mp3", "cover": pic,
                                    "stories": [dict(story(0, "", []), start=0), one]}]
        self.assertEqual(carpage.latest_show(newest)["ranking"], "ai")
        self.assertEqual(carpage.latest_show(newest)["chapters"],
                         [{"start": 9, "headline": "Robots", "url": "a.jpg", "credit": None, "site": None}])
        self.assertIsNone(carpage.latest_show(newest[:1]))

    def test_only_fresh_and_credible_videos_pass(self):
        ok = {"on_topic": True, "freshness": "new", "credibility": "solid"}
        self.assertTrue(youtube.acceptable({}, ok))
        self.assertTrue(youtube.acceptable({}, dict(ok, credibility="mixed")))
        self.assertFalse(youtube.acceptable({"strict": True}, dict(ok, credibility="mixed")))
        self.assertFalse(youtube.acceptable({}, dict(ok, freshness="repackaged")))
        self.assertFalse(youtube.acceptable({}, dict(ok, on_topic=False)))
        self.assertFalse(youtube.acceptable({}, {}))

    def test_yt_edition_names(self):
        self.assertEqual(common.split_episode("xradio-2026-10-28-yt-youtube"),
                         ("xradio-2026-10-28-yt", "2026-10-28", "yt", "youtube"))
        self.assertEqual(common.split_episode("xradio-2026-10-28-yt-conflicts")[3], "conflicts")

    def test_yt_top_up_prefers_empty_topics_and_new_channels(self):
        v = lambda i, channel, topic: {"id": i, "channel": channel, "topic": topic}
        chosen = [v("a", "APT", "Iran")]
        extra = [v("b", "APT", "Ukraine"), v("c", "BBC", "Iran"), v("d", "DW", "Ukraine"), v("e", "PBS", "Ukraine")]
        self.assertEqual([x["id"] for x in youtube.top_up(chosen, extra, 3)], ["d", "e"])
        self.assertEqual(len(chosen), 3)
        self.assertEqual(youtube.top_up(chosen, extra, 0), [])

    def test_yt_trusted_candidates_match_titles_and_allow_short_clips(self):
        now = dt.datetime(2026, 11, 2, tzinfo=dt.timezone.utc)
        rec = lambda i, title, secs: {"id": i, "snippet": {"title": title, "channelTitle": "BBC News",
                                                          "publishedAt": "2026-11-01T12:00:00Z"},
                                      "contentDetails": {"duration": "PT%dS" % secs}, "statistics": {"viewCount": "9"}}
        uploads = [rec("a", "Iran talks resume", 150), rec("b", "Weather in Leeds", 150), rec("c", "Iran clip", 30)]
        yt = {"trusted_min_minutes": 2, "video_min_minutes": 3, "video_max_minutes": 10}
        found = youtube.trusted_candidates(yt, {"match": "iran", "days": 3}, uploads, now, {})
        self.assertEqual([v["id"] for v in found], ["a"])
        self.assertEqual(youtube.trusted_candidates(yt, {"days": 3}, uploads, now, {}), [])

    def test_yt_shows(self):
        old = {"youtube": {"max_minutes": 40, "topics": [{"title": "Space"}]}}
        self.assertEqual(youtube.youtube_shows(old), [{"id": "youtube", "name": "YouTube", "max_minutes": 40,
                                                       "topics": [{"title": "Space"}]}])
        shows = youtube.youtube_shows(common.load_config())
        self.assertEqual(len({s["id"] for s in shows}), len(shows))
        for s in shows:
            self.assertTrue(common.split_episode(os.path.basename(youtube.show_base(s, dt.datetime(2026, 11, 1)))))
            self.assertTrue(s["name"] and s["topics"] and all(t.get("query") for t in s["topics"]))


class WebServer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="xradio-web-")
        self.patches = [mock.patch.object(web, "EPISODES", self.tmp),
                        mock.patch.object(web.Handler, "log_message", lambda *a: None)]
        for p in self.patches:
            p.start()
        with open(os.path.join(self.tmp, "a.mp3"), "wb") as f:
            f.write(bytes(range(256)) * 4)
        self.server = web.http.server.ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        salt = "00" * 16
        self.server.passcode, self.server.secret = salt + "$" + web.hash_passcode("right-code", salt), "s" * 64
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d/xradio" % self.server.server_port
        token = web.hmac.new(self.server.secret.encode(), b"signed-in", "sha256").hexdigest()
        self.cookie = {"Cookie": "xradio=" + token}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp)

    def get(self, path, headers=None):
        req = urllib.request.Request(self.url + path, headers=dict(self.cookie, **(headers or {})))
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def test_ranges(self):
        status, headers, body = self.get("/media/a.mp3", {"Range": "bytes=10-19"})
        self.assertEqual((status, body, headers["Content-Range"]), (206, bytes(range(10, 20)), "bytes 10-19/1024"))
        self.assertEqual(self.get("/media/a.mp3", {"Range": "bytes=-4"})[2], bytes(range(252, 256)))
        self.assertEqual(self.get("/media/a.mp3", {"Range": "bytes=5000-"})[0], 416)
        self.assertEqual(len(self.get("/media/a.mp3")[2]), 1024)

    def test_sign_in_and_paths(self):
        self.cookie = {}
        self.assertEqual(self.get("/api/shows")[0], 401)
        self.assertIn(b"Passcode", self.get("/")[2])
        self.assertEqual(self.get("/media/a.mp3")[0], 401)
        req = urllib.request.Request(self.url + "/login", data=b"passcode=wrong", method="POST")
        with mock.patch.object(web.time, "sleep"), urllib.request.urlopen(req) as r:
            self.assertIn(b"didn't work", r.read())

    def test_no_escape_from_episodes(self):
        self.assertEqual(self.get("/media/..%2Fcommon.py")[0], 404)
        self.assertEqual(self.get("/media/a.txt")[0], 404)


# ---------- on demand ----------

def fake_ondemand_grok(cfg, prompt, tools=None):
    """Expert scans: each group finds the shared story (and one of its own); the merge joins them; writing
    returns a two-story script."""
    if prompt.startswith("You are scanning"):
        group = tools[0]["allowed_x_handles"]
        data = {"stories": [{"headline": "Big launch", "summary": "A lab launched a model.", "experts": group[:3],
                             "posts": [STORY_POST % len(group)]},
                            {"headline": "Small thing %d" % len(group), "summary": "Minor.", "experts": group[:1], "posts": []}]}
        return "```json\n%s\n```" % json.dumps(data), [], {"x_posts_fetched": 40}
    if prompt.startswith("Below are news stories"):
        n = prompt.count("\n") - prompt.split("Stories:", 1)[1].count("\n") + 1
        items = [l.split(".", 1)[0] for l in prompt.split("Stories:\n", 1)[1].splitlines()]
        big = [int(i) for i, l in zip(items, prompt.split("Stories:\n", 1)[1].splitlines()) if "Big launch" in l]
        rest = [[int(i)] for i, l in zip(items, prompt.split("Stories:\n", 1)[1].splitlines()) if "Big launch" not in l]
        groups = [{"headline": "Big launch", "items": big}] + [{"headline": "Other", "items": r} for r in rest]
        return "```json\n%s\n```" % json.dumps({"groups": groups}), [], {}
    SENT_PROMPTS.append(prompt)
    data = {"script": "Hello.\n[[STORY 1]]\nOne.\n[[STORY 2]]\nTwo.\n[[STORY 2]]\nAgain.",
            "stories": [{"headline": "First", "credibility": "confirmed", "posts": [STORY_POST % 1]},
                        {"headline": "Second", "credibility": "confirmed", "posts": []}]}
    return "```json\n%s\n```" % json.dumps(data), [], {"x_posts_fetched": 20}


def aligned_feed(now):
    """A small Aligned News feed: two fresh stories and one from last week."""
    item = """<item><title>%s</title><link>https://x.com/%s/status/%d</link><description>%s</description>
      <author>%s</author><pubDate>%s</pubDate><category>companies</category></item>"""
    rows = [("Lab ships a new model &amp; tools", "LabOne", 11, "It is out today.", "Lab One", now - dt.timedelta(hours=2)),
            ("Chip maker names a CEO", "ChipCo", 12, "A new boss.", "ChipCo", now - dt.timedelta(hours=20)),
            ("Old story", "Someone", 13, "Last week.", "Someone", now - dt.timedelta(days=6))]
    return """<?xml version="1.0"?><rss version="2.0"><channel><title>Aligned</title>%s</channel></rss>""" % "".join(
        item % (h, who, n, d, a, email.utils.format_datetime(w)) for h, who, n, d, a, w in rows)


ALIGNED_FEED = aligned_feed(dt.datetime.now(dt.timezone.utc))


class Aligned(unittest.TestCase):
    def test_feed_is_read_and_filtered_by_age(self):
        stories = aligned.recent(24, text=ALIGNED_FEED)
        self.assertEqual([s["headline"] for s in stories], ["Lab ships a new model & tools", "Chip maker names a CEO"])
        self.assertEqual(stories[0]["handle"], "LabOne")
        self.assertEqual(len(aligned.recent(24 * 7, text=ALIGNED_FEED)), 3)
        self.assertEqual(aligned.recent(24, text="not xml"), [])
        self.assertIn("post: https://x.com/LabOne/status/11", aligned.listing(stories))

    def test_ai_segment_gets_leads_and_can_read_their_posts(self):
        cfg = {"show_name": "XRadio"}
        seg = {"title": "Artificial intelligence", "focus": "AI", "handles": ["h%d" % i for i in range(12)] + ["ChipCo"],
               "leads": "aligned"}
        with mock.patch.object(aligned, "fetch", lambda *a, **k: ALIGNED_FEED), redirect_stdout(io.StringIO()):
            prompt, tools = xradio.segment_request(cfg, seg, "important", "2026-11-23", "2026-11-25", 300, [], None)
            plain, plain_tools = xradio.segment_request(cfg, dict(seg, leads=""), "important", "2026-11-23", "2026-11-25",
                                                         300, [], None)
        self.assertIn("Aligned News", prompt)
        self.assertIn("Lab ships a new model & tools", prompt)
        self.assertNotIn("Old story", prompt)
        self.assertEqual(tools[0]["allowed_x_handles"][-1], "LabOne")  # ChipCo was already there: no repeat
        self.assertEqual(len(tools[0]["allowed_x_handles"]), 14)
        self.assertNotIn("Aligned News", plain)
        self.assertEqual(len(plain_tools[0]["allowed_x_handles"]), 13)


class OnDemand(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="xradio-od-")
        with open(os.path.join(common.HERE, "config.json")) as f:
            self.cfg = json.load(f)
        self.cfg["voice"] = {"engine": "grok", "voice_id": "leo"}
        self.cfg["ondemand"]["topics"] = [{"id": "ai", "title": "The AI labs", "focus": "AI news",
                                           "experts": ["a%d" % i for i in range(45)]}]
        self.patches = [mock.patch.object(m, "EPISODES", self.tmp) for m in (ondemand, web)]
        self.patches += [mock.patch.object(ondemand, k, os.path.join(self.tmp, v)) for k, v in
                         (("SPEND", "spend.json"), ("JOBS", "jobs.json"), ("LOCK", "od.lock"))]
        self.patches += [mock.patch.object(ondemand, "grok", fake_ondemand_grok), mock.patch.object(voice, "call", fake_call),
                         mock.patch.object(slides, "post_data", fake_post),
                         mock.patch.object(slides, "save_picture", lambda url, path: False),
                         mock.patch.object(ondemand, "load_config", lambda: json.loads(json.dumps(self.cfg))),
                         mock.patch.object(web, "load_config", lambda: json.loads(json.dumps(self.cfg))),
                         mock.patch.object(ondemand, "load_env", lambda: None),
                         mock.patch.dict(os.environ, {"XAI_API_KEY": "test"})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp)

    def test_experts_are_searched_20_at_a_time_and_rank_stories(self):
        usage = {"posts": 0, "profiles": 0}
        topic = self.cfg["ondemand"]["topics"][0]
        with redirect_stdout(io.StringIO()):
            found = ondemand.scan_experts(self.cfg, topic, "AI", "2026-11-23", "2026-11-25", usage)
            ranked = ondemand.rank_stories(self.cfg, found, 5, usage)
        self.assertEqual(usage["posts"], 3 * 40)  # 45 experts: groups of 20, 20 and 5
        self.assertEqual(ranked[0]["headline"], "Big launch")
        self.assertEqual(len(ranked[0]["experts"]), 9)  # 3 different experts from each group
        self.assertTrue(all(len(r["experts"]) <= len(ranked[0]["experts"]) for r in ranked))

    def test_topic_show_is_made_and_listed(self):
        SENT_PROMPTS.clear()
        with redirect_stdout(io.StringIO()):
            ondemand.run_job("topic", ["ai"])
        jobs = ondemand.read_json(ondemand.JOBS, [])
        self.assertEqual(jobs[-1]["state"], "ready")
        sid = jobs[-1]["show"]
        self.assertTrue(re.fullmatch(r"xradio-\d{4}-\d\d-\d\d-od-t\d{6}", sid), sid)
        self.assertEqual(common.split_episode(sid)[2:], ("od", sid.rsplit("-", 1)[1]))
        show = web.read_show(sid)
        self.assertEqual([st["n"] for st in show["stories"]], [0, 1, 2])  # the repeated marker was dropped
        self.assertEqual(show["stories"][1]["segment"], "9 experts")
        self.assertIn("Big launch (9 experts", SENT_PROMPTS[-1])
        usd, shows = ondemand.spent_today()
        self.assertEqual(shows, 1)
        self.assertAlmostEqual(usd, round((3 * 40 + 20) * ondemand.PRICE_PER_POST + ondemand.EXTRA_PER_SHOW, 2))

    def test_daily_limit_and_one_at_a_time(self):
        self.assertIsNone(ondemand.can_start(self.cfg))
        ondemand.write_json(ondemand.SPEND, {ondemand.today_key(): {"usd": 5.01, "shows": 3}})
        self.assertIn("limit", ondemand.can_start(self.cfg))
        ondemand.write_json(ondemand.SPEND, {})
        ondemand.record_job("j1", state="making", started=dt.datetime.now().isoformat(timespec="seconds"))
        self.assertIn("already", ondemand.can_start(self.cfg))
        ondemand.record_job("j1", started=(dt.datetime.now() - dt.timedelta(minutes=30)).isoformat(timespec="seconds"))
        self.assertIsNone(ondemand.can_start(self.cfg))  # a job silent for 30 minutes died
        self.assertEqual(ondemand.recent_jobs()[0]["state"], "failed")

    def test_deeper_uses_the_story(self):
        with redirect_stdout(io.StringIO()):
            ondemand.run_job("topic", ["ai"])
            first = ondemand.read_json(ondemand.JOBS, [])[-1]["show"]
            SENT_PROMPTS.clear()
            real, later = dt.datetime, dt.datetime.now() + dt.timedelta(seconds=5)
            with mock.patch.object(ondemand.dt, "datetime", mock.Mock(now=lambda: later, fromisoformat=real.fromisoformat)):
                ondemand.run_job("deeper", [first, "2"])
        self.assertIn("Story: Second", SENT_PROMPTS[-1])
        last = ondemand.read_json(ondemand.JOBS, [])[-1]
        self.assertTrue(web.read_show(last["show"])["title"].startswith("Deeper: Second"))

    def test_start_show_checks_input_and_starts_one_job(self):
        with mock.patch.object(web.subprocess, "Popen") as popen:
            self.assertEqual(web.start_show({"kind": "ask", "text": "  "})[0], 400)
            self.assertEqual(web.start_show({"kind": "topic", "topic": "nope"})[0], 400)
            self.assertEqual(web.start_show({"kind": "deeper", "show": "../x", "n": 1})[0], 400)
            code, reply = web.start_show({"kind": "ask", "text": "RV parks\nin Texas"})
            self.assertEqual((code, reply["label"]), (200, "RV parks in Texas"))
            self.assertEqual(popen.call_args[0][0][-2:], ["ask", "RV parks in Texas"])
            self.assertEqual(web.start_show({"kind": "topic", "topic": "ai"})[0], 409)  # one at a time
        state = web.ondemand_state()
        self.assertEqual(state["topics"][0], {"id": "ai", "title": "The AI labs", "experts": 45, "index": ""})
        self.assertEqual(state["jobs"][0]["state"], "making")

    def test_a_failed_api_call_is_reported(self):
        def broken(cfg, prompt, tools=None):
            sys.exit("POST https://api.x.ai/v1/responses failed (500): oops")
        with mock.patch.object(ondemand, "grok", broken), redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            ondemand.run_job("ask", ["RV parks"])
        job = ondemand.recent_jobs()[-1]
        self.assertEqual(job["state"], "failed")
        self.assertIn("failed (500)", job["error"])

    def test_missing_story_markers_are_added(self):
        def no_markers(cfg, prompt, tools=None):
            if prompt.startswith("Below is a radio script"):
                return "Hello.\n[[STORY 1]]\nOne is here.\n[[STORY 2]]\nTwo is here.", [], {}
            data = {"script": "Hello.\nOne is here.\nTwo is here.",
                    "stories": [{"headline": "One"}, {"headline": "Two"}]}
            return "```json\n%s\n```" % json.dumps(data), [], {}
        with mock.patch.object(ondemand, "grok", no_markers), redirect_stdout(io.StringIO()):
            script, stories = ondemand.write_story_list(self.cfg, "x", [], {"posts": 0, "profiles": 0})
        self.assertEqual(common.STORY_RE.findall(script), ["1", "2"])

        def rewrites(cfg, prompt, tools=None):  # a reply that changes the words is not used
            if prompt.startswith("Below is a radio script"):
                return "[[STORY 1]] Something else entirely, much longer than before.", [], {}
            return no_markers(cfg, prompt, tools)
        with mock.patch.object(ondemand, "grok", rewrites), redirect_stdout(io.StringIO()):
            script, _ = ondemand.write_story_list(self.cfg, "x", [], {"posts": 0, "profiles": 0})
        self.assertEqual(script, "Hello.\nOne is here.\nTwo is here.")

    def test_aligned_topic_picks_from_the_feed(self):
        self.cfg["ondemand"]["topics"].append({"id": "aligned", "title": "Aligned News AI", "index": "aligned", "days": 3})
        SENT_PROMPTS.clear()
        with mock.patch.object(aligned, "fetch", lambda *a, **k: ALIGNED_FEED), redirect_stdout(io.StringIO()):
            ondemand.run_job("topic", ["aligned"])
        job = ondemand.read_json(ondemand.JOBS, [])[-1]
        self.assertEqual(job["state"], "ready")
        self.assertEqual(len(SENT_PROMPTS), 1)  # no expert scans: one writing call
        self.assertIn("Chip maker names a CEO", SENT_PROMPTS[0])
        self.assertNotIn("Old story", SENT_PROMPTS[0])
        show = web.read_show(job["show"])
        self.assertEqual(show["stories"][1]["segment"], "Aligned News")
        self.assertIsNone(ondemand.match_topic(self.cfg, "space news"))  # "news" doesn't pick the Aligned topic
        with mock.patch.object(aligned, "fetch", lambda *a, **k: ""), redirect_stdout(io.StringIO()), \
                self.assertRaises(RuntimeError):
            ondemand.run_job("topic", ["aligned"])
        self.assertEqual(ondemand.read_json(ondemand.JOBS, [])[-1]["state"], "failed")

    def test_typed_topic_uses_matching_experts(self):
        self.assertEqual(ondemand.match_topic(self.cfg, "what are the AI labs doing")["id"], "ai")
        self.assertIsNone(ondemand.match_topic(self.cfg, "RV parks in Texas"))


class GrokRequests(unittest.TestCase):
    """Cheaper Grok: research and writing models, a cap on search rounds, and a usage log with no keys."""

    def run_grok(self, cfg, tools):
        sent = {}

        def fake(method, url, headers, body=None, timeout=300):
            sent.update(body)
            return json.dumps({"output": [{"type": "message", "content": [{"type": "output_text", "text": "hi"}]}],
                               "usage": {"input_tokens": 250000, "input_tokens_details": {"cached_tokens": 50000},
                                         "output_tokens": 1000, "server_side_tool_usage_details": {"x_posts_fetched": 40}}}).encode()
        log = os.path.join(self.tmp, "usage.jsonl")
        with mock.patch.object(common, "call", fake), mock.patch.object(common, "USAGE_LOG", log), \
                mock.patch.dict(os.environ, {"XAI_API_KEY": "xai-test-0000"}), redirect_stdout(io.StringIO()) as out:
            text, _, usage = common.grok(cfg, "prompt", tools)
        with open(log) as f:
            row = json.loads(f.readlines()[-1])
        return sent, row, usage, out.getvalue()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_research_and_writing_models(self):
        cfg = {"grok_model": "grok-4.7", "research_model": "grok-4.20-0309-non-reasoning",
               "writing_model": "grok-4.3", "max_turns": 3}
        sent, row, usage, out = self.run_grok(cfg, [{"type": "x_search"}])
        self.assertEqual((sent["model"], sent["max_turns"]), ("grok-4.20-0309-non-reasoning", 3))
        self.assertEqual(usage["x_posts_fetched"], 40)
        self.assertIn("double-price", out)
        # 200k fresh at $1.25 + 50k cached at $0.20 + 1k out at $2.50, doubled, plus 40 posts at half a cent
        self.assertAlmostEqual(row["usd"], 2 * (0.25 + 0.01 + 0.0025) + 0.20, places=3)
        self.assertNotIn("xai-test", json.dumps(row))
        sent, row, _, _ = self.run_grok(cfg, None)
        self.assertEqual(sent["model"], "grok-4.3")
        self.assertNotIn("max_turns", sent)

    def test_old_config_still_works(self):
        sent, _, _, _ = self.run_grok({"grok_model": "grok-4.7"}, [{"type": "x_search"}])
        self.assertEqual(sent["model"], "grok-4.7")
        self.assertNotIn("max_turns", sent)

    def test_afternoon_searches_only_today(self):
        seen = []

        def fake(cfg, prompt, tools=None):
            seen.append(tools[0]["from_date"] if tools else None)
            return '{"script": "x", "stories": []}', [], {}
        cfg = {"show_name": "X", "target_minutes": 5, "words_per_minute": 150,
               "segments": [{"title": "Top", "words": 100, "focus": "news", "handles": ["AP"]}]}
        for hour, day in ((7, "2026-12-04"), (16, "2026-12-05")):
            seen.clear()
            with mock.patch.object(xradio, "grok", fake), redirect_stdout(io.StringIO()):
                xradio.build_script(cfg, dt.datetime(2026, 12, 5, hour), "important")
            self.assertEqual(seen[0], day)

    def test_joining_keeps_story_markers(self):
        """Dec 6, 2026: the cheap model turned every [[STORY n]] into [[BREAK]]; join again, then fall back."""
        seg = ('{"script": "[[STORY 1]]\\nOne.\\n[[STORY 2]]\\nTwo.", '
               '"stories": [{"headline": "A"}, {"headline": "B"}]}')
        cfg = {"show_name": "X", "target_minutes": 5, "words_per_minute": 150, "grok_model": "big",
               "writing_model": "cheap",
               "segments": [{"title": "Top", "words": 100, "focus": "news", "handles": ["AP"]},
                            {"title": "World", "words": 100, "focus": "news", "handles": ["AP"]}]}
        for big_keeps, want in ((True, "Hello [[STORY 1]] [[STORY 2]] [[STORY 3]] [[STORY 4]]"),
                                (False, "[[STORY 1]]\nOne.\n[[STORY 2]]\nTwo.\n\n[[BREAK]]\n\n"
                                        "[[STORY 3]]\nOne.\n[[STORY 4]]\nTwo.")):
            def fake(c, prompt, tools=None):
                if tools:
                    return seg, [], {}
                if c.get("writing_model") == "big" and big_keeps:
                    return "Hello [[STORY 1]] [[STORY 2]] [[STORY 3]] [[STORY 4]]", [], {}
                return "Hello [[BREAK]] one [[BREAK]] two [[STORY 1]]", [], {}
            with mock.patch.object(xradio, "grok", fake), redirect_stdout(io.StringIO()):
                script = xradio.build_script(cfg, dt.datetime(2026, 12, 6, 7), "important")[0]
            self.assertEqual(script, want)
        self.assertFalse(xradio.markers_lost("[[STORY 1]] [[STORY 3]]", 4))
        self.assertTrue(xradio.markers_lost("[[STORY 1]]", 4))


if __name__ == "__main__":
    unittest.main(verbosity=1, argv=sys.argv[:1] + sys.argv[1:])
