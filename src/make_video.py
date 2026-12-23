"""Step 2: turn a script into a captioned 1080x1920 video (voice + stock footage)."""
import asyncio
import base64
import os
import random
import re
import subprocess
from pathlib import Path

import edge_tts
import requests

VOICE = os.getenv("TTS_VOICE") or "en-US-GuyNeural"  # change with the repo variable TTS_VOICE
RATE = os.getenv("TTS_RATE") or "+8%"  # speaking speed, e.g. "+0%" is natural, "+8%" is brisk (repo variable TTS_RATE)
W, H = 1080, 1920
ENDER_RATE = os.getenv("ENDER_RATE") or ""  # empty = the ender uses the SAME speed as the narration (consistent voice)
ENDER_PAUSE = float(os.getenv("ENDER_PAUSE") or 0.4)  # seconds of silence before the ender
TARGET_DB = -20.0  # every voice segment is levelled to this average volume
VISION_CHECK = os.getenv("VISION_CHECK", "0") == "1"  # 1 = ask Gemini whether place-specific clips really show the place
FOLLOW_TEXT = os.getenv("FOLLOW_TEXT", "Follow @dailyfactsgiven for daily facts")  # brief on-screen label mid-video; "" turns it off
MIN_SECONDS = float(os.getenv("MIN_SECONDS") or 30)  # every video lasts at least this long
MAX_PAD = 4.0  # at most this much silent padding on the ender; longer gaps are fixed by longer scripts instead
# Spoken + captioned ender added to every video. Set OUTRO_TEXT to "" to disable.
OUTRO_TEXT = os.getenv("OUTRO_TEXT", "Subscribe to Daily Facts Given, for a new surprising fact every day.")
OUTRO_VISUAL = os.getenv("OUTRO_VISUAL", "random")  # "random" = a bright, scenic place on Earth; or any search phrase
MIN_BRIGHTNESS = 70  # ender clips darker than this (0-255) are rejected
ENDER_PLACES = [
    "aerial mountains sunny", "tropical beach aerial", "city skyline daytime", "waterfall forest",
    "desert dunes sunny", "rice terraces aerial", "fjord aerial", "island aerial blue water",
    "green valley aerial", "lake mountains sunny", "coastline cliffs aerial", "countryside aerial",
    "river valley aerial", "snow mountains sunny", "old town aerial", "canyon aerial", "harbor town aerial",
]
CAPTION_SIZE = int(os.getenv("CAPTION_SIZE", "64"))  # px on the 1080x1920 canvas; raise for bigger text
BURN_CAPTIONS = os.getenv("BURN_CAPTIONS", "1") == "1"  # 1 = captions embedded in the video (default); 0 = separate YouTube caption track
FALLBACK_QUERIES = ["world map travel", "earth from space", "aerial city", "ocean waves"]


def run(cmd, cwd=None):
    subprocess.run(cmd, cwd=cwd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def duration(path: Path) -> float:
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)]
    )
    return float(out.strip())


