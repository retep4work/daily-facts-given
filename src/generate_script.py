"""Step 1: ask Gemini (free tier) for a fresh "Did you know?" facts script."""
import json
import os
import random
import re
import time

import requests

BASE = "https://generativelanguage.googleapis.com/v1beta"
MODEL_ENV = os.getenv("GEMINI_MODEL", "").strip()  # optional: force a specific model
# Last-resort model: always tried at the end of every attempt, even when the newer models are overloaded or
# out of quota (lite models usually have the most spare capacity).
FALLBACK_MODEL = (os.getenv("GEMINI_FALLBACK_MODEL") or "gemini-3.5-flash-lite").strip()
FALLBACK_MODELS = ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-2.5-flash"]
_NOT_TEXT = ("tts", "image", "live", "audio", "transcribe", "translate", "robotics",
             "computer", "omni", "embedding", "imagen", "veo", "lyria")
_candidates = None
_working = None

REGIONS = [
    "Africa", "East Asia", "Southeast Asia", "South Asia", "the Middle East",
    "Europe", "North America", "South America", "Oceania and the Pacific Islands",
    "Central Asia", "the Caribbean", "the Arctic and Antarctica",
]
# Set THEME_SET=general (env/variable) to go back to mixed random facts later.
GEOGRAPHY_THEMES = [
    "a place that breaks an expectation (e.g. a desert with a lake, a country with no rivers)",
    "a strange border, enclave or exclave and how it came to be",
    "a map or border mistake, quirk or surprising exception",
    "an island or archipelago oddity",
    "a landlocked, tiny or oddly shaped country",
    "a city with an unusual location or a surprising fact about where it sits",
    "a natural wonder or unusual landform and why it exists",
    "a surprising geographic extreme and what makes it so extreme",
    "an ocean, sea, strait or coastline oddity",
    "volcanoes, earthquakes or tectonic oddities",
    "time zones, the equator, poles or latitude/longitude quirks",
    "a place where people live in an unexpected way because of geography",
]
GENERAL_THEMES = [
    "a strange law or tradition", "food and drink", "an unusual place or landmark",
    "animals and nature", "a little-known historical event", "language and words",
    "a world record or world-first", "architecture or engineering",
    "festivals and culture", "money, trade or economy", "transport and cities",
]
HISTORY_THEMES = [
    "why a border has a strange shape and the historical decision behind it",
    "a historical mistake, treaty or deal that left an odd feature on today's map",
    "a lake, sea or river that changed or vanished because of human decisions",
    "an island or territory with an unexpected owner and the story behind it",
    "a famous city or landmark built in a seemingly terrible spot, and why",
    "an old empire's boundary line that still shapes the map today",
    "a place with an extreme (wettest, driest, coldest, windiest) that has the opposite problem",
    "a place that is missing something you would expect (rivers, roads, a coastline, a capital)",
    "a place where a basic rule seems broken (time zones, direction, flow, the calendar)",
    "a place that sits in two countries, continents or time zones at once",
    "a seemingly impossible location, and the reason it exists",
    "a place far bigger, smaller or different than most people assume",
]
# THEME_SET: geography_history (default) | geography | general
# THEME_SET: world (default) | geography_history | geography | general
#   world = geography-history themes PLUS neighbouring topics (climate, nature, cities, earth science, maps, culture),
#           with NEIGHBOR_SHARE (0-1, default 0.33) of videos taken from the neighbouring topics.
NEIGHBOR_THEMES = [
    "a place with a climate paradox (a desert that floods, a rainy place with no fresh water, a hot place with snow)",
    "a weather extreme tied to one place, and the geography that causes it",
    "a place where two climates or seasons exist at once",
    "an animal or plant found in only one tiny place, and why it lives only there",
    "a natural phenomenon that looks fake but is real (a pink lake, a burning crater, a glowing sea)",
    "an ecosystem in an impossible place (a forest in a desert, life under ice, life in extreme heat)",
    "a city built in a seemingly impossible way (on stilts, underground, on water, on a cliff)",
    "a surprising settlement fact: a huge city with few people, or an empty region next to a crowded one",
    "a bridge, canal, road or railway that changed a place or defies logic",
    "how a mountain, canyon, island or lake formed, and why it surprises people",
    "ground, water or ice doing something unexpected (rivers that flow backwards, lakes that vanish, moving islands)",
    "an underground or underwater feature most people never see",
    "a map mistake, lost place or expedition that changed what we know about a region",
    "a place whose name is misleading or has a surprising origin",
    "a language, custom or calendar shaped by the geography of a place",
    "a place with an unusual rule, time zone or tradition because of where it is",
]
# Famous places: a world-famous landmark plus a TRUE twist that contradicts what people assume.
FAMOUS_THEMES = [
    "a famous landmark and the surprising true fact that contradicts what most people believe about it",
    "a famous landmark's hidden or little-known feature (an underground level, a secret room, an original colour)",
    "how a famous landmark changed over time (its colour, height, shape or location)",
    "a famous city or landmark that is sinking, moving, shrinking or growing",
    "a famous place that was almost never built, or almost destroyed",
    "a famous natural wonder and what makes it far stranger than its postcard image",
    "a famous bridge, tower or monument and the engineering trick that keeps it standing",
    "a world-famous place that is not where most people think it is (a misplaced name, border or capital)",
    "a famous myth about a landmark that is false (and what is actually true)",
    "a famous place and a record it holds that surprises people",
]
_SET = os.getenv("THEME_SET", "world").strip().lower()
THEMES = {"geography": GEOGRAPHY_THEMES, "general": GENERAL_THEMES,
          "world": HISTORY_THEMES + NEIGHBOR_THEMES}.get(_SET, HISTORY_THEMES)


