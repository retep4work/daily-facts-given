"""Pipeline entry point: script -> video(s) -> upload -> remember topic.

STORY_MODE=single           (default) one video
STORY_MODE=story|two_part   a connected multi-part story (2 or 3 parts, see STORY_PARTS), written together
STORY_MODE=mix              mostly single paradox stories, with a Top 5 ranking every RANKING_EVERY-th video (default 4)
STORY_MODE=ranking          a data-driven Top 5 countdown (data year/period stated, narration built from the data)
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from generate_script import generate, generate_story  # noqa: E402
from make_video import BURN_CAPTIONS, CREDITS, build_video  # noqa: E402
from ranking import build_script, generate_ranking, period_phrase  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
USED = ROOT / "used_facts.json"
OUT = ROOT / "output"
CHANNEL_NAME = "Daily Facts Given"
CHANNEL_HANDLE = "@dailyfactsgiven"
CHANNEL_CTA = f"Follow {CHANNEL_NAME} ({CHANNEL_HANDLE}) for a new fact from around the world every day. Facts given. Every day."
# Ender for every part except the last, e.g. "Subscribe for Part 2!"  ({next} = number of the next part)
PART_OUTRO = os.getenv("PART_OUTRO") or os.getenv("PART1_OUTRO") or "Subscribe for Part {next}!"
PART_GAP_HOURS = float(os.getenv("PART_GAP_HOURS") or os.getenv("PART2_GAP_HOURS") or 6)  # only when scheduling
DRY = os.getenv("DRY_RUN") == "1"


# ---------- helpers ----------
def hashtag_line(script_tags, extra=(), skip=()):
    seen, out = set(), []
    for h in ["#" + t.replace(" ", "") for t in script_tags[:5]] + [
        "#Shorts", "#DidYouKnow", "#Geography", "#GeographyFacts", "#WorldFacts", *extra]:
        if h.lower() not in seen and h.lower() not in {x.lower() for x in skip}:  # no duplicates like #geography and #Geography
            seen.add(h.lower())
            out.append(h)
    return " ".join(out)


def make_description(narration, source, script_tags, extra_hashtags=(), top_line="", credits=(), skip_tags=()):
    top = f"{top_line}\n\n" if top_line else ""
    credit = f"Imagery: {', '.join(sorted(credits))}\n\n" if credits else ""
    return (
        f"{top}{narration}\n\nSource to verify: {source}\n\n"
        f"{CHANNEL_CTA}\n\nStock footage: Pexels (pexels.com) and Pixabay (pixabay.com)\n\n{credit}"
        f"{hashtag_line(script_tags, extra_hashtags, skip_tags)}"
    )


def publish_time(offset_hours=0.0):
    """UTC RFC3339 time for YouTube's scheduled publishing, or None when scheduling is off."""
    delay = float(os.getenv("PUBLISH_DELAY_HOURS") or 0)
    if delay <= 0:
        return None
    when = (datetime.now(timezone.utc) + timedelta(hours=delay + offset_hours)).replace(second=0, microsecond=0)
    stamp = when.strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[main] scheduled to go public at {stamp} (Philippine time {when + timedelta(hours=8):%Y-%m-%d %H:%M})")
    return stamp


def post_video(video: Path, title, description, tags, publish_at=None, thumb=None) -> str:
    if DRY:
        print("[main] DRY_RUN=1 -> skipping upload. File:", video)
        return "DRY_RUN"
    from upload import set_thumbnail, upload, upload_caption
    video_id = upload(str(video), title, description, tags, os.getenv("PRIVACY", "private"), publish_at)
    print(f"[main] uploaded: https://youtube.com/shorts/{video_id}  ({title})")
    srt = video.with_suffix(".srt")
    if not BURN_CAPTIONS and srt.exists():
        try:
            upload_caption(video_id, str(srt))
            print("[main] caption track uploaded")
        except Exception as e:  # noqa: BLE001  (video is already uploaded; don't fail the run)
            print(f"[main] WARNING caption upload failed: {e}")
    if thumb:
        try:
            set_thumbnail(video_id, str(thumb))
            print("[main] custom thumbnail set")
        except Exception as e:  # noqa: BLE001
            print(f"[main] WARNING thumbnail upload failed: {e}")
    return video_id


def save(used, entry):
    used.append(entry)
    USED.write_text(json.dumps(used, indent=2, ensure_ascii=False))


