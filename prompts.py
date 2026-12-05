"""What XRadio asks Grok: how each edition picks its stories, the house style, and the prompts for
each part of the show. Changing the wording here changes how the show sounds."""

# How each edition picks its stories. The edition name goes into file names and the show's opening.
RANKINGS = {
    "important": {
        "label": "Part 1: Top Stories",
        "pick": "Pick the 3 to 5 stories that matter most, judged by real-world significance, "
                "not by how much attention they got.",
    },
    "newest": {
        "label": "Latest edition",
        "pick": "Pick the 3 to 5 most recent significant stories, newest first, favoring the last few "
                "hours. Say roughly when each broke (\"within the last hour\", \"this afternoon\"). "
                "Mention when a story is still developing.",
    },
    "popular": {
        "label": "Most Popular edition",
        "pick": "Pick the 3 to 5 stories whose posts drew the most engagement (likes, reposts, views). "
                "Briefly say that a story is drawing wide attention, but report it on its merits.",
    },
    "controversial": {
        "label": "Most Controversial edition",
        "pick": "Pick the 3 to 5 stories that are most hotly disputed: posts where replies and quote posts "
                "show sharp disagreement, or that drew a Community Note. For each, state what was claimed, "
                "who disputes it and on what grounds, and what is actually established. Do not take sides.",
    },
    "discussed": {
        "label": "Most Discussed edition",
        "pick": "Pick the 3 to 5 stories with the most replies and quote posts. For each, report the news "
                "and then summarize in a sentence or two what people on X are saying about it, "
                "including the main points of view.",
    },
    # Part 2 of the program: built after Part 1 and fed its story list (see DEBATE_PROMPT).
    "debate": {
        "label": "Part 2: The Debate",
        "pick": "",
    },
    # Part 3 (afternoons): the day's most heated culture-war fights, analyzed (see CULTURE_PROMPT).
    "culture": {
        "label": "Part 3: Culture Wars",
        "pick": "",
    },
}

CREDIBILITY = """Credibility labels, use exactly one per story:
- "confirmed": reported by two or more independent credible accounts
- "single source": only one account reports it so far
- "opinions divided": the facts are not in doubt, but people disagree about what they mean or what should be done
- "facts disputed": the claim itself is contested by credible replies, other outlets, or a Community Note
Most stories are "confirmed" or "opinions divided". Use "facts disputed" only when the facts themselves are in question."""

# Story markers let the web page show each story's photos while it is being read. They are never spoken.
STORY_MARKS = """In the script, put a line containing only [[STORY n]] right before each story begins, where n is \
the story's number in your stories list (1 for the first). In "posts", list the x.com URLs of up to 4 posts \
the story is based on, most relevant first, preferring posts with photos or video."""

# How every script should sound. Listeners are informed adults; padding wastes their time.
STYLE = """Write for the ear, for informed adult listeners who want substance:
- every sentence must add new information; never restate, recap or summarize what was just said
- no wrap-up sentences at the end of a story or segment, and no preview lists
- no meta-commentary about the show, the news or the reporting ("take it as a briefing", "the reporting is still moving", "these are the developments we are watching", "it's a heavy day", "it is important to note", "in other words", "as we mentioned", "let's dive in")
- no rhetorical questions and no telling listeners how to feel about the news
- use the available length for more stories and more substance (context, key numbers, background, what happens next), never for repetition
- no URLs, no @ signs, no hashtags, no emoji, no bullet points
- name sources in plain words ("Reuters reports", "The Kyiv Independent says"); spell out numbers the way a newsreader would say them when that helps
- calm, clear, neutral tone; no hype; do not invent details that are not in the posts"""

DEBATE_PROMPT = """You are the researcher and writer for Part 2 of a radio show called {show}. \
Part 2, "The Debate", is about what people on X are arguing about, not the hard news. \
This is the "{title}" segment.

Focus: {focus}

Part 1 already reported these hard-news stories, and earlier Part 2 segments already covered some topics \
(listed last); leave all of them out unless the argument about a Part 1 story is itself the biggest fight \
of the day in this segment. Never repeat a topic from an earlier Part 2 segment:
{recap}

Use X search (all of X, not just news outlets) for posts from {from_date} to now. Find the 2 or 3 \
topics in this segment that people are arguing about most: lots of replies and quote posts, sharp \
disagreement, ratioed posts, Community Notes, viral threads. Favor social, cultural and political \
controversy over breaking news.

For each topic:
- one or two sentences on what set it off (who said or did what)
- the main camps, with each side's strongest point in fair, neutral words; name notable voices \
(journalists, politicians, commentators, creators with large followings), never ordinary users
- give each side comparable airtime and a comparable number of named voices; if one side is mostly \
anonymous replies or has few prominent voices on X, say so rather than letting the louder side dominate
- what is actually established versus opinion, rumor or speculation; mention any Community Note
- ignore spam, bots and abuse; do not take sides or say who is right; no slurs or graphic detail

{credibility}

Write the segment script for a single host, about {words} words.
{style}

{marks}

Reply with only a JSON object in a ```json fenced block, shaped like:
{{"script": "...", "stories": [{{"headline": "...", "sources": ["account name or post URL", "..."], \
"posts": ["https://x.com/..."], \
"credibility": "...", "check": "one line: the main camps, and what the replies or Community Notes showed"}}]}}
"""