def pick_theme(allow_famous: bool = True) -> str:
    """One story angle. In 'world' mode: FAMOUS_SHARE (default 0.25) famous places, then NEIGHBOR_SHARE of the
    rest from the neighbouring topics, otherwise geography-history."""
    if _SET == "world":
        if allow_famous and random.random() < float(os.getenv("FAMOUS_SHARE") or 0.25):
            return random.choice(FAMOUS_THEMES)
        share = float(os.getenv("NEIGHBOR_SHARE") or 0.33)
        return random.choice(NEIGHBOR_THEMES if random.random() < share else HISTORY_THEMES)
    return random.choice(THEMES)


def _famous_hint(theme: str) -> str:
    """Extra rules, only when the angle is a famous place."""
    if theme not in FAMOUS_THEMES:
        return ""
    return """
FAMOUS PLACE RULES (this story is about a world-famous place):
- Add a top-level JSON field "place": the exact, common name of the place (e.g. "Venice", "Eiffel Tower").
  The place name MUST appear in the very first sentence.
- The twist must CONTRADICT a common belief, and be true. Many popular "facts" about landmarks are folklore:
  state only what a reliable source supports, and prefer the myth-versus-truth angle.
- Every scene that shows the place must put the place name in its "visual" (e.g. "Venice canal", "Venice gondola").
  Use DAYTIME wording only: never "night", "lights" or "illuminated" in any visual.
- No claims about light shows, logos, brands or artworks displayed at the place."""