# ---------- modes ----------
def run_single(used):
    script = generate([u["topic"] for u in used])
    narration = " ".join(s["text"] for s in script["segments"])
    print(f"[main] topic: {script['topic']}\n[main] script: {narration}")

    video = OUT / "short.mp4"
    secs = build_video(script, ROOT / "work", video)
    credits = list(CREDITS)
    print(f"[main] video built: {secs:.1f}s")

    thumb = None
    if os.getenv("THUMBNAILS", "0") == "1":
        try:
            from make_thumbnail import make_thumbnail  # lazy: a missing Pillow must not stop the video
            thumb = OUT / "thumb.jpg"
            make_thumbnail(ROOT / "work" / "thumb_base.jpg", script["title"], thumb, CHANNEL_HANDLE)
        except Exception as e:  # noqa: BLE001
            print(f"[main] WARNING thumbnail not built: {e}")
            thumb = None

    title = script["title"].replace("#Shorts", "").strip()
    description = make_description(narration, script["source"], script["tags"], credits=credits)
    tags = list(dict.fromkeys(script["tags"] + ["Shorts", "did you know", "geography", "geography facts", "world facts"]
                              + ([script["place"]] if script.get("place") else [])))
    video_id = post_video(video, title, description, tags, publish_time(), thumb)
    save(used, {"topic": script["topic"], "title": title, "video_id": video_id})


def run_story(used):
    story = generate_story([u["topic"] for u in used])
    parts = story["parts"]
    n = len(parts)
    narr = [" ".join(s["text"] for s in p["segments"]) for p in parts]
    print(f"[main] story: {story['topic']} ({n} parts)")
    for i, t in enumerate(narr, 1):
        print(f"[main] PART {i}: {t}")

    videos, credits = [], []
    for i, p in enumerate(parts):
        video = OUT / f"part{i + 1}.mp4"
        outro = PART_OUTRO.format(next=i + 2) if i < n - 1 else None  # last part keeps the normal subscribe ender
        build_video({"segments": p["segments"]}, ROOT / "work" / f"part{i + 1}", video, outro_text=outro)
        videos.append(video)
        credits.append(list(CREDITS))
    print(f"[main] all {n} parts built")

    base = story["title"].strip()
    tags = list(dict.fromkeys(story["tags"] + ["Shorts", "did you know", "geography", "history", "geography stories", "world facts"]))
    extra = ["#GeographyStories", "#History"]
    ids = []
    for i, video in enumerate(videos):
        desc = make_description(narr[i], story["source"], story["tags"], extra, credits=credits[i])
        ids.append(post_video(video, f"{base} (Part {i + 1})", desc, tags, publish_time(i * PART_GAP_HOURS)))
    save(used, {"topic": story["topic"], "title": base, "video_id": ids[0], "part_ids": ids, "mode": "story"})


def run_ranking(used):
    data = generate_ranking([u["topic"] for u in used])
    script = build_script(data)
    narration = " ".join(s["text"] for s in script["segments"])
    print(f"[main] ranking: {data['title']}  |  data: {data['data_period']}  |  source: {data['source']}")
    print(f"[main] script: {narration}")

    video = OUT / "short.mp4"
    secs = build_video(script, ROOT / "work", video)
    print(f"[main] video built: {secs:.1f}s")

    title = data["title"].strip()
    # No names or values in the description: the reveal stays in the video.
    note = (f"Ranked by {data['criterion']} in {data['scope']} ({period_phrase(data['data_period'])}). "
            "Figures are as published by the source and may have changed since.")
    description = make_description(note, data["source"], data["tags"], ["#Top5"], credits=list(CREDITS))
    tags = list(dict.fromkeys(data["tags"] + ["Shorts", "did you know", "top 5", "geography", "geography facts", "world facts"]))
    video_id = post_video(video, title, description, tags, publish_time())
    save(used, {"topic": data["topic"], "title": title, "video_id": video_id, "mode": "ranking"})


def main():
    OUT.mkdir(exist_ok=True)
    used = json.loads(USED.read_text()) if USED.exists() else []
    mode = (os.getenv("STORY_MODE") or "single").strip().lower()
    if mode == "mix":  # mostly paradox stories; every RANKING_EVERY-th video is a Top 5 ranking
        every = int(os.getenv("RANKING_EVERY") or 4)
        mode = "ranking" if every > 0 and (len(used) + 1) % every == 0 else "single"
        print(f"[main] mix -> {mode} (video #{len(used) + 1}, ranking every {every})")
    print("[main] mode:", mode)
    if mode == "ranking":
        run_ranking(used)
    elif mode in ("two_part", "story", "multi"):
        run_story(used)
    else:
        run_single(used)


if __name__ == "__main__":
    main()
