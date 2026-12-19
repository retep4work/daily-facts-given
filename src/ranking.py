"""Top-5 geography rankings.

Gemini supplies ONLY structured data (criterion, data period, 5 values, source). The narration is then built
by this program from that data, so the video says nothing that is not in the data table.
"""
import random
import re

import requests

from generate_script import GEMINI_DOWN, _call_gemini, _norm, backoff, feedback_for

CATEGORIES = [
    "land: largest or smallest countries, biggest islands, biggest deserts, longest coastlines",
    "water: deepest lakes, longest rivers, largest seas, deepest ocean trenches, tallest waterfalls",
    "mountains and volcanoes: tallest mountains, highest capital cities, biggest volcanoes",
    "people: most populated countries or cities, most densely populated places, fastest growing or shrinking populations",
    "extremes: hottest, coldest, wettest, driest or windiest places (use recorded measurements)",
    "borders and quirks: countries with the most neighbours, longest borders, most time zones, most islands",
]
SCOPES = ["the world", "Africa", "Asia", "Europe", "North America", "South America", "Oceania",
          "Southeast Asia", "the Middle East", "Central America and the Caribbean"]

RANK_PROMPT = """You prepare DATA for a YouTube Shorts "Top 5" geography countdown. You output data only.

Category: %CATEGORY%
Scope: %SCOPE% (use it, or a different scope if it gives a clearly better list)

Rules:
- Pick a list whose #1 is genuinely surprising or not the obvious answer. State why in "surprise".
- Use ONLY real, published figures. If you are not confident of the exact numbers or the year they refer to,
  choose a different list. Never invent or estimate values.
- "data_period" is the year the figures refer to (e.g. "2023") OR a range (e.g. "1990-2010"). If it is a range,
  the criterion must clearly be about change or a total over that period (e.g. "population growth, in percent").
  If you are unsure which year your figures are from, pick a different list.
- "criterion" says exactly what is ranked, in a short plural phrase (e.g. "deepest lakes", "most populated cities").
- "order": "desc" if #1 has the HIGHEST value, "asc" if #1 has the LOWEST value.
- Exactly 5 items, ranks 1 to 5, no ties, no near-ties between #1 and #2. Values are plain numbers in "unit"
  (e.g. "meters", "square kilometers", "people", "percent"). No rounding tricks.
- Each item has "visual" (1-3 word stock-footage search phrase for that place) and "visual_alt" (simpler, generic).
- Each item also has "why": ONE very short phrase (at most 7 words) explaining what makes this item hold this rank,
  the real cause behind its measurement (e.g. "Formed in a deep tectonic rift."). Only well-established facts
  that the cited source supports. NO numbers or digits, no opinions, no claims beyond the cause itself.
- Do NOT reuse these already-covered topics: %USED%
- Neutral and factual. No opinions, no politics, no claims beyond the data.

Return ONLY JSON in exactly this shape:
{
  "topic": "3-6 word topic label",
  "title": "a curiosity QUESTION about the #1 (e.g. 'Which Country Has the Most Land Borders in the Middle East?'), accurate, under 56 characters, ends with ?, no hashtags",
  "criterion": "...",
  "scope": "...",
  "data_period": "2023",
  "unit": "...",
  "order": "desc",
  "surprise": "one sentence: why #1 (or the order) is surprising",
  "items": [{"rank": 5, "name": "...", "value": 0, "why": "...", "visual": "...", "visual_alt": "..."}],
  "source": "named dataset or publication, with its year",
  "tags": ["geography", "top 5", "..."],
  "confidence": 1-10
}"""


# ---------- helpers ----------
def human(v: float) -> str:
    """Number as it should be spoken: 37.4 million, 8,849, 12.5"""
    a = abs(v)
    if a >= 1e9:
        return f"{v / 1e9:.2f}".rstrip("0").rstrip(".") + " billion"
    if a >= 1e6:
        return f"{v / 1e6:.1f}".rstrip("0").rstrip(".") + " million"
    if a >= 1000:
        return f"{v:,.0f}"
    return str(int(v)) if float(v).is_integer() else f"{v:.2f}".rstrip("0").rstrip(".")


def period_ok(p: str) -> bool:
    m = re.fullmatch(r"(\d{4})(?:\s*[-\u2013]\s*(\d{4}))?", str(p).strip())
    if not m:
        return False
    a = int(m.group(1))
    b = int(m.group(2)) if m.group(2) else a
    return 1900 <= a <= b <= 2026 and (m.group(2) is None or a < b)


def period_phrase(p: str) -> str:
    m = re.fullmatch(r"(\d{4})(?:\s*[-\u2013]\s*(\d{4}))?", str(p).strip())
    return f"data from {m.group(1)} to {m.group(2)}" if m.group(2) else f"{m.group(1)} data"