# ---------- voice ----------
async def _tts(text: str, mp3: Path, rate: str | None = None):
    rate = rate or RATE
    try:
        comm = edge_tts.Communicate(text, VOICE, rate=rate, boundary="WordBoundary")
    except TypeError:  # older edge-tts without the boundary argument
        comm = edge_tts.Communicate(text, VOICE, rate=rate)
    words = []
    with open(mp3, "wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 1e7
                words.append((chunk["text"], start, start + chunk["duration"] / 1e7))
    return words


# ---------- ElevenLabs (optional) ----------
def _tts_elevenlabs(text: str, mp3: Path):
    """One segment via ElevenLabs. Returns word timings from the character alignment (for captions)."""
    voice_id = os.environ["ELEVENLABS_VOICE_ID"].strip().strip("\"'")  # tolerate stray spaces or quotes
    body = {"text": text, "model_id": os.getenv("ELEVENLABS_MODEL") or "eleven_flash_v2_5"}
    speed = os.getenv("ELEVENLABS_SPEED")
    if speed:
        body["voice_settings"] = {"speed": float(speed)}  # 0.7 - 1.2
    r = requests.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/with-timestamps",
        headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"].strip(), "Content-Type": "application/json"},
        json=body, timeout=90,
    )
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code} {r.text[:160]}")
    data = r.json()
    mp3.write_bytes(base64.b64decode(data["audio_base64"]))
    al = data.get("alignment") or data.get("normalized_alignment") or {}
    chars, starts, ends = al.get("characters", []), al.get("character_start_times_seconds", []), al.get("character_end_times_seconds", [])
    words, cur, w_start, w_end = [], "", None, None
    for ch, a, b in zip(chars, starts, ends):
        if ch.isspace():
            if cur:
                words.append((cur, w_start, w_end))
            cur, w_start = "", None
        else:
            if not cur:
                w_start = a
            cur += ch
            w_end = b
    if cur:
        words.append((cur, w_start, w_end))
    return words  # empty list -> the caller spreads words evenly instead


def _normalize(mp3: Path) -> None:
    """Bring a voice segment to the same average loudness, so the ender is never quieter than the narration."""
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(mp3), "-af", "volumedetect", "-f", "null", "-"],
                           capture_output=True, text=True)
        m = re.search(r"mean_volume:\s*(-?[0-9.]+) dB", r.stderr)
        if not m:
            return
        gain = max(-6.0, min(10.0, TARGET_DB - float(m.group(1))))
        if abs(gain) < 0.7:
            return
        tmp = mp3.with_name(mp3.stem + "_n.mp3")
        run(["ffmpeg", "-y", "-i", str(mp3), "-af", f"volume={gain:.1f}dB,alimiter=limit=0.95",
             "-c:a", "libmp3lame", str(tmp)])
        tmp.replace(mp3)
    except Exception:  # noqa: BLE001
        pass


def _add_pause(mp3: Path, words: list, pause: float) -> list:
    """Silence before a segment (used for the ender); returns the word timings shifted to match."""
    try:
        ms = int(pause * 1000)
        tmp = mp3.with_name(mp3.stem + "_p.mp3")
        run(["ffmpeg", "-y", "-i", str(mp3), "-af", f"adelay={ms}|{ms}", "-c:a", "libmp3lame", str(tmp)])
        tmp.replace(mp3)
        return [(w, a + pause, b + pause) for w, a, b in words]
    except Exception:  # noqa: BLE001
        return words


def _finish(out: list, segs: list) -> list:
    res = []
    for (mp3, words), seg in zip(out, segs):
        _normalize(mp3)  # level first, so the added silence below cannot skew the measurement
        if seg.get("ender") and ENDER_PAUSE > 0:
            words = _add_pause(mp3, words, ENDER_PAUSE)
        res.append((mp3, words))
    return res


def synthesize_all(segs: list, workdir: Path) -> list:
    """Voice for every segment of ONE video, always with the same voice: ElevenLabs when configured,
    and if it fails part-way (quota, network) the WHOLE video is redone with the free Edge voice."""
    has_key, has_voice = bool(os.getenv("ELEVENLABS_API_KEY")), bool(os.getenv("ELEVENLABS_VOICE_ID"))
    if not (has_key and has_voice):
        print(f"[voice] ElevenLabs skipped: API key {'found' if has_key else 'MISSING'}, "
              f"voice ID {'found' if has_voice else 'MISSING'}")
    if has_key and has_voice:
        try:
            out = []
            for i, seg in enumerate(segs):
                mp3 = workdir / f"a{i}.mp3"
                out.append((mp3, _tts_elevenlabs(seg["text"], mp3)))
            print(f"[voice] ElevenLabs ({sum(len(s['text']) for s in segs)} characters used)")
            return _finish(out, segs)
        except Exception as e:  # noqa: BLE001
            print(f"[voice] ElevenLabs failed ({e}); using the free Edge voice for this whole video")
    out = []
    for i, seg in enumerate(segs):
        mp3 = workdir / f"a{i}.mp3"
        out.append((mp3, asyncio.run(_tts(seg["text"], mp3, rate=ENDER_RATE if seg.get("ender") else None))))
    print("[voice] Edge TTS (free)")
    return _finish(out, segs)