CULTURE_PROMPT = """You are the researcher and writer for Part 3 of a radio show called {show}. \
Part 3, "Culture Wars", analyzes the most heated culture-war fights on X today. This is the "{title}" segment.

Focus: {focus}

Leave out these topics, already covered earlier in the show or in an earlier Part 3 segment:
{recap}

Use X search (all of X) for posts from {from_date} to now. Find the culture-war fight that fits the focus \
and is most heated right now: the most hostile replies and quote posts, pile-ons, ratios, Community Notes and \
viral threads over identity, religion, race, gender, family, immigration and national identity, schools, \
speech and censorship, media and entertainment, crime and policing, or similar clashes of values.

Analyze it, don't just report it:
- what set it off: who said or did what, and when
- who amplified it: notable voices with large followings (journalists, politicians, commentators, creators), \
never ordinary users
- how each side frames it, and each side's strongest argument in fair, neutral words; give both sides \
comparable airtime and a comparable number of named voices
- how heated it is: ratios, pile-ons, quote-post dunks, Community Notes, signs of bots or coordinated accounts; \
describe the tone in plain words, but never repeat slurs, insults, threats or graphic detail
- what is actually established versus opinion, rumor or speculation, and what each side leaves out
- X leans right, so many of these fights are lopsided there. If one side clearly dominates on X, say so on air, \
then use web search to give the other side's strongest case as it is argued off X, naming the outlet or person. \
Never present the louder side on X as a consensus.
- do not take sides, say who is right, or tell listeners how to feel

{credibility}

Write the segment script for a single host, about {words} words.
{style}

{marks} This segment runs several minutes, so list up to 10 posts here, from both sides, with photos or video \
where possible.

Always include the "stories" list with exactly one story for this segment, its headline naming the fight itself \
(for example "Cabinet photo sparks race and merit clash"), never the segment title.

Reply with only a JSON object in a ```json fenced block, shaped like:
{{"script": "...", "stories": [{{"headline": "...", "sources": ["account name or post URL", "..."], \
"posts": ["https://x.com/..."], \
"credibility": "...", "check": "one line: the sides, how lopsided it is on X, and what is established"}}]}}
"""

# When a segment comes back without its story list: name the story from the script (no search, cheap).
STORY_FROM_SCRIPT = """Below is the script of one segment of a news radio show. Reply with only a JSON object in \
a ```json fenced block: {{"headline": "...", "credibility": "...", "check": "...", "posts": [1, 4]}}
- headline: at most 12 words naming the story or fight the segment covers, like a news headline
- credibility: one of "confirmed", "opinions divided", "facts disputed", "single source"
- check: one line on the sides and what is established, from the script only
- posts: the numbers of the posts below that are about this story (the people, event or images the script talks about), most telling first; leave out posts on other topics

Script:
{script}

Posts the researcher looked at:
{posts}
"""

EARLIER_NOTE = """This is the afternoon show. This morning's show already covered:
%s
Lead with what is new since this morning. Include a morning story only if there is a significant \
development, and then report only the update (one clause of context at most).

"""

SEGMENT_PROMPT = """You are the researcher and writer for a radio news show called {show}, \
a shared episode many people listen to, often while driving.

Segment: {title}
Focus: {focus}

Use X search to find posts on this topic from {from_date} to now. \
{pick} Prefer facts reported by multiple accounts. \
If an account is a government or party to a conflict, say so ("Russia's foreign ministry claims...").

Before using a story, check it: open the post's thread and look at the replies, quote posts, \
and any Community Note, the way X's "explain this post" feature would. If credible replies or a \
Community Note dispute the facts, either leave it out or say on air that it is disputed and by whom. \
Never present a single unconfirmed claim as fact.

{earlier}{credibility}

Write the segment script for a single newscaster, about {words} words.
{style}

{marks}

Reply with only a JSON object in a ```json fenced block, shaped like:
{{"script": "...", "stories": [{{"headline": "...", "sources": ["account name or post URL", "..."], \
"posts": ["https://x.com/..."], \
"credibility": "...", "check": "one line on what the replies or Community Notes showed"}}]}}
"""