def validate(d: dict, used_norm: set):
    items = d.get("items")
    if not isinstance(items, list) or len(items) != 5:
        return "need exactly 5 items"
    try:
        by_rank = {int(i["rank"]): i for i in items}
        vals = [float(by_rank[r]["value"]) for r in (1, 2, 3, 4, 5)]
    except (KeyError, TypeError, ValueError):
        return "bad ranks or values"
    if any(not by_rank[r].get("name") or not by_rank[r].get("visual") for r in by_rank):
        return "item missing name or visual"
    if len({_norm(by_rank[r]["name"]) for r in by_rank}) != 5:
        return "duplicate names"
    for r in by_rank:
        why = str(by_rank[r].get("why", "")).strip()
        if not why:
            return f"rank {r}: missing explanation"
        if len(why.split()) > 9:
            return f"rank {r}: explanation too long"
        if re.search(r"\d", why):
            return f"rank {r}: explanation contains a number"
        if "did you know" in why.lower():
            return f"rank {r}: bad explanation"
    if d.get("order") not in ("desc", "asc"):
        return "bad order"
    seq = vals  # rank 1 .. 5
    ok = all(seq[i] > seq[i + 1] for i in range(4)) if d["order"] == "desc" else all(seq[i] < seq[i + 1] for i in range(4))
    if not ok:
        return "values not strictly sorted for the stated order"
    if abs(seq[0] - seq[1]) / max(abs(seq[0]), abs(seq[1])) < 0.03:
        return "#1 and #2 too close"
    if any(abs(seq[i] - seq[i + 1]) / max(abs(seq[i]), abs(seq[i + 1])) < 0.01 for i in range(4)):
        return "adjacent values too close"
    if not period_ok(d.get("data_period", "")):
        return "bad or missing data period"
    if not d.get("criterion") or not d.get("unit") or not d.get("scope"):
        return "missing criterion, unit or scope"
    if len(str(d.get("source", "")).strip()) < 6:
        return "no source"
    if len(str(d.get("surprise", "")).strip()) < 15:
        return "no surprise stated"
    title = d.get("title", "")
    if not title.endswith("?") or len(title) > 56 or "#" in title:
        return "bad title"
    if _norm(d.get("topic", "")) in used_norm:
        return "duplicate topic"
    if float(d.get("confidence", 0)) < 8:
        return "low confidence"
    return None


def build_script(d: dict) -> dict:
    """Turn the data table into narration + segments. Every word comes from the data fields."""
    by_rank = {int(i["rank"]): i for i in d["items"]}
    unit = d["unit"].strip()
    unit_say = "percentage points" if unit.lower() == "percent" else unit
    segs = [{
        "text": f"Here are the top 5 {d['criterion']} in {d['scope']}, based on {period_phrase(d['data_period'])}. "
                "Number one might surprise you.",
        "visual": "world map", "visual_alt": "globe",
        "label": f"TOP 5\\N{{\\fs58}}{d['criterion'].upper()}",
    }]
    for r in (5, 4, 3, 2, 1):
        it = by_rank[r]
        lead = "And number one." if r == 1 else f"Number {['', 'one', 'two', 'three', 'four', 'five'][r]}."
        why = str(it.get("why", "")).strip()
        why = why if why.endswith((".", "!", "?")) else why + "."
        text = f"{lead} {it['name']}, {human(float(it['value']))} {unit_say}. {why}"
        if r == 1:
            diff = abs(float(it["value"]) - float(by_rank[2]["value"]))
            text += f" That beats number two by about {human(diff)} {unit_say}."
        segs.append({
            "text": text, "visual": it["visual"], "visual_alt": it.get("visual_alt", ""),
            "label": f"#{r}  {it['name'].upper()}\\N{{\\fs58\\c&HFFFFFF&}}{human(float(it['value']))} {unit_say}",
        })
    return {"segments": segs}


def generate_ranking(used_topics: list[str]) -> dict:
    used_norm = {_norm(t) for t in used_topics}
    recent = ", ".join(used_topics[-60:]) or "none yet"
    feedback, api_fail = "", 0
    for attempt in range(1, 7):
        prompt = (RANK_PROMPT.replace("%CATEGORY%", random.choice(CATEGORIES))
                  .replace("%SCOPE%", random.choice(SCOPES)).replace("%USED%", recent)) + feedback
        try:
            data = _call_gemini(prompt)
        except Exception as e:  # noqa: BLE001
            print(f"[ranking] attempt {attempt}: API/parse error: {e}")
            if isinstance(e, requests.RequestException):
                api_fail += 1
                if api_fail >= 3:
                    raise RuntimeError(GEMINI_DOWN)
                if attempt < 6:
                    backoff(attempt)
            continue
        reason = validate(data, used_norm)
        if reason:
            print(f"[ranking] attempt {attempt}: rejected ({reason})")
            feedback = feedback_for(reason)
            continue
        return data
    raise RuntimeError("Could not generate a valid ranking after 6 attempts")