PROMPT = """You write scripts for a YouTube Shorts channel of surprising facts about the world: geography, and the
climate, nature, cities, history and people shaped by it. Every script is tied to a REAL PLACE.
Original channel brief: GEOGRAPHY facts from around the world
(places, landforms, borders, climate, oceans, cities, countries).

Write ONE short script about this geography angle: %THEME% (preferably in/around %REGION%, but choose a different region if it has a stronger TRUE story).
It must be a genuine, verifiable fact about a real place or feature, not general trivia.

PARADOX RULE (most important): build the story around a true PARADOX, two facts about the same place that
seem to contradict each other, stated in plain concrete words. Our best-performing videos did exactly this.
  Great: "The Wettest Town with No Drinking Water", "The Most Confusing Border in Human History",
         "A Country With No Rivers", "A Desert With More Lakes Than Anywhere".
  Weak (do NOT write these): plain records ("Lake X Holds 10% of Earth's Fresh Water"), overstated claims
         ("The Lake That Can Submerge Two Continents"), or generic "X is big" facts.
The paradox must be literally TRUE and verifiable; never exaggerate to make it sound stranger.
Pattern ideas: "the [superlative] [place] with no [expected thing]", "a [place] that is both X and Y",
"[place] is [X], yet [Y]". The first sentence states the paradox; the later part(s) explain WHY it is true.

Hard rules:
- The very first words of the script MUST be "Did you know".
- HOOK: the first sentence must be under 20 words and deliver the surprising part immediately
  (a contradiction, an oddity or a striking specific detail). Never open with a vague, generic statement.
  Bad: "Did you know Africa has many deserts?"  Good: "Did you know there is a country with no rivers at all?"
- Only use well-established, verifiable facts. If unsure, pick a different fact. Never invent numbers.
- Total narration: 7 to 8 sentences of about 11 words each (78-88 words, about 30-34 seconds spoken; with the
  5-second ender the finished video lasts 35-39 seconds, our best-performing length). Conversational, punchy,
  SHORT sentences, no emojis. Use the extra length for one more surprising detail or the 'why', never filler.
- After the hook, explain the "why" or the twist, and end on the most surprising detail
  (not "like and subscribe"). The video must be COMPLETE: it answers its own hook, with no cliffhanger
  and no mention of a "part 2" or "next video".
- Use 3 or 4 segments. Each segment gets a "visual": a 1-3 word search phrase for stock VIDEO footage
  that matches what THAT segment says (concrete things, e.g. "narrow strait", "camel desert", "rice terraces"),
  and a "visual_alt": a simpler, more generic 1-2 word phrase that stock libraries surely have
  (e.g. "lake aerial", "desert landscape", "mountain river"). Never use abstract words, people's names or brands.
  VISUAL ALIGNMENT: the footage must show what the segment is ABOUT, as something filmable that stock libraries
  have. Translate the idea: dry lands or drought -> "desert landscape"; wildfire -> "forest fire"; a border ->
  "border fence" or "mountain pass"; a flood -> "flooded street"; an old treaty or empire -> "old map" or
  "ancient ruins". "visual" = the single most important filmable thing in THAT segment (not a country name or
  a person); "visual_alt" = a simpler synonym.
- TITLE: under 60 characters, fully accurate to what the script says (nothing the script does not claim).
  Use a plain statement built on the paradox in the pattern "The [thing] That/With [contradiction]".
  Our best titles: "The 10-Foot Lake That Became a 1,300-Foot Bay", "The Hyper-Arid Desert With Over 100 Lakes",
  "The Coldest Town That Hit 100 Degrees", "The World's Most Isolated Island Belongs to Norway".
  A "Why ...?" title is also fine when the paradox is the answer (e.g. "Why Denali Is Taller Than Mount Everest?").
  No sensational words (gold, secret, deadly, shocking) unless that is literally what the source says. No hashtags.
- TENSION TEST: the two facts must clash in plain sight. If the "why" would not surprise a viewer, pick another
  story. Rate it in "tension" (1-10, be honest; below 7 means choose again).
- Prefer odd stories, exceptions and surprising contrasts over plain "biggest / longest / highest" records.
- Do NOT reuse any of these already-covered topics: %USED%

Return ONLY JSON in exactly this shape:
{
  "topic": "3-6 word topic label",
  "paradox": "one sentence: the two true facts that seem to contradict each other",
  "title": "accurate paradox-style YouTube title under 60 chars, no hashtags",
  "segments": [{"text": "...", "visual": "...", "visual_alt": "..."}],
  "source": "name of a reliable source/Wikipedia article where this can be verified",
  "tags": ["fact", "..."],
  "tension": 1-10 (how strongly the two facts clash),
  "confidence": 1-10 (how sure you are the fact is accurate)
}"""


def _nasa_hint() -> str:
    """Only mention satellite visuals when NASA is explicitly enabled via STOCK_ORDER."""
    if "nasa" in (os.getenv("STOCK_ORDER") or "").lower():
        return ('\nFor at most ONE scene about a specific lake, coast, island, desert or region you may use '
                '"<place name> satellite" as the "visual" (free NASA satellite imagery is searched for these).')
    return ""


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower()).strip()


def _headers():
    return {"x-goog-api-key": os.environ["GEMINI_API_KEY"], "Content-Type": "application/json"}