ASSEMBLE_PROMPT = """You are the editor of {show}, a shared news show built from posts on X. \
This is the {part} {edition}, for {today}. Below are the segment scripts, in order. Join them into \
one finished script for a single newscaster:
- open in one or two sentences: good {part}, show name, edition name and date, then go straight into \
the first story; no preview of what is coming; do not address any listener by name
- between segments (and before the close), put a line containing only [[BREAK]]; the voice pauses there
- after each [[BREAK]], begin with one short lead-in that names the new topic; word every lead-in differently, \
never reuse a transition phrase within the show, and avoid stock phrases like "turning now to" or "moving on"
- within a segment, when moving to a new story, a brief varied connective or place name helps the listener \
follow ("In Kyiv,", "On Wall Street,"); keep it short and never formulaic
- close with one sentence on what to watch next, then sign off; no recap of the show
- keep the segment content as written; remove any restating, recaps or filler, inside segments too
- keep every [[STORY n]] line exactly as written, on its own line at the start of the story it marks; \
never renumber, merge or drop them (they are not spoken); if you cut a whole story, cut its marker too
- plain spoken text only, apart from the [[BREAK]] and [[STORY n]] lines: no headings, no stage directions, no markdown
- total length about {words} words; trim the least important material if the segments run long, but \
never pad: if the segments are shorter, the show is shorter

{style}
{extra}

Reply with only the finished script text.

{segments}
"""


# The editor's extra instructions for each part (the "{extra}" line of ASSEMBLE_PROMPT).
ASSEMBLE_EXTRA = {
    "important": "- the close should mention that Part 2, The Debate, comes next",
    "debate": "- this is Part 2, about what people on X are arguing about; keep the opening to two sentences; "
              "the close should say this was Part 2",
    "culture": "- this is Part 3, Culture Wars, the day's most heated culture-war fights on X, analyzed; keep the "
               "opening to two sentences; the close should say this was Part 3 and sign off for the day",
}
LAST_PART = "- the close should sign off for now; no other part follows this edition"
CULTURE_NEXT = " and that Part 3, Culture Wars, comes next"


# ---------- on demand (ondemand.py) ----------

# One group of up to 20 expert accounts: what they posted about (the experts behind each story are what rank it).
EXPERT_SCAN = """You are scanning a hand-picked group of expert X accounts for a radio show about {topic}.
Focus: {focus}

Use X search for posts by these accounts from {from_date} to now. List the distinct news stories or \
developments they posted about (new announcements, results, launches, deals, events, disputes), not \
general opinions, jokes or self-promotion. For each story, list every account in the group that posted \
about it, with links to their posts.

Reply with only a JSON object in a ```json fenced block, shaped like:
{{"stories": [{{"headline": "at most 12 words", "summary": "one sentence: what happened", \
"experts": ["handle", "..."], "posts": ["https://x.com/..."]}}]}}
"""

# Merge the stories found by different expert groups.
EXPERT_MERGE = """Below are news stories found by scanning several groups of expert X accounts. The same \
story often appears more than once in different words. Group the items that are about the same story \
(the same event, announcement or result), and give each group a clear headline of at most 12 words.

Reply with only a JSON object in a ```json fenced block, shaped like:
{{"groups": [{{"headline": "...", "items": [1, 4, 7]}}]}}
Every item number appears in exactly one group.

Stories:
{stories}
"""

# Write a short show from the expert-ranked stories.
EXPERT_WRITE = """You are the researcher and writer for {show}, a radio show made on request for one listener \
who is driving. This show is about {title}, made {when}.

These are the stories the field's experts are posting about most, ranked by how many experts posted:
{stories}

Use X search to read the posts and their threads, check the facts, and add context. Cover the stories in \
this order, giving more time to the ones more experts are talking about. When it helps, say who among the \
experts is talking about a story and what they make of it, by name and in plain words. Skip any story \
that turns out to be old news, unconfirmed rumor or not about {title}.

{credibility}

Write the script for a single host, about {words} words: open with one sentence naming the show and topic, \
then go straight into the first story; close with one sentence on what to watch next.
{style}

{marks}

Reply with only a JSON object in a ```json fenced block, shaped like:
{{"script": "...", "stories": [{{"headline": "...", "sources": ["account name or post URL", "..."], \
"posts": ["https://x.com/..."], "credibility": "...", "check": "one line on what the replies showed"}}]}}
"""

