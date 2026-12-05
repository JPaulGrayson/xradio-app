# XRadio xAI cost audit — Dec 5, 2026

**Status: proposal only. Nothing is deployed or committed.** The patch is in `review/xai-cost-patch.diff`. It was tested in a scratch copy: all 39 tests pass, 3 of them new.

## Short version

- **It is XRadio.** About 2,250 X posts a day come from the two scheduled shows, at 7 AM and 4 PM. That is 67.6K posts in the logs for Nov 5 to Dec 4, which matches your 63.4K. On-demand shows added only about 950 posts in 30 days.
- **There is no polling loop.** X posts are not fetched by our code. Each show segment sends one request to Grok with the `x_search` tool, and Grok searches X for itself, round after round, on xAI's servers. Every post it reads is billed.
- **Why the prompts get long:** our own prompts are short and already stateless. Each request is one message with no history, and the biggest template is under 2,500 characters. The long context builds up inside xAI's search loop. Every search round re-sends everything found so far, so after about 10 rounds a request passes 200K tokens and all of its tokens bill at double price.
  - Your ~394 requests a day against our ~25 calls a day fits this: roughly 13–15 server-side rounds per call.
- **Fix:** cap the search rounds at 3, use the cheaper non-reasoning Grok for both searching and writing, and search only today's posts for the 4 PM show. The voice is untouched.

## Findings (file:line in `~/Documents/XRadio`; the Mac and Spark copies are identical)

1. **Schedule.** The timers `xradio.timer` (07:00 and 16:00) and `xradio-youtube.timer` (16:20) are the only schedules, all America/Chicago. On-demand shows run only when you press the button, with a $5/day cap. So the "refresh only on schedule or on demand" rule is already true.
2. **Per show: 9 search requests.** 4 Part 1 segments run with trusted-handle lists (`xradio.py:131`), and 5 Debate segments search all of X (`xradio.py:112`). Each one calls Grok at `xradio.py:161`. One assembly call with no search follows (`xradio.py:182`).
   - Posts per run are about 345–475 for Part 1 and 570–775 for the Debate.
3. **No limit on search rounds.** The request body at `common.py:136` sets only the model and tools, so xAI's default cap applies. That cap isn't published, and judging by the request count it is high.
4. **Search window.** The window starts "yesterday" at `xradio.py:146`. X search dates are UTC, so each show searches up to about 40 hours of posts. The 4 PM show re-reads what the 7 AM show already covered.
5. **Model.** Every call uses `grok_model: grok-4.7` (`config.json:7`), a reasoning model. Its thinking produced your 13.5M reasoning tokens, billed as output at $6/M, or $12/M in the double tier.
6. **No token logging.** `common.py:152` keeps only the post counts. Token use was never recorded, which is why this audit has to estimate.
7. **Post-ID caching and dedup:** I didn't add this, because it can't save money here. xAI fetches and bills the posts inside its own search before our code sees any IDs. Dedup of stories between shows already exists: the afternoon show gets the morning headlines, and the Debate gets Part 1's.
   - The only real ways to cap posts are fewer search rounds, narrower dates and the handle lists. The patch uses the first two.
8. **Prices** (checked today on docs.x.ai/developers/pricing):
   - grok-4.7 costs $2.00 in, $0.50 cached and $6.00 out per million tokens.
   - grok-4.20-0309-non-reasoning costs $1.25, $0.20 and $2.50.
   - Both double for the **whole request** once the prompt reaches **200K** tokens. You mentioned 128K, but the docs now say 200K.
   - X Search costs $5 per 1,000 posts and $10 per 1,000 profiles.
9. **Other users of the key.**
   - Quack's xai.key was the shared key, but every Quack service has been stopped since Dec 2.
   - Turai (running) also calls xAI, with `grok-4-0709` plus TTS, from its own `~/turai/app/.env`. Its log shows no Grok activity in 30 days.
   - I was not allowed to compare key values, even without printing them. The xAI console's API-keys page shows usage per key if you want to confirm.
   - About $51 of the $865 is outside X posts, tokens and TTS. It may be web-search calls, profile fetches or Quack's November use. The console's usage breakdown would show which.

## The patch (`review/xai-cost-patch.diff`)

- `common.py`:
  - Searching uses `research_model` and writing uses `writing_model`. Both fall back to `grok_model`, so deleting the new config lines undoes the change.
  - Search requests send `max_turns` (3).
  - Every request writes one line to `episodes/xai-usage.jsonl` with model, prompt, cached, output and reasoning tokens, posts and estimated dollars. No keys are written.
  - A note is printed if a request ever reaches the double-price tier.
- `prompts.py`: a "search budget" line asks Grok to use at most N well-aimed searches, where N is the cap.
- `xradio.py`:
  - The 4 PM show searches from today (UTC midnight, which is 6 PM Central last night). The 7 AM show still looks back to yesterday.
  - `keys` checks all configured models.
- `config.json`: `research_model` and `writing_model` are set to `grok-4.20-0309-non-reasoning`, and `max_turns` is set to 3.
- `tests.py`: 3 new tests cover the model choice, the turn cap, the cost math, the usage log having no key, and the 7 AM/4 PM dates.
- Voice: unchanged (Grok Leo).

## Cost estimate (30 days)

| | Now (your figures) | After (estimate) |
|---|---|---|
| X posts | $316 (63.4K) | $60–150 (about 400–1,000 a day) |
| Grok tokens | $479 | $25–45 |
| TTS voice | $18.66 | $18.66 (unchanged) |
| Other (web search, profiles, …) | ~$51 | ~$10–50 |
| **Total** | **$865** | **about $115–265 (a 70–87% cut)** |

How I estimated the tokens:
- Reasoning tokens go to zero, which saves about $150.
- The input price drops 37%, and nothing reaches the double tier.
- With 3 rounds instead of about 13, the re-sent context falls several-fold. I assumed a 4× cut, which is conservative.

The weak spot is X posts. I can't know how many posts Grok reads per search until we measure. If 3 rounds still read about 50 posts a segment, we land at about 70%.

Two extra steps would reach 85% or more:
- (a) set `max_turns` to 2, which is a one-line config change;
- (b) research the 5 Debate segments in one search request instead of 5. Today they read the most posts. This is a bigger change that I can write on request.

## Quality trade-offs

- **Non-reasoning model.** The scripts should read the same. The weaker spots are the credibility ratings and story choice in the research step, where grok-4.7's reasoning helped.
  - If the shows get sloppier, set only `research_model` back to `grok-4.7`. That keeps most of the savings, because the turn cap still stops the double-price tier.
- **3 search rounds.** Each segment draws on fewer posts, so you'd hear slightly fewer fringe stories, with the big stories intact. Part 1 already limits itself to trusted accounts.
- **4 PM window.** Stories from before 6 PM last night are left out of the afternoon show. The morning show covered them.
- **Local Qwen on the Spark:** not worth it. The writing step (assembly) will cost about $1 a month on the cheap Grok. The search steps need Grok's `x_search`, which Qwen can't do. It would also break your Grok-first rule.

## Proposed rollout (only after your yes)

1. Copy the 5 files to the Spark, backing up the current ones as `*.before-cost-20261205.*`. Run `python3 tests.py` there.
2. Let the next scheduled show run, then read `episodes/xai-usage.jsonl` for real tokens, posts and dollars. Listen to that show.
3. If posts are still high, set `max_turns` to 2 or merge the Debate searches.

To undo: restore the backups, or delete the 3 new config lines.