def _list_models() -> list[str]:
    """Ask Google which text 'flash' models this key can use (newest stable first)."""
    names = []
    try:
        r = requests.get(f"{BASE}/models", headers=_headers(), params={"pageSize": 200}, timeout=30)
        r.raise_for_status()
        for m in r.json().get("models", []):
            name = m["name"].split("/")[-1]
            if "generateContent" not in m.get("supportedGenerationMethods", []):
                continue
            if "flash" not in name or any(b in name for b in _NOT_TEXT):
                continue
            names.append(name)
    except requests.RequestException as e:
        print(f"[script] could not list models: {e}")

    def sort_key(n):
        v = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
        return ("preview" in n or "exp" in n, -(float(v.group(1)) if v else 0), "lite" in n)

    return sorted(set(names), key=sort_key)


_bad: set = set()  # models that failed this run (overloaded, timed out, not allowed) - skipped until all have failed


def check_frame(image_path: str, place: str):
    """Ask the lite model whether a video frame shows `place`. Returns True / False, or None if unsure or on
    any error (the caller then keeps the clip). Uses one small request."""
    import base64
    try:
        data = base64.b64encode(open(image_path, "rb").read()).decode()
        prompt = (f'Does this picture show {place}, or look like it? Reply ONLY with JSON: '
                  '{"matches": true/false, "confidence": 1-10}. Say false only if it clearly shows somewhere else.')
        resp = requests.post(
            f"{BASE}/models/{FALLBACK_MODEL}:generateContent", headers=_headers(), timeout=40,
            json={"contents": [{"parts": [{"inline_data": {"mime_type": "image/jpeg", "data": data}}, {"text": prompt}]}],
                  "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}})
        if resp.status_code != 200:
            return None
        out = json.loads(resp.json()["candidates"][0]["content"]["parts"][0]["text"])
        if out.get("matches") is False and float(out.get("confidence", 0)) >= 7:
            return False
        return True if out.get("matches") else None
    except Exception:  # noqa: BLE001
        return None


def feedback_for(reason: str) -> str:
    """Tell Gemini exactly why its last answer was rejected, so the retry fixes it."""
    extra = ""
    m = re.match(r"bad length \((\d+) words\)", reason)
    if m and int(m.group(1)) < 60:
        extra = (f" You wrote only {m.group(1)} words. Write 10 sentences of about 11 words each (100 to 110 words),"
                 " because answers tend to come out shorter than asked.")
    elif m:
        extra = " Write 7 sentences of about 11 words each, about 80 words in total."
    elif reason.startswith("hook"):
        extra = " The first sentence must be under 20 words."
    return f"\n\nYOUR PREVIOUS ANSWER WAS REJECTED: {reason}. Fix exactly that and still follow every rule above.{extra}"


def _expand(data: dict, words: int) -> dict:
    """Second chance for a script that is too short: expanding a draft is easier for a model than hitting a length."""
    prompt = (
        f"This YouTube Shorts script has only {words} words, which is too short. Rewrite the SAME story, keeping the "
        "same JSON shape and the same topic, title, place, paradox, tension, source, tags and confidence, but make it "
        "LONGER: 7 to 8 sentences of about 11 words each (78 to 88 words in total), by adding one more surprising "
        "detail and the 'why'. The first sentence must still start with \"Did you know\" and stay under 20 words. "
        "Every segment keeps \"text\", \"visual\" and \"visual_alt\". Return ONLY the JSON.\n\nSCRIPT:\n" + json.dumps(data))
    return _call_gemini(prompt)


def _length_hint() -> str:
    """The lite fallback model tends to write too little, so ask it for more."""
    if _working == FALLBACK_MODEL:
        return "\nIMPORTANT: write 9 full sentences (about 95 words); this model tends to write too little."
    return ""


GEMINI_DOWN = "Gemini is overloaded (3 failed attempts); stopping early so the next scheduled check can retry"


def backoff(attempt: int) -> None:
    """Pause between failed attempts so a temporary Gemini overload can pass."""
    wait = min(20 * attempt, 60)
    print(f"[script] waiting {wait}s before trying again")
    time.sleep(wait)


def _call_gemini(prompt: str) -> dict:
    global _candidates, _working
    if _candidates is None:
        listed = [m for m in _list_models() if m != MODEL_ENV]
        _candidates = ([MODEL_ENV] if MODEL_ENV else []) + (listed or FALLBACK_MODELS)
        print("[script] models available to try:", _candidates[:6])
    # Up to 3 main models, then the fallback model ALWAYS last (cap keeps an outage inside the 30-minute job limit)
    others = [m for m in _candidates if m != FALLBACK_MODEL]
    if _working == FALLBACK_MODEL:
        order = [FALLBACK_MODEL] + others[:3]
    else:
        order = ([_working] if _working else []) + [m for m in others if m != _working][:3] + [FALLBACK_MODEL]
    live = [m for m in order if m not in _bad] or order  # if every model has failed, give them all another go

    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 1.0, "responseMimeType": "application/json"},
    }
    last = "no models tried"
    for model in live:
        try:
            resp = requests.post(f"{BASE}/models/{model}:generateContent", headers=_headers(), json=body,
                                 timeout=60 if model == FALLBACK_MODEL else 40)  # the last resort gets more patience
        except requests.RequestException as e:  # timeout / connection trouble: move on to the next model
            last = f"{model}: {type(e).__name__}"
            print(f"[script] {last}")
            _bad.add(model)
            continue
        if resp.status_code == 200:
            _working = model
            _bad.discard(model)
            text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
            text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
            return json.loads(text)
        last = f"{model}: HTTP {resp.status_code} {resp.text[:120]}"
        print(f"[script] {last}")
        if resp.status_code in (400, 403, 404, 429, 500, 503):
            _bad.add(model)
            continue  # try the next model
        resp.raise_for_status()
    raise requests.RequestException(f"all models failed. Last: {last}")