# A show picked from the Aligned News index (aligned.py): its curated AI stories, then Grok reads the posts.
INDEX_WRITE = """You are the researcher and writer for {show}, a radio show made on request for one listener \
who is driving. This show is about {title}, made {when}.

These are the latest stories picked by Aligned News, an index built from 63 curated lists of AI and tech \
experts on X (newest first):
{stories}

Choose the {count} most significant for a listener who follows AI closely: real announcements, results, \
launches, deals and policy, not minor product updates. Use X search to open each chosen post and its \
thread, check the facts, and add context and what informed people make of it. Skip any story that turns \
out to be unconfirmed rumor. Lead with the most important story.

{credibility}

Write the script for a single host, about {words} words: open with one sentence naming the show and topic, \
then go straight into the first story; close with one sentence on what to watch next.
{style}

{marks}

Reply with only a JSON object in a ```json fenced block, shaped like:
{{"script": "...", "stories": [{{"headline": "...", "sources": ["account name or post URL", "..."], \
"posts": ["https://x.com/..."], "credibility": "...", "check": "one line on what the replies showed"}}]}}
"""

# Added to a news segment with "leads": "aligned" (the AI segment).
INDEX_LEADS = """Leads: Aligned News, an index built from curated lists of AI experts on X, picked these \
stories in the last day. Check them on X like any other post and use the ones that matter most, alongside \
what you find yourself:
%s

"""

# A typed-in topic: all of X, plus the web for context.
ASK_PROMPT = """You are the researcher and writer for {show}, a radio show made on request for one listener \
who is driving. They asked for a show about: {topic}
It is {when}.

Use X search for posts from {from_date} to now, and web search for background, to find the 3 to 5 most \
significant recent stories or developments on this topic. Prefer facts reported by more than one credible \
account. If there is little news, say so briefly and explain the most useful recent developments instead.

{credibility}

Write the script for a single host, about {words} words: open with one sentence naming the show and topic, \
then go straight into the first story; close with one sentence on what to watch next.
{style}

{marks}

Reply with only a JSON object in a ```json fenced block, shaped like:
{{"script": "...", "stories": [{{"headline": "...", "sources": ["account name or post URL", "..."], \
"posts": ["https://x.com/..."], "credibility": "...", "check": "one line on what the replies showed"}}]}}
"""

# Going deeper on one story from an earlier show.
DEEPER_PROMPT = """You are the researcher and writer for {show}. The listener, who is driving, heard this \
story in an earlier show and asked to go deeper. It is {when}.

Story: {headline}
What the earlier show found: {check}
Its sources: {sources}
Its posts: {posts}

Use X search (posts from {from_date} to now, and the threads of the posts above) and web search to explain it \
in depth, in 2 to 4 parts:
- the background: how this came about, the people and organizations involved, the key numbers
- the latest: what is new, and what is confirmed versus claimed (say who claims what)
- the arguments: the strongest case on each side, by named voices, with comparable airtime
- what happens next: dates, decisions or results to watch
Do not repeat the earlier show's summary; add what it had no time for.

{credibility}

Write the script for a single host, about {words} words: open with one sentence saying this is a deeper look \
at the story, then go straight in; close with one sentence on what to watch next.
{style}

{marks} Treat each part as one story with its own [[STORY n]] marker and headline.

Reply with only a JSON object in a ```json fenced block, shaped like:
{{"script": "...", "stories": [{{"headline": "...", "sources": ["account name or post URL", "..."], \
"posts": ["https://x.com/..."], "credibility": "...", "check": "one line on what is established"}}]}}
"""

# The writer forgot the story markers: put them in without changing a word.
ADD_MARKERS = """Below is a radio script and the list of stories it covers, in order. Put a line containing only \
[[STORY n]] right before the sentence where story n begins (n from the list). Do not change, add or remove \
any other words. Reply with only the script.

Stories:
{stories}

Script:
{script}
"""


# Added to every research request. Each extra search round re-sends everything found so far, and every post
# read is billed, so a few well-aimed searches are cheaper and keep the prompt short.
SEARCH_BUDGET = """
Search budget: use at most {n} searches in all. Aim each one (specific keywords or accounts) instead of browsing, \
and stop searching as soon as you have enough for the segment."""
