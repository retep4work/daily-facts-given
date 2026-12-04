"""Step 1: ask Gemini (free tier) for a fresh "Did you know?" facts script."""
import json
import os
import random
import re

import requests

MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

REGIONS = [
    "Africa", "East Asia", "Southeast Asia", "South Asia", "the Middle East",
    "Europe", "North America", "South America", "Oceania and the Pacific Islands",
    "Central Asia", "the Caribbean", "the Arctic and Antarctica",
]
# Set THEME_SET=general (env/variable) to go back to mixed random facts later.
GEOGRAPHY_THEMES = [
    "a record-holding river, lake, mountain or desert",
    "a strange border, enclave or exclave",
    "an island or archipelago oddity",
    "a landlocked, tiny or oddly shaped country",
    "a capital city or city with an unusual location",
    "a natural wonder or unusual landform",
    "a geographic extreme (highest, lowest, driest, wettest, hottest, coldest)",
    "an ocean, sea, strait or coastline fact",
    "volcanoes, earthquakes or tectonic features",
    "time zones, the equator, poles or latitude/longitude oddities",
    "climate or weather extremes of a place",
    "population density or where people do (or don't) live",
]
GENERAL_THEMES = [
    "a strange law or tradition", "food and drink", "an unusual place or landmark",
    "animals and nature", "a little-known historical event", "language and words",
    "a world record or world-first", "architecture or engineering",
    "festivals and culture", "money, trade or economy", "transport and cities",
]
THEMES = GEOGRAPHY_THEMES if os.getenv("THEME_SET", "geography") == "geography" else GENERAL_THEMES

PROMPT = """You write scripts for a YouTube Shorts channel of GEOGRAPHY facts from around the world
(places, landforms, borders, climate, oceans, cities, countries).

Write ONE short script about this geography angle: %THEME% in/around %REGION%.
It must be a genuine geography fact about a real place or feature, not a general trivia item.

Hard rules:
- The very first words of the script MUST be "Did you know".
- Only use well-established, verifiable facts. If unsure, pick a different fact. Never invent numbers.
- Total narration: 60-95 words, conversational, punchy, no emojis.
- Split the narration into 4 or 5 segments. Each segment gets a "visual": a 1-3 word
  search phrase for stock VIDEO footage that matches that segment (concrete things, e.g.
  "Tokyo street night", "camel desert", "rice terraces"). Avoid people's names and brands.
- End with a short curiosity line or a fun closing thought (not "like and subscribe").
- Do NOT reuse any of these already-covered topics: %USED%

Return ONLY JSON in exactly this shape:
{
  "topic": "3-6 word topic label",
  "title": "catchy YouTube title under 70 chars, no hashtags",
  "segments": [{"text": "...", "visual": "..."}],
  "source": "name of a reliable source/Wikipedia article where this can be verified",
  "tags": ["fact", "..."],
  "confidence": 1-10 (how sure you are the fact is accurate)
}"""


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower()).strip()


def _call_gemini(prompt: str) -> dict:
    resp = requests.post(
        API_URL.format(model=MODEL),
        headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"], "Content-Type": "application/json"},
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 1.0, "responseMimeType": "application/json"},
        },
        timeout=60,
    )
    resp.raise_for_status()
    text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    return json.loads(text)


def _valid(d: dict, used_norm: set) -> str | None:
    """Return None if OK, otherwise the reason it was rejected."""
    segs = d.get("segments") or []
    if not 3 <= len(segs) <= 6:
        return "wrong segment count"
    if not all(s.get("text") and s.get("visual") for s in segs):
        return "empty segment"
    if not segs[0]["text"].strip().lower().startswith("did you know"):
        return "does not start with 'Did you know'"
    words = sum(len(s["text"].split()) for s in segs)
    if not 45 <= words <= 120:
        return f"bad length ({words} words)"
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
        )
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


if __name__ == "__main__":
    print(json.dumps(generate([]), indent=2))