def _valid(d: dict, used_norm: set, need_place: bool = False) -> str | None:
    """Return None if OK, otherwise the reason it was rejected."""
    segs = d.get("segments") or []
    if not 3 <= len(segs) <= 5:
        return "wrong segment count"
    if not all(s.get("text") and s.get("visual") for s in segs):
        return "empty segment"
    if not segs[0]["text"].strip().lower().startswith("did you know"):
        return "does not start with 'Did you know'"
    words = sum(len(s["text"].split()) for s in segs)
    if not 60 <= words <= 100:
        return f"bad length ({words} words)"
    first_sentence = re.split(r"(?<=[.?!])\s", segs[0]["text"].strip())[0]
    if len(first_sentence.split()) > 22:
        return "hook too long"
    if len(d.get("title", "")) > 70 or "#" in d.get("title", ""):
        return "bad title"
    place = str(d.get("place", "")).strip()
    if need_place and not place:
        return "famous-place story has no 'place' field"
    if place and place.lower() not in segs[0]["text"].lower():
        return "place not named in the first sentence"
    if _norm(d.get("topic", "")) in used_norm:
        return "duplicate topic"
    if len(str(d.get("paradox", "")).strip()) < 15:
        return "no paradox stated"
    if float(d.get("tension", 0)) < 7:
        return "tension too low"
    if float(d.get("confidence", 0)) < 8:
        return "low confidence"
    return None


def generate(used_topics: list[str]) -> dict:
    used_norm = {_norm(t) for t in used_topics}
    recent = ", ".join(used_topics[-60:]) or "none yet"
    feedback, api_fail = "", 0
    for attempt in range(1, 6):
        theme = pick_theme()
        prompt = (
            PROMPT.replace("%THEME%", theme)
            .replace("%REGION%", random.choice(REGIONS))
            .replace("%USED%", recent)
        ) + _nasa_hint() + _famous_hint(theme) + _length_hint() + feedback
        try:
            data = _call_gemini(prompt)
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"[script] attempt {attempt}: API/parse error: {e}")
            if isinstance(e, requests.RequestException):
                api_fail += 1
                if api_fail >= 3:
                    raise RuntimeError(GEMINI_DOWN)
                if attempt < 5:
                    backoff(attempt)
            continue
        reason = _valid(data, used_norm, need_place=theme in FAMOUS_THEMES)
        if reason and reason.startswith("bad length"):
            n = sum(len(x.get("text", "").split()) for x in (data.get("segments") or []))
            if 0 < n < 60:
                print(f"[script] attempt {attempt}: only {n} words - asking the model to expand it")
                try:
                    data = _expand(data, n)
                    reason = _valid(data, used_norm, need_place=theme in FAMOUS_THEMES)
                except (requests.RequestException, ValueError, KeyError) as e:
                    print(f"[script] expansion failed: {e}")
        if reason:
            print(f"[script] attempt {attempt}: rejected ({reason})")
            feedback = feedback_for(reason)
            continue
        return data
    raise RuntimeError("Could not generate a valid script after 5 attempts")