def _even_words(text: str, total: float):
    toks = text.split()
    step = total / max(len(toks), 1)
    return [(t, i * step, (i + 1) * step) for i, t in enumerate(toks)]


# ---------- captions (ASS) ----------
def _ts(sec: float) -> str:
    cs = int(round(sec * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def build_ass(chunks: list[tuple[str, float, float]], overlays=(), follow=()) -> str:
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {W}\nPlayResY: {H}\nWrapStyle: 0\n\n"
        "[V4+ Styles]\n"
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,"
        "Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,"
        "Alignment,MarginL,MarginR,MarginV,Encoding\n"
        f"Style: Default,DejaVu Sans,{CAPTION_SIZE},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,"
        "-1,0,0,0,100,100,0,0,1,5,2,2,90,90,560,1\n"
        f"Style: Rank,DejaVu Sans,96,&H0000D6FF,&H000000FF,&H00000000,&H64000000,"
        "-1,0,0,0,100,100,0,0,1,7,2,8,70,70,330,1\n"
        "Style: Follow,DejaVu Sans,52,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,"
        "-1,0,0,0,100,100,0,0,1,5,2,8,70,70,200,1\n\n"
        "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    )
    lines = [
        f"Dialogue: 0,{_ts(s)},{_ts(e)},Default,,0,0,0,,{t.upper()}"
        for t, s, e in chunks
    ]
    # on-screen rank labels (top of the screen), e.g. "#3  VIETNAM" with the value underneath
    lines += [f"Dialogue: 1,{_ts(s)},{_ts(e)},Rank,,0,0,0,,{t}" for t, s, e in overlays]
    lines += [f"Dialogue: 2,{_ts(s)},{_ts(e)},Follow,,0,0,0,,{t}" for t, s, e in follow]
    return header + "\n".join(lines) + "\n"


def _srt_ts(sec: float) -> str:
    ms = int(round(sec * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def build_srt(chunks) -> str:
    return "\n".join(
        f"{i}\n{_srt_ts(s)} --> {_srt_ts(e)}\n{t}\n" for i, (t, s, e) in enumerate(chunks, 1)
    )


def caption_chunks(words, offset, per_chunk=3):
    """Group words into short on-screen chunks, shifted by `offset` seconds."""
    out = []
    for i in range(0, len(words), per_chunk):
        grp = words[i:i + per_chunk]
        start = grp[0][1] + offset
        nxt = words[i + per_chunk][1] + offset if i + per_chunk < len(words) else grp[-1][2] + offset + 0.1
        out.append((" ".join(w[0] for w in grp), start, nxt))
    return out


# ---------- text -> footage concepts ----------
# When a scene's text mentions one of these ideas, search for what it should LOOK like.
CONCEPTS = [
    (r"\b(dry|dryness|driest|arid|drought|parched|barren)\b|\bdeserts?\b", ["desert landscape", "desert dunes", "desert"]),
    (r"\b(wildfires?|forest fires?|blaze|burned|burning|burnt)\b|\bfires?\b", ["forest fire", "wildfire", "fire"]),
    (r"\b(borders?|frontiers?|boundar(?:y|ies)|enclaves?|exclaves?)\b", ["border fence", "border sign", "mountain pass"]),
    (r"\b(floods?|flooded|flooding|rainfall|monsoons?|rains?|rainy|wettest|wet)\b", ["flooded street", "heavy rain", "rain"]),
    (r"\b(rivers?|deltas?)\b", ["river aerial", "river"]),
    (r"\b(lakes?)\b", ["lake aerial", "lake"]),
    (r"\b(seas?|oceans?|coasts?|coastline|shore|bay|straits?)\b", ["coastline aerial", "ocean waves"]),
    (r"\b(islands?|archipelago|atolls?)\b", ["island aerial", "tropical island"]),
    (r"\b(mountains?|peaks?|summit|himalayas?|alps)\b", ["mountain peak", "mountains aerial"]),
    (r"\b(volcano\w*|lava|eruptions?|erupt\w*)\b", ["volcano", "lava"]),
    (r"\b(glaciers?|ice|icy|frozen|snow|polar|arctic|antarctic\w*)\b", ["glacier", "snow mountains"]),
    (r"\b(forests?|jungles?|rainforests?|woods)\b", ["forest aerial", "rainforest"]),
    (r"\b(earthquakes?|quakes?|tectonic|rifts?|faults?)\b", ["canyon aerial", "cracked earth"]),
    (r"\b(storms?|typhoons?|hurricanes?|cyclones?|tornado\w*)\b", ["storm clouds", "typhoon"]),
    (r"\b(waterfalls?)\b", ["waterfall"]),
    (r"\b(canyons?|gorges?|valleys?)\b", ["canyon aerial", "valley aerial"]),
    (r"\b(cit(?:y|ies)|capitals?|metropolis|downtown|skyline)\b", ["city skyline", "city aerial"]),
    (r"\b(ports?|harbou?rs?|docks?|ships?|shipping|trade routes?)\b", ["harbor aerial", "cargo ship"]),
    (r"\b(farm\w*|rice|terraces?|crops?|agricultur\w*)\b", ["farmland aerial", "rice terraces"]),
    (r"\b(plains?|steppes?|grasslands?|savann?as?|prairies?)\b", ["grassland aerial", "savanna"]),
    (r"\b(swamps?|wetlands?|marsh\w*|mangroves?)\b", ["wetland aerial", "swamp"]),
    (r"\b(caves?|caverns?)\b", ["cave"]),
    (r"\b(maps?|mapped|treaty|treaties)\b", ["old map", "world map"]),
    (r"\b(empires?|ancient|ruins?|kingdoms?|medieval|colonial)\b", ["ancient ruins", "old town"]),
    (r"\b(bridges?)\b", ["bridge aerial"]),
    (r"\b(population|crowded|densely|dense)\b", ["crowded city street", "city crowd"]),
    (r"\b(roads?|highways?|railways?|trains?)\b", ["highway aerial", "train"]),
    (r"\b(hot|heat|scorching|hottest)\b", ["desert sun", "heat haze"]),
    (r"\b(cold|coldest|freezing)\b", ["frozen landscape", "snow storm"]),
    (r"\b(winds?|windy|windiest)\b", ["wind turbines", "windy field"]),
]
_CONCEPTS = [(re.compile(rx, re.I), qs) for rx, qs in CONCEPTS]


def concept_queries(text: str, groups: int = 2, per_group: int = 2) -> list:
    """Footage searches suggested by the scene's own words, earliest-mentioned ideas first."""
    hits = []
    for rx, qs in _CONCEPTS:
        m = rx.search(text)
        if m:
            hits.append((m.start(), qs))
    out = []
    for _, qs in sorted(hits, key=lambda h: h[0])[:groups]:
        out += qs[:per_group]
    return out


# ---------- stock footage (Pixabay and/or Pexels, both free APIs) ----------
def _need(words: list) -> int:
    """How many query words a clip must match: all of them for short phrases (so 'forest fire' needs fire)."""
    return max(1, len(words) if len(words) <= 2 else len(words) - 1)


def _fetch_pexels(query: str, used_ids: set, dest: Path, require_match: bool = False) -> bool:
    args = dict(headers={"Authorization": os.environ["PEXELS_API_KEY"]},
                params={"query": query, "orientation": "portrait", "size": "medium", "per_page": 15}, timeout=30)
    r = requests.get("https://api.pexels.com/v1/videos/search", **args)  # current path (the old /videos/ path is being retired)
    if r.status_code == 404:  # safety net in case the new path is unavailable
        r = requests.get("https://api.pexels.com/videos/search", **args)
    r.raise_for_status()
    vids = [v for v in r.json().get("videos", []) if f"pexels:{v['id']}" not in used_ids]
    if not vids:
        return False
    # Pexels already ranks by relevance; additionally prefer clips whose page slug contains the query words.
    words = [w for w in re.findall(r"[a-z]+", query.lower()) if len(w) > 2]

    def score(v):
        slug = v.get("url", "").lower()
        return sum(w in slug for w in words)

    best_score = max(score(v) for v in vids)
    if require_match and best_score < _need(words):
        return False  # nothing on-topic; let the caller try another query or provider
    vid = random.choice([v for v in vids if score(v) == best_score][:3])
    mp4s = [f for f in vid["video_files"] if f.get("file_type") == "video/mp4" and f.get("height")]
    good = [f for f in mp4s if 1280 <= f["height"] <= 2200] or mp4s
    if not good:
        return False
    best = min(good, key=lambda f: abs(f["height"] - 1920))
    with requests.get(best["link"], stream=True, timeout=60) as resp:
        resp.raise_for_status()
        with open(dest, "wb") as f:
            for part in resp.iter_content(1 << 20):
                f.write(part)
    used_ids.add(f"pexels:{vid['id']}")
    return True


def _fetch_pixabay(query: str, used_ids: set, dest: Path, require_match: bool = False) -> bool:
    r = requests.get(
        "https://pixabay.com/api/videos/",
        params={"key": os.environ["PIXABAY_API_KEY"], "q": query[:100], "video_type": "film",
                "safesearch": "true", "per_page": 20},
        timeout=30,
    )
    r.raise_for_status()
    hits = [h for h in r.json().get("hits", []) if f"pixabay:{h['id']}" not in used_ids]
    if not hits:
        return False
    # Prefer clips whose tags actually contain the search words (relevance), then pick among the best.
    words = [w for w in re.findall(r"[a-z]+", query.lower()) if len(w) > 2]

    def score(h):
        tags = h.get("tags", "").lower()
        return sum(w in tags for w in words)

    best_score = max(score(h) for h in hits)
    if require_match and best_score < _need(words):
        return False  # nothing on-topic; let the caller try another query
    hit = random.choice([h for h in hits if score(h) == best_score][:5])
    # medium is usually 1080p; set PIXABAY_QUALITY=large for sharper (but much bigger) files
    order = [os.getenv("PIXABAY_QUALITY", "medium"), "medium", "large", "small"]
    url = next((hit["videos"][q]["url"] for q in order if hit["videos"].get(q, {}).get("url")), None)
    if not url:
        return False
    with requests.get(url, stream=True, timeout=120) as resp:
        resp.raise_for_status()
        with open(dest, "wb") as f:
            for part in resp.iter_content(1 << 20):
                f.write(part)
    used_ids.add(f"pixabay:{hit['id']}")
    return True


# Credit lines for sources that ask to be acknowledged (read by main.py after each build)
CREDITS: set = set()
NASA_SKIP = ("astronaut", "crew", "portrait", "employee", "logo", "insignia", "copyright", "\u00a9", "courtesy")


def _fetch_nasa(query: str, used_ids: set, dest: Path, require_match: bool = False) -> bool:
    """NASA Image and Video Library (free, no key). Only used when a scene genuinely matches,
    and only for Earth/space imagery without people or logos. Saved as a .jpg next to dest."""
    if not require_match:
        return False
    words = [w for w in re.findall(r"[a-z]+", query.lower()) if len(w) > 2 and w not in ("satellite", "view")]
    if not words:
        return False
    r = requests.get("https://images-api.nasa.gov/search",
                     params={"q": query, "media_type": "image", "page_size": 20}, timeout=30)
    r.raise_for_status()
    items = r.json().get("collection", {}).get("items", [])

    def text(it):
        d = it["data"][0]
        return " ".join([d.get("title", ""), d.get("description", ""), *d.get("keywords", [])]).lower()

    cands = [it for it in items if it.get("data") and f"nasa:{it['data'][0].get('nasa_id')}" not in used_ids
             and not any(b in text(it) for b in NASA_SKIP)]

    def score(it):
        t = text(it)
        return sum(w in t for w in words)

    cands = [c for c in cands if score(c) >= len(words)]  # every place word must appear
    if not cands:
        return False
    top = max(score(c) for c in cands)
    item = random.choice([c for c in cands if score(c) == top][:3])
    nasa_id = item["data"][0]["nasa_id"]
    a = requests.get(f"https://images-api.nasa.gov/asset/{nasa_id}", timeout=30)
    a.raise_for_status()
    hrefs = [i["href"] for i in a.json().get("collection", {}).get("items", []) if i.get("href")]
    pick = next((h for suffix in ("~large.jpg", "~medium.jpg", "~orig.jpg") for h in hrefs if h.endswith(suffix)), None)
    if not pick:
        return False
    with requests.get(pick.replace("http://", "https://"), stream=True, timeout=60) as resp:
        resp.raise_for_status()
        with open(dest.with_suffix(".jpg"), "wb") as f:
            for part in resp.iter_content(1 << 20):
                f.write(part)
    used_ids.add(f"nasa:{nasa_id}")
    CREDITS.add("NASA Image and Video Library (images.nasa.gov)")
    return True


def fetch_clip(query: str, used_ids: set, dest: Path, require_match: bool = False) -> bool:
    """Try each stock provider. Order via STOCK_ORDER (default: pexels,pixabay).
    Providers without a key (Pexels/Pixabay) are skipped. NASA is OFF unless you add `nasa` to STOCK_ORDER."""
    table = {"pexels": (_fetch_pexels, "PEXELS_API_KEY"), "pixabay": (_fetch_pixabay, "PIXABAY_API_KEY"),
             "nasa": (_fetch_nasa, None)}
    order = [p.strip().lower() for p in (os.getenv("STOCK_ORDER") or "pexels,pixabay").split(",")]
    providers = [table[p][0] for p in order if p in table and (table[p][1] is None or os.getenv(table[p][1]))]
    if require_match and _fetch_nasa in providers and providers[0] is not _fetch_nasa and re.search(r"satellite|from space", query.lower()):
        providers = [_fetch_nasa] + [p for p in providers if p is not _fetch_nasa]  # satellite scenes: NASA first
    if not any(p is not _fetch_nasa for p in providers):
        raise RuntimeError("Set PIXABAY_API_KEY and/or PEXELS_API_KEY")
    for fn in providers:
        try:
            if fn(query, used_ids, dest, require_match):
                return True
        except requests.RequestException as e:
            print(f"[video] {fn.__name__} failed for '{query}': {e}")
    return False


def brightness(path: Path) -> float:
    """Average brightness (0-255) of the first frames; 255 if it can't be measured."""
    try:
        out = subprocess.check_output(
            ["ffmpeg", "-v", "error", "-i", str(path), "-vf", "signalstats,metadata=print:file=-",
             "-frames:v", "10", "-f", "null", "-"], stderr=subprocess.DEVNULL).decode()
        vals = [float(x) for x in re.findall(r"YAVG=([0-9.]+)", out)]
        return sum(vals) / len(vals) if vals else 255.0
    except Exception:  # noqa: BLE001
        return 255.0


def fetch_random_place(used_ids: set, dest: Path) -> bool:
    """Ender background: a random, bright, scenic place on Earth (dark clips are rejected)."""
    for q in random.sample(ENDER_PLACES, len(ENDER_PLACES))[:6]:
        if fetch_clip(q, used_ids, dest):
            b = brightness(dest)
            if b >= MIN_BRIGHTNESS:
                print(f"[video] ender clip '{q}' (brightness {b:.0f})")
                return True
            print(f"[video] ender clip '{q}' too dark ({b:.0f}); trying another")
    return False


def _looks_like(raw: Path, place: str, frame: Path) -> bool:
    """Optional: grab one frame and ask Gemini if it shows the named place. Keeps the clip when unsure."""
    try:
        run(["ffmpeg", "-y", "-ss", "1", "-i", str(raw), "-frames:v", "1", "-vf", "scale=640:-1", str(frame)])
        from generate_script import check_frame
        return check_frame(str(frame), place) is not False
    except Exception:  # noqa: BLE001
        return True


# ---------- main builder ----------
def build_video(script: dict, workdir: Path, out_path: Path, outro_text: str | None = None) -> float:
    workdir.mkdir(parents=True, exist_ok=True)
    CREDITS.clear()
    place = str(script.get("place") or "").strip()  # set for famous-place stories
    segs = list(script["segments"])
    outro = OUTRO_TEXT if outro_text is None else outro_text
    if outro.strip():
        segs.append({"text": outro.strip(), "visual": OUTRO_VISUAL, "ender": True})
    used_ids: set = set()
    seg_videos, seg_audios, all_words, overlays = [], [], [], []
    t = 0.0
    voices = synthesize_all(segs, workdir)

    for i, seg in enumerate(segs):
        mp3, words = voices[i]
        dur = duration(mp3)
        if i == len(segs) - 1 and t + dur < MIN_SECONDS:  # safety net: hold the ender a little longer
            extra = min(MIN_SECONDS - (t + dur), MAX_PAD)
            padded = workdir / f"a{i}_pad.mp3"
            run(["ffmpeg", "-y", "-i", str(mp3), "-af", f"apad=pad_dur={extra:.2f}", "-c:a", "libmp3lame", str(padded)])
            mp3, dur = padded, duration(padded)
            print(f"[video] padded the ender by {extra:.1f}s toward the {MIN_SECONDS:.0f}s minimum")
        if not words:
            words = _even_words(seg["text"], dur)
        all_words += [(w, a + t, b + t) for w, a, b in words]
        seg_audios.append(mp3)
        if seg.get("label"):
            overlays.append((seg["label"], t, t + dur))

        raw = workdir / f"clip{i}.mp4"
        img = raw.with_suffix(".jpg")
        img.unlink(missing_ok=True)
        # 1) the specific phrase, 2) a simpler alternative phrase (both must really match),
        # 3) generic fallbacks so a video is never blocked
        ok = False
        if seg["visual"] == "random":
            ok = fetch_random_place(used_ids, raw)
        elif place and place.lower() in seg["visual"].lower():
            # A scene that SHOWS the famous place: only clips tagged with that place, never another city's footage.
            qs = [seg["visual"], f"{place} landmark", f"{place} aerial", place]
            for q in dict.fromkeys(q for q in qs if not re.search(r"night|lights|illuminat", q, re.I)):
                if ok:
                    break
                ok = fetch_clip(q, used_ids, raw, require_match=True)
                if ok and VISION_CHECK and not _looks_like(raw, place, workdir / f"frame{i}.jpg"):
                    print(f"[video] scene {i + 1}: clip for '{q}' does not look like {place}; trying another")
                    ok = False
                if ok:
                    print(f"[video] scene {i + 1}: matched '{q}' (place scene)")
            if not ok:  # neutral picture rather than another city
                for q in ("world map travel", "earth from space"):
                    ok = ok or fetch_clip(q, used_ids, raw)
                if ok:
                    print(f"[video] scene {i + 1}: no clip of {place}; used a neutral map/Earth clip")
        else:
            # 1) Gemini's phrase, 2) its simpler synonym, 3) searches derived from the scene's own words
            for q in dict.fromkeys([seg["visual"], seg.get("visual_alt"), *concept_queries(seg["text"])]):
                if q and not ok:
                    ok = fetch_clip(q, used_ids, raw, require_match=True)
                    if ok:
                        print(f"[video] scene {i + 1}: matched '{q}'")
        for q in FALLBACK_QUERIES:
            if ok:
                break
            ok = fetch_clip(q, used_ids, raw)
        if not ok:  # last resort: allow re-using a clip already used in this video rather than failing the whole run
            for q in FALLBACK_QUERIES:
                ok = ok or fetch_clip(q, set(), raw)
            if ok:
                print(f"[video] scene {i + 1}: nothing new found; re-used a generic clip")
        if not ok:
            raise RuntimeError(f"No stock clip found for '{seg['visual']}'")

        seg_mp4 = workdir / f"v{i}.mp4"
        enc = ["-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", str(seg_mp4)]
        if img.exists():  # still image (e.g. NASA): slow zoom, alternating in/out for variety
            zoom = "min(1+0.0007*on,1.3)" if i % 2 == 0 else "max(1.3-0.0007*on,1)"
            vf = (f"scale={int(W * 1.5)}:{int(H * 1.5)}:force_original_aspect_ratio=increase,"
                  f"crop={int(W * 1.5)}:{int(H * 1.5)},"
                  f"zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={W}x{H}:fps=30,setsar=1")
            run(["ffmpeg", "-y", "-loop", "1", "-framerate", "30", "-i", str(img), "-t", f"{dur:.3f}", "-vf", vf, *enc])
        else:
            run(["ffmpeg", "-y", "-stream_loop", "-1", "-i", str(raw), "-t", f"{dur:.3f}",
                 "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps=30,setsar=1", *enc])
        seg_videos.append(seg_mp4)
        t += dur

    # concat audio + video
    for name, files, extra in (("audio.m4a", seg_audios, ["-c:a", "aac", "-b:a", "160k"]),
                               ("video.mp4", seg_videos, ["-c", "copy"])):
        lst = workdir / f"{name}.txt"
        lst.write_text("".join(f"file '{f.name}'\n" for f in files))
        run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst.name, *extra, name], cwd=workdir)

    # Clean footage frame (no captions) used as the thumbnail background
    try:
        run(["ffmpeg", "-y", "-ss", "0.6", "-i", "video.mp4", "-frames:v", "1", "-q:v", "2", "thumb_base.jpg"], cwd=workdir)
    except subprocess.CalledProcessError:
        pass

    # Embedded captions by default; a separate .srt is only made when BURN_CAPTIONS=0
    if not BURN_CAPTIONS:
        out_path.with_suffix(".srt").write_text(build_srt(caption_chunks(all_words, 0, per_chunk=6)), encoding="utf-8")

    follow = []
    if FOLLOW_TEXT.strip() and t >= 15:  # a 3-second reminder at ~55% of the video, before most viewers swipe away
        f_start = round(t * 0.55, 2)
        follow = [(FOLLOW_TEXT.strip(), f_start, round(f_start + 3.0, 2))]

    if BURN_CAPTIONS:
        (workdir / "subs.ass").write_text(build_ass(caption_chunks(all_words, 0, 3), overlays, follow), encoding="utf-8")
        vcodec = ["-vf", "ass=subs.ass", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p"]
    else:
        vcodec = ["-c:v", "copy"]  # clean video, no text embedded
    run([
        "ffmpeg", "-y", "-i", "video.mp4", "-i", "audio.m4a", *vcodec,
        "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-shortest",
        "-movflags", "+faststart", str(out_path.resolve()),
    ], cwd=workdir)
    return t
