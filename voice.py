"""The show's voices: ElevenLabs and Grok text-to-speech, and the MP3 handling that joins the pieces
and times each story. Uses only the Python standard library."""
import json
import os
import re
import sys

from common import SEGMENT_BREAK, STORY_RE, XAI, call, need_key, try_get

ELEVEN = "https://api.elevenlabs.io"
PAUSE = {"elevenlabs": '<break time="1.5s" />', "grok": "[long-pause]"}
ELEVEN_LIMIT = 2500  # characters per ElevenLabs request


# ---------- ElevenLabs account ----------

def eleven_headers():
    return {"xi-api-key": need_key("ELEVENLABS_API_KEY"), "Content-Type": "application/json"}


def list_voices():
    return json.loads(call("GET", ELEVEN + "/v1/voices", eleven_headers())).get("voices", [])


def eleven_characters_left():
    """Characters left this billing period, or None if ElevenLabs can't be asked right now."""
    code, sub = try_get(ELEVEN + "/v1/user/subscription", {"xi-api-key": need_key("ELEVENLABS_API_KEY")})
    if code != 200:
        return None
    return sub.get("character_limit", 0) - sub.get("character_count", 0)


def find_voice(name):
    """An ElevenLabs voice by name, or a Grok voice written as grok:NAME (e.g. grok:rex)."""
    if name.lower().startswith("grok:"):
        vid = name[5:].strip().lower()
        return {"voice_id": vid, "name": "Grok " + vid.capitalize(), "engine": "grok"}
    voices = list_voices()
    exact = [v for v in voices if v["name"].lower() == name.lower()]
    loose = [v for v in voices if name.lower() in v["name"].lower()]
    match = exact or loose
    if not match:
        sys.exit('No voice named "%s". Run: python3 xradio.py voices' % name)
    return match[0]


def is_grok(v):
    return v.get("engine") == "grok"


# ---------- script text ----------

def chunk_text(text, limit=ELEVEN_LIMIT):
    """Split text into chunks of at most `limit` characters, at paragraph breaks where possible,
    otherwise at the end of a sentence."""
    pieces = []
    for p in (p.strip() for p in re.split(r"\n\s*\n", text)):
        while len(p) > limit:
            cut = p.rfind(". ", 0, limit) + 1 or limit
            pieces.append(p[:cut].strip())
            p = p[cut:].strip()
        if p:
            pieces.append(p)
    chunks, cur = [], ""
    for p in pieces:
        if cur and len(cur) + 2 + len(p) > limit:
            chunks.append(cur)
            cur = p
        else:
            cur = cur + "\n\n" + p if cur else p
    if cur:
        chunks.append(cur)
    return chunks


def mark_pauses(text, engine):
    """Turn the editor's segment markers into the voice engine's own pause instruction.
    A marker at the very start or end of the text (a story piece) keeps its pause there."""
    pause = PAUSE["grok" if engine == "grok" else "elevenlabs"]
    parts = [p.strip() for p in text.split(SEGMENT_BREAK)]
    return ("\n\n" + pause + " ").join(p for i, p in enumerate(parts) if p or i in (0, len(parts) - 1)).strip()


def story_pieces(text):
    """Split a script at its [[STORY n]] markers: [(n, text)], n = 0 for the opening before the first story."""
    bits = STORY_RE.split(text)
    pieces = [(0, bits[0])] + [(int(bits[i]), bits[i + 1]) for i in range(1, len(bits), 2)]
    return [(n, t.strip()) for n, t in pieces if re.search(r"\w", t.replace(SEGMENT_BREAK, ""))]


# ---------- MP3 ----------

# MPEG audio bitrates (kbps) and sample rates, by version, for reading frame lengths.
_BITRATES = {1: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
             2: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]}
_RATES = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}