STORY_PROMPT = """You write multi-part scripts for a YouTube Shorts channel of GEOGRAPHY, HISTORY and NATURE stories from around the world.
Every story is tied to a REAL PLACE.

Write ONE story about this angle: %THEME% (preferably in/around %REGION%, but choose a different region if it has a stronger TRUE story).
%PARTS_RULE%

PARADOX RULE (most important): build the story around a true PARADOX, two facts about the same place that
seem to contradict each other, stated in plain concrete words. Our best-performing videos did exactly this.
  Great: "The Wettest Town with No Drinking Water", "The Most Confusing Border in Human History",
         "A Country With No Rivers", "A Desert With More Lakes Than Anywhere".
  Weak (do NOT write these): plain records ("Lake X Holds 10% of Earth's Fresh Water"), overstated claims
         ("The Lake That Can Submerge Two Continents"), or generic "X is big" facts.
The paradox must be literally TRUE and verifiable; never exaggerate to make it sound stranger.
Pattern ideas: "the [superlative] [place] with no [expected thing]", "a [place] that is both X and Y",
"[place] is [X], yet [Y]". The first sentence states the paradox; the later part(s) explain WHY it is true.
The story must genuinely unfold step by step: each part reveals something new, and the last part pays it all off.
When the angle involves history, make Part 1 a puzzle about the PLACE as it looks today (something odd on
the map), and let the later parts reveal the historical reasons behind it.

Rules for ALL parts:
- Only well-established, verifiable facts. If unsure, pick a different story. Never invent numbers.
- All parts are about the SAME place, use the SAME names and numbers, and never contradict each other.
- Stay neutral and factual about disputed borders or territories. No graphic violence, no politics or opinions.
- Short, punchy, conversational sentences. No emojis. Never write "Part 1", "Part 2" or "Part 3" in the narration.

PART 1 (55-70 words, 3 or 4 segments):
- The very first words MUST be "Did you know". The first sentence is under 20 words and delivers the
  surprising puzzle immediately (a contradiction, an oddity or a striking specific detail).
- It MUST END on an unresolved cliffhanger question (example: "So how did that happen?"). Do NOT reveal the answer.

MIDDLE PART (only when there are 3 parts; 55-75 words, 3 or 4 segments):
- Start with ONE short sentence recapping what we know so far, then reveal the next piece with a new twist,
  and END on a new unresolved cliffhanger question.

FINAL PART (55-85 words, 3 or 4 segments):
- Start with ONE short sentence recap (it must make sense to someone who did not see the earlier parts),
  then reveal the final answer and end on the most surprising detail. No "like and subscribe".

Every segment has: "text"; "visual" = a 1-3 word stock VIDEO search phrase matching what THAT segment says;
"visual_alt" = a simpler, generic 1-2 word phrase stock libraries surely have (e.g. "lake aerial").
Never use abstract words, people's names or brands in visuals.
VISUAL ALIGNMENT: the footage must show what the segment is ABOUT, as something filmable that stock libraries
have. Translate the idea: dry lands or drought -> "desert landscape"; wildfire -> "forest fire"; a border ->
"border fence" or "mountain pass"; a flood -> "flooded street"; an old treaty or empire -> "old map" or
"ancient ruins". "visual" = the single most important filmable thing in THAT segment (not a country name or
a person); "visual_alt" = a simpler synonym.

TITLE: under 52 characters, accurate to the story, a plain statement built on the paradox in the pattern
"The [thing] That/With [contradiction]" (e.g. "The Wettest Town with No Drinking Water"), no sensational
words, no hashtags, and WITHOUT any "Part" label
(the app adds "(Part 1)", "(Part 2)" ... itself).
Do NOT reuse any of these already-covered topics: %USED%

Return ONLY JSON in exactly this shape:
{
  "topic": "3-6 word topic label",
  "paradox": "one sentence: the two true facts that seem to contradict each other",
  "title": "...",
  "parts": [
    {"segments": [{"text": "...", "visual": "...", "visual_alt": "..."}]},
    {"segments": [{"text": "...", "visual": "...", "visual_alt": "..."}]}
  ],
  "source": "reliable source / Wikipedia article where this can be verified",
  "tags": ["geography", "history", "..."],
  "confidence": 1-10
}"""


