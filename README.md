# XRadio

A personal 10–15 minute daily news show built from X posts, read by an ElevenLabs voice.

How it works: for each segment in `config.json`, Grok searches X (limited to that segment's
trusted accounts, last 24 hours), checks replies and Community Notes, and writes a short
spoken script. A final Grok pass joins the segments into one show, and ElevenLabs voices it.

## Setup (once)

1. Put your xAI and ElevenLabs API keys in `.env`.
2. List voices and pick one:

   ```
   python3 xradio.py voices
   python3 xradio.py sample "Voice Name"
   python3 xradio.py use "Voice Name"
   ```

## Make an episode

```
python3 xradio.py episode
```

Output in `episodes/`:
- `xradio-YYYY-MM-DD.mp3`: the show
- `xradio-YYYY-MM-DD.md`: the script plus sources and a credibility note for each story

`python3 xradio.py episode --script-only` writes the script without using voice credits.

## The parts

`python3 xradio.py program` (run by the Spark at 7 AM and 4 PM) builds:

- Part 1, Top Stories: hard news from trusted accounts (`segments`)
- Part 2, The Debate: what people on X are arguing about (`debate_segments`), skipping Part 1's stories
- Part 3, Culture Wars, on the editions in `culture_editions` (4 PM): the day's most heated culture-war
  fights, analyzed (`culture_segments`, `culture_minutes`), skipping Parts 1 and 2. It also searches the
  web for the side of a lopsided fight that is quiet on X, and uses its own voice (`culture_voice`, Grok Leo).

## Slideshow web page (for the Tesla browser)

With `"slideshow": true` in `config.json`, every episode also saves photos from its stories' posts
(post photos, link-card pictures, and stills from video posts via ffmpeg) in `episodes/NAME-slides/`,
plus `episodes/NAME.slides.json` with each story's start and end in the audio.

`web.py` serves the page: the newest shows, with photos changing as each story is read.

```
python3 web.py passcode     # choose the page's passcode (stored as a hash in .env)
python3 web.py              # serve on 127.0.0.1:8766
```

On the Spark it runs as the user service `xradio-web`, published by Tailscale Funnel at
https://spark-657e.tail01f98a.ts.net/xradio/ (Funnel strips `/xradio`; the pages use `<base href="/xradio/">`).

## Public pages: PartyLine for X

`public.py` makes a public page for each edition (both parts' audio, every story with its rating,
fact-check line and the original posts embedded the way X provides) and publishes the last 7 days
to GitHub Pages: https://jpaulgrayson.github.io/partyline/ (repo JPaulGrayson/partyline; the Spark
pushes with its own deploy key, host alias `github-partyline`). Each publish replaces the branch with one
commit, but Git keeps `site-repo.git/` between runs so it uploads only the new shows, not the whole week. `python3 xradio.py program` runs
this after each show, then drafts up to 3 quote posts for people featured in it.

```
python3 public.py publish                    # rebuild and upload the site
python3 public.py drafts xradio-DATE-am      # suggested quote posts for one edition
```

The drafts appear on the private page's "Suggested posts" screen (`/xradio/posts`). Paul posts them
by hand: X's automation rules don't allow automated replies or mentions to people who haven't opted in.
Settings: "public" in `config.json`.

## The code

| File | What it does |
| --- | --- |
| `xradio.py` | the commands, and how each part's script is researched, assembled and voiced |
| `prompts.py` | everything Grok is asked: house style, credibility labels, each part's prompt |
| `voice.py` | ElevenLabs and Grok voices, MP3 joining and story timing |
| `slides.py` | photos for the slideshow, from X's embed service (and ffmpeg for video stills) |
| `public.py` | PartyLine for X pages and suggested posts |
| `web.py`, `web/index.html` | the passcode-protected car page |
| `transistor.py` | podcast upload |
| `common.py` | folders, settings, keys, network retries, Grok, edition names |
| `tests.py` | `python3 tests.py`: runs a whole fake program (no keys, no cost) plus unit tests |

The code is in a local Git repository on the Mac (`git log` shows its history); the Spark gets a copy.

## Customize

Edit `config.json`: segments (title, focus, word count, up to 20 X accounts each), show length,
Grok model, and voice settings (stability, style, speed).

Earlier prototype (2025, Tesla web app): github.com/JPaulGrayson/XAIRadio

## XRadio YouTube (private pilot)

`python3 youtube.py` builds a private show from recent YouTube videos for the car page: one video per topic
in `"youtube"` in config.json, each checked by Grok for being on topic, fresh (not old material with a new
cover) and credible (strict for health), then played in full with stills wherever the picture changes and a
short spoken introduction (Part 3's voice). `--picks` only picks and prints. It needs `YOUTUBE_API_KEY` in
.env and yt-dlp (on the Spark: ~/yt-venv). It is never published to PartyLine. Not on a timer yet.
