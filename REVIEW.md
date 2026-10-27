# XRadio code review, October 26, 2026

What I found, and what was fixed in the refactor. The refactor didn't change how the show sounds:
a check confirmed that every prompt and search setting sent to Grok is identical to before, for all
three parts and the one-off editions.

## Bugs (fixed)

1. **Downloads weren't retried, only connections.** If the network dropped while an answer was coming
   back (a 15 MB voice reply, for example), the run crashed. That happened in every API call. Now the
   download is retried too.
2. **One slow post could cost the whole slideshow.** After its 8 minutes of retries, a timeout from X's embed service
   wasn't caught, so every photo for that episode was lost. A rate limit (HTTP 429) could
   also stall the run for about 8 minutes per post. Photos and post lookups now use two short retries, and failures are
   skipped.
3. **Re-voicing a Part 3 script used Daniel.** `xradio.py voice …-culture.md` ignored `culture_voice`, so
   it spent ElevenLabs credits on the wrong voice.
4. **A failed run did all the research again.** If voicing failed after the script was written, the
   automatic retry ran the research again from the start, paying about $3–4 in X search per part. It now voices the saved script.
5. **The ElevenLabs credit check could be wrong.** It counted Parts 1 and 2 even when a re-run had already voiced them, and
   would have missed Part 3 if Part 3 ever used ElevenLabs.
6. **Repeated or invented story markers.** If the editor repeated `[[STORY n]]` or invented one, the
   slideshow got duplicate or blank stories. Each story now keeps only its first marker.
7. **ElevenLabs chunks could reach about 5,000 characters** instead of the intended 2,500.
8. **Car page:**
   - A photo that failed to load was requested again 4 times a second, without end.
   - Switching shows quickly could jump to the previous show's saved position.
   - Photos due next were re-requested on every tick.
   - A bad reply from the server left the page stuck.
9. **Smaller fixes:**
   - Part 2's closing line now works out from the settings whether Part 3 is coming.
   - `sample` no longer crashes on the Spark, which has no `open` command.
   - A bad `Content-Length` no longer crashes the login.
   - Wrong-ranking errors name the right word.

## Performance (fixed)

- **PartyLine uploaded the whole week's audio on every publish.** That's about 35 MB per edition, so about
  500 MB twice a day once 7 days build up. The publishing repository is now kept between runs, so Git
  uploads only what GitHub doesn't have: the new edition.
- **PartyLine looked up every post one at a time, twice.** About 1,700 sequential lookups per publish
  at 7 days. The suggested-posts step then looked them up again. Lookups now run 8 at a time and are remembered
  for the rest of the run: today's 214 posts took 7 seconds.
- **PartyLine audio is hard-linked instead of copied**, so it takes no extra disk space.
- **Slideshow photos are collected 4 stories at a time**, so a 21-story part takes 18 seconds.

## Design (refactored)

- `xradio.py` was 1,070 lines mixing prompts, the network, voices, MP3 parsing, photo scraping,
  podcast upload and commands. It's now split by job; see "The code" in README.md.
- Each part's differences used to be spread across ternaries in four files, plus a regex in the page.
  They're now one table (`OPINION_PARTS`) and one part order (`common.PROGRAM`).
- Edition naming ("am"/"pm", file names) was repeated six times; it's now in `common.py`.
- `.env` was read three different ways; now there's one.
- Files the web page reads (`.slides.json`, `.stories.json`, `.mp3`) are written in one step, so a
  half-written file is never served.
- There were no tests. `tests.py` runs a whole afternoon program (Parts 1–3, a re-run, the public site,
  suggested posts, the car page's show list) with stand-ins for Grok and the voices, plus unit tests and
  web server tests. It needs no keys and costs nothing.
- The code had no version control; copies on the Mac and Spark were kept in sync by hand, with `.bak`
  files. It's now a local Git repository on the Mac.

## Left as is (worth knowing)

- **Login lockout is shared by everyone.** 10 wrong passcodes from anyone lock everyone out for 10
  minutes. Behind Tailscale Funnel every request appears to come from the same address, so it can't be
  done per visitor. It's low risk for a private page.
- **Retries on Grok after a timeout can bill twice.** That's rare, and better than losing the show.
- **`culture_segments` use `"words": 1`** to split Part 3 evenly. It works, but it reads oddly. Part 3
  came out at 2,092 words today (about 13 minutes at the usual pace; Leo reads faster).
- **Prompts and the page's design** were not reviewed for content, only for code.
