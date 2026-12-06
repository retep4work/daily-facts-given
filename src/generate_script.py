"""Step 1: ask Gemini (free tier) for a fresh "Did you know?" facts script."""
import json
import os
import random
import re

import requests

BASE = "https://generativelanguage.googleapis.com/v1beta"
MODEL_ENV = os.getenv("GEMINI_MODEL", "").strip()  # optional: force a specific model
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
    "why a capital city sits where it does, or why a capital was moved",
    "a place that was renamed, abandoned or erased from the map and why",
    "a historical mistake, treaty or deal that left an odd feature on today's map",
    "a lake, sea or river that changed or vanished because of human decisions",
    "a port, trade route or city that exists only because of a historical event",
    "an island or territory with an unexpected owner and the story behind it",
    "a country or region that was created, split or merged, and what that left on the map",
    "a natural disaster that reshaped a place and how people adapted",
    "a famous city or landmark built in a seemingly terrible spot, and why",
    "a place whose name hides a surprising story",
    "an old empire's boundary line that still shapes the map today",
]
# THEME_SET: geography_history (default) | geography | general
_SET = os.getenv("THEME_SET", "geography_history").strip().lower()
THEMES = {"geography": GEOGRAPHY_THEMES, "general": GENERAL_THEMES}.get(_SET, HISTORY_THEMES)

PROMPT = """You write scripts for a YouTube Shorts channel of GEOGRAPHY facts from around the world
(places, landforms, borders, climate, oceans, cities, countries).

Write ONE short script about this geography angle: %THEME% in/around %REGION%.
It must be a genuine geography fact about a real place or feature, not a general trivia item.

Hard rules:
- The very first words of the script MUST be "Did you know".
- HOOK: the first sentence must be under 20 words and deliver the surprising part immediately
  (a contradiction, an oddity or a striking specific detail). Never open with a vague, generic statement.
  Bad: "Did you know Africa has many deserts?"  Good: "Did you know there is a country with no rivers at all?"
- Only use well-established, verifiable facts. If unsure, pick a different fact. Never invent numbers.
- Total narration: 45-70 words (a 20-28 second video). Conversational, punchy, SHORT sentences, no emojis.
- After the hook, explain the "why" or the twist, and end on the most surprising detail
  (not "like and subscribe").
- Use 3 or 4 segments. Each segment gets a "visual": a 1-3 word search phrase for stock VIDEO footage
  that matches what THAT segment says (concrete things, e.g. "narrow strait", "camel desert", "rice terraces"),
  and a "visual_alt": a simpler, more generic 1-2 word phrase that stock libraries surely have
  (e.g. "lake aerial", "desert landscape", "mountain river"). Never use abstract words, people's names or brands.
- TITLE: under 60 characters, fully accurate to what the script says (no exaggeration, nothing the script
  does not claim), written as a curious statement or question. No hashtags.
- Prefer odd stories, exceptions and surprising contrasts over plain "biggest / longest / highest" records.
- Do NOT reuse any of these already-covered topics: %USED%

Return ONLY JSON in exactly this shape:
{
  "topic": "3-6 word topic label",
  "title": "accurate, curious YouTube title under 60 chars, no hashtags",
  "segments": [{"text": "...", "visual": "...", "visual_alt": "..."}],
  "source": "name of a reliable source/Wikipedia article where this can be verified",
  "tags": ["fact", "..."],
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


def _call_gemini(prompt: str) -> dict:
    global _candidates, _working
    if _candidates is None:
        listed = [m for m in _list_models() if m != MODEL_ENV]
        _candidates = ([MODEL_ENV] if MODEL_ENV else []) + (listed or FALLBACK_MODELS)
        print("[script] models available to try:", _candidates[:6])
    order = ([_working] if _working else []) + [m for m in _candidates if m != _working][:6]

    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 1.0, "responseMimeType": "application/json"},
    }
    last = "no models tried"
    for model in order:
        resp = requests.post(f"{BASE}/models/{model}:generateContent", headers=_headers(), json=body, timeout=90)
        if resp.status_code == 200:
            _working = model
            text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
            text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
            return json.loads(text)
        last = f"{model}: HTTP {resp.status_code} {resp.text[:200]}"
        print(f"[script] {last}")
        if resp.status_code in (400, 403, 404, 429, 500, 503):
            continue  # try the next model
        resp.raise_for_status()
    raise requests.RequestException(f"all models failed. Last: {last}")


def _valid(d: dict, used_norm: set) -> str | None:
    """Return None if OK, otherwise the reason it was rejected."""
    segs = d.get("segments") or []
    if not 3 <= len(segs) <= 5:
        return "wrong segment count"
    if not all(s.get("text") and s.get("visual") for s in segs):
        return "empty segment"
    if not segs[0]["text"].strip().lower().startswith("did you know"):
        return "does not start with 'Did you know'"
    words = sum(len(s["text"].split()) for s in segs)
    if not 35 <= words <= 85:
        return f"bad length ({words} words)"
    first_sentence = re.split(r"(?<=[.?!])\s", segs[0]["text"].strip())[0]
    if len(first_sentence.split()) > 22:
        return "hook too long"
    if len(d.get("title", "")) > 70 or "#" in d.get("title", ""):
        return "bad title"
    if _norm(d.get("topic", "")) in used_norm:
        return "duplicate topic"
    if float(d.get("confidence", 0)) < 8:
        return "low confidence"
    return None


def generate(used_topics: list[str]) -> dict:
    used_norm = {_norm(t) for t in used_topics}
    recent = ", ".join(used_topics[-60:]) or "none yet"
    for attempt in range(1, 6):
        prompt = (
            PROMPT.replace("%THEME%", random.choice(THEMES))
            .replace("%REGION%", random.choice(REGIONS))
            .replace("%USED%", recent)
        ) + _nasa_hint()
        try:
            data = _call_gemini(prompt)
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"[script] attempt {attempt}: API/parse error: {e}")
            continue
        reason = _valid(data, used_norm)
        if reason:
            print(f"[script] attempt {attempt}: rejected ({reason})")
            continue
        return data
    raise RuntimeError("Could not generate a valid script after 5 attempts")


STORY_PROMPT = """You write two-part scripts for a YouTube Shorts channel of GEOGRAPHY facts from around the world.