def _words(segs):
    return sum(len(x["text"].split()) for x in segs)


def _valid_story(d: dict, used_norm: set, wanted: str = "auto"):
    parts = d.get("parts")
    if not isinstance(parts, list) or not 2 <= len(parts) <= 3:
        return "bad part count"
    if wanted in ("2", "3") and len(parts) != int(wanted):
        return f"wanted {wanted} parts, got {len(parts)}"
    for i, part in enumerate(parts):
        segs = part.get("segments") if isinstance(part, dict) else None
        if not segs or not 3 <= len(segs) <= 4:
            return f"part{i + 1}: wrong segment count"
        if not all(x.get("text") and x.get("visual") for x in segs):
            return f"part{i + 1}: empty segment"
        lo, hi = 50, (78 if i == 0 else 92)
        if not lo <= _words(segs) <= hi:
            return f"part{i + 1}: bad length ({_words(segs)} words)"
        if i < len(parts) - 1 and not segs[-1]["text"].rstrip().endswith(("?", "...", "\u2026")):
            return f"part{i + 1}: no cliffhanger question"
    first = parts[0]["segments"][0]["text"].strip()
    if not first.lower().startswith("did you know"):
        return "part1 does not start with 'Did you know'"
    if len(re.split(r"(?<=[.?!])\s", first)[0].split()) > 22:
        return "hook too long"
    title = d.get("title", "")
    if not title or len(title) > 56 or "#" in title or re.search(r"\bpart\s*\d\b", title.lower()):
        return "bad title"
    if _norm(d.get("topic", "")) in used_norm:
        return "duplicate topic"
    if len(str(d.get("paradox", "")).strip()) < 15:
        return "no paradox stated"
    if float(d.get("confidence", 0)) < 8:
        return "low confidence"
    return None


def generate_story(used_topics: list[str]) -> dict:
    """One Gemini call writes ALL parts together (2 or 3), so facts, names and numbers stay consistent.
    STORY_PARTS = auto (default, Gemini decides) | 2 | 3"""
    wanted = (os.getenv("STORY_PARTS") or "auto").strip().lower()
    if wanted == "auto":
        rule = ("Decide how many parts the story needs: use 2 parts for a simple puzzle-and-answer story, and "
                "3 parts only if it really has three beats (puzzle, complication, payoff). Do not pad.")
    else:
        rule = f"The story must have exactly {wanted} parts."
    used_norm = {_norm(t) for t in used_topics}
    recent = ", ".join(used_topics[-60:]) or "none yet"
    feedback, api_fail = "", 0
    for attempt in range(1, 6):
        prompt = (
            STORY_PROMPT.replace("%THEME%", pick_theme(allow_famous=False))
            .replace("%REGION%", random.choice(REGIONS))
            .replace("%PARTS_RULE%", rule)
            .replace("%USED%", recent)
        ) + _nasa_hint() + feedback
        try:
            data = _call_gemini(prompt)
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"[story] attempt {attempt}: API/parse error: {e}")
            if isinstance(e, requests.RequestException):
                api_fail += 1
                if api_fail >= 3:
                    raise RuntimeError(GEMINI_DOWN)
                if attempt < 5:
                    backoff(attempt)
            continue
        reason = _valid_story(data, used_norm, wanted)
        if reason:
            print(f"[story] attempt {attempt}: rejected ({reason})")
            feedback = feedback_for(reason)
            continue
        return data
    raise RuntimeError("Could not generate a valid story after 5 attempts")


if __name__ == "__main__":
    print(json.dumps(generate([]), indent=2))