def mp3_frames(data):
    """Yield (frame, seconds) for each MP3 audio frame, skipping ID3 tags and Xing/Info header frames."""
    i, n = 0, len(data)
    while i + 4 <= n:
        if data[i:i + 3] == b"ID3" and i + 10 <= n:
            size = (data[i + 6] << 21) | (data[i + 7] << 14) | (data[i + 8] << 7) | data[i + 9]
            i += 10 + size
            continue
        h = int.from_bytes(data[i:i + 4], "big")
        if (h >> 21) & 0x7FF != 0x7FF or (h >> 17) & 3 != 1:  # not a Layer III frame header: resync
            i += 1
            continue
        version = (h >> 19) & 3  # 3 = MPEG1, 2 = MPEG2, 0 = MPEG2.5
        b_idx, r_idx, padding = (h >> 12) & 15, (h >> 10) & 3, (h >> 9) & 1
        if version == 1 or b_idx in (0, 15) or r_idx == 3:
            i += 1
            continue
        bitrate = _BITRATES[1 if version == 3 else 2][b_idx] * 1000
        rate = _RATES[version][r_idx]
        length = (144 if version == 3 else 72) * bitrate // rate + padding
        frame = data[i:i + length]
        if len(frame) < length:  # cut off at the end of the data
            return
        if b"Xing" not in frame[:64] and b"Info" not in frame[:64]:
            yield frame, (1152 if version == 3 else 576) / rate
        i += length


def clean_mp3(data):
    """Join-safe MP3: drop ID3 tags and Xing/Info header frames, keep only audio frames.
    Returns (audio, seconds).

    Each voiced piece starts with an Info frame giving that piece's length. Glued together, players
    read the first one and show the wrong duration and position, so all of them go; a constant-bitrate
    file with no Info frame gets its length from size and bitrate, which is exact.
    """
    frames, seconds = [], 0.0
    for frame, secs in mp3_frames(data):
        frames.append(frame)
        seconds += secs
    return b"".join(frames), seconds


# ---------- voicing ----------

def speak_grok(v, text):
    """Grok text-to-speech: one request per piece (up to 60,000 characters). Returns MP3 bytes."""
    body = {"text": text, "voice_id": v["voice_id"], "language": v.get("language", "en"), "speed": v.get("speed", 1.0),
            "output_format": {"codec": "mp3", "sample_rate": 44100, "bit_rate": 128000}}
    return call("POST", XAI + "/tts", {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + need_key("XAI_API_KEY"),
    }, body, timeout=900)


def speak_eleven(v, text, before="", after=""):
    """ElevenLabs text-to-speech for one chunk; the text around it keeps the delivery continuous."""
    body = {"text": text, "model_id": v["model_id"],
            "voice_settings": {key: v[key] for key in ("stability", "similarity_boost", "style", "speed")}}
    if before:
        body["previous_text"] = before[-500:]
    if after:
        body["next_text"] = after[:500]
    return call("POST", "%s/v1/text-to-speech/%s?output_format=mp3_44100_128" % (ELEVEN, v["voice_id"]),
                eleven_headers(), body)


def speak(v, text, out_mp3):
    """Voice a script into out_mp3 with voice settings v. Each story is voiced separately so its place
    in the audio is known: returns [(story n, start seconds, end seconds)], with n = 0 for the opening."""
    if not v.get("voice_id"):
        sys.exit("No voice chosen yet. Run: python3 xradio.py voices, then: python3 xradio.py use \"Voice Name\"")
    grok_voice = is_grok(v)
    pieces = story_pieces(text)
    # One request per piece for Grok; ElevenLabs takes about 2,500 characters a request.
    jobs = [(k, chunk) for k, (_, t) in enumerate(pieces)
            for chunk in ([mark_pauses(t, "grok")] if grok_voice else chunk_text(mark_pauses(t, "elevenlabs")))]
    if grok_voice:
        print("Voicing with Grok (%s) ..." % v["voice_id"], flush=True)
    audio, seconds = [], [0.0] * len(pieces)
    for i, (k, chunk) in enumerate(jobs):
        if grok_voice:
            raw = speak_grok(v, chunk)
        else:
            print("Voicing part %d of %d ..." % (i + 1, len(jobs)), flush=True)
            raw = speak_eleven(v, chunk, jobs[i - 1][1] if i else "", jobs[i + 1][1] if i + 1 < len(jobs) else "")
        clip, secs = clean_mp3(raw)
        seconds[k] += secs
        audio.append(clip)
    tmp = out_mp3 + ".tmp"
    with open(tmp, "wb") as out:
        out.write(b"".join(audio))
    os.replace(tmp, out_mp3)
    timeline, t = [], 0.0
    for (n, _), secs in zip(pieces, seconds):
        timeline.append((n, round(t, 2), round(t + secs, 2)))
        t += secs
    return timeline