Write ONE two-part story about this geography angle: %THEME% in/around %REGION%.
Pick a story that genuinely splits in two: Part 1 sets up a surprising puzzle, Part 2 explains it.
When the angle involves history, make Part 1 a puzzle about the PLACE as it looks today (something odd on
the map), and let Part 2 reveal the historical reason behind it.

Rules for BOTH parts:
- Only well-established, verifiable facts. If unsure, pick a different story. Never invent numbers.
- Both parts are about the SAME place and must use the SAME names and numbers.
- Stay neutral and factual about disputed borders or territories. No graphic violence, no politics or opinions.
- Short, punchy, conversational sentences. No emojis. Never write the words "Part 1" or "Part 2" in the narration.

PART 1 (40-60 words, 3 or 4 segments):
- The very first words MUST be "Did you know". The first sentence is under 20 words and delivers the
  surprising puzzle immediately (a contradiction, an oddity or a striking specific detail).
- It MUST END on an unresolved cliffhanger question that makes people want the answer
  (example: "So how did that happen?"). Do NOT reveal the answer in Part 1.

PART 2 (40-70 words, 3 or 4 segments):
- Start with ONE short sentence recapping the puzzle (it must make sense to someone who did not see Part 1),
  then reveal the answer or twist, and end on the most surprising detail. No "like and subscribe".

Every segment has: "text"; "visual" = a 1-3 word stock VIDEO search phrase matching what THAT segment says;
"visual_alt" = a simpler, generic 1-2 word phrase stock libraries surely have (e.g. "lake aerial").
Never use abstract words, people's names or brands in visuals.

TITLE: under 52 characters, accurate to the story, curious, no hashtags, and WITHOUT any "Part" label
(the app adds "(Part 1)" and "(Part 2)").
Do NOT reuse any of these already-covered topics: %USED%

Return ONLY JSON in exactly this shape:
{
  "topic": "3-6 word topic label",
  "title": "...",
  "part1": {"segments": [{"text": "...", "visual": "...", "visual_alt": "..."}]},
  "part2": {"segments": [{"text": "...", "visual": "...", "visual_alt": "..."}]},
  "source": "reliable source / Wikipedia article where this can be verified",
  "tags": ["geography", "..."],
  "confidence": 1-10
}"""


def _words(segs):
    return sum(len(x["text"].split()) for x in segs)


def _valid_story(d: dict, used_norm: set):
    try:
        p1, p2 = d["part1"]["segments"], d["part2"]["segments"]
    except (KeyError, TypeError):
        return "missing parts"
    for name, segs in (("part1", p1), ("part2", p2)):
        if not 3 <= len(segs) <= 4:
            return f"{name}: wrong segment count"
        if not all(x.get("text") and x.get("visual") for x in segs):
            return f"{name}: empty segment"
    if not p1[0]["text"].strip().lower().startswith("did you know"):
        return "part1 does not start with 'Did you know'"
    hook = re.split(r"(?<=[.?!])\s", p1[0]["text"].strip())[0]
    if len(hook.split()) > 22:
        return "hook too long"
    if not 32 <= _words(p1) <= 70:
        return f"part1 bad length ({_words(p1)} words)"
    if not 32 <= _words(p2) <= 80:
        return f"part2 bad length ({_words(p2)} words)"
    if not p1[-1]["text"].rstrip().endswith(("?", "...", "\u2026")):
        return "part1 has no cliffhanger question"
    title = d.get("title", "")
    if not title or len(title) > 56 or "#" in title or re.search(r"\bpart\s*\d\b", title.lower()):
        return "bad title"
    if _norm(d.get("topic", "")) in used_norm:
        return "duplicate topic"
    if float(d.get("confidence", 0)) < 8:
        return "low confidence"
    return None


def generate_story(used_topics: list[str]) -> dict:
    """One Gemini call that writes BOTH parts together, so facts, names and numbers stay consistent."""
    used_norm = {_norm(t) for t in used_topics}
    recent = ", ".join(used_topics[-60:]) or "none yet"
    for attempt in range(1, 6):
        prompt = (
            STORY_PROMPT.replace("%THEME%", random.choice(THEMES))
            .replace("%REGION%", random.choice(REGIONS))
            .replace("%USED%", recent)
        ) + _nasa_hint()
        try:
            data = _call_gemini(prompt)
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"[story] attempt {attempt}: API/parse error: {e}")
            continue
        reason = _valid_story(data, used_norm)
        if reason:
            print(f"[story] attempt {attempt}: rejected ({reason})")
            continue
        return data
    raise RuntimeError("Could not generate a valid two-part story after 5 attempts")


if __name__ == "__main__":
    print(json.dumps(generate([]), indent=2))
