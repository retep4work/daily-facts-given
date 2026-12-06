"""Pipeline entry point: script -> video(s) -> upload -> remember topic.

STORY_MODE=single    (default) one video
STORY_MODE=two_part  a connected Part 1 + Part 2 story, written together and linked to each other
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from generate_script import generate, generate_story  # noqa: E402
from make_video import BURN_CAPTIONS, build_video  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
USED = ROOT / "used_facts.json"
OUT = ROOT / "output"
CHANNEL_NAME = "Daily Facts Given"
CHANNEL_HANDLE = "@dailyfactsgiven"
CHANNEL_CTA = f"Follow {CHANNEL_NAME} ({CHANNEL_HANDLE}) for a new fact from around the world every day. Facts given. Every day."
PART1_OUTRO = os.getenv("PART1_OUTRO") or "Subscribe for Part 2!"
LINK_PARTS = os.getenv("LINK_PARTS") == "1"  # 1 = put Part 1/Part 2 links in the descriptions (off: link via Studio's Related video)
PART2_GAP_HOURS = float(os.getenv("PART2_GAP_HOURS") or 6)  # only used when scheduling (PUBLISH_DELAY_HOURS > 0)
DRY = os.getenv("DRY_RUN") == "1"


# ---------- helpers ----------
def hashtag_line(script_tags, extra=()):
    seen, out = set(), []
    for h in ["#" + t.replace(" ", "") for t in script_tags[:5]] + [
        "#Shorts", "#DidYouKnow", "#Geography", "#GeographyFacts", "#WorldFacts", *extra]:
        if h.lower() not in seen:  # no duplicates like #geography and #Geography
            seen.add(h.lower())
            out.append(h)
    return " ".join(out)


def make_description(narration, source, script_tags, extra_hashtags=(), top_line=""):
    top = f"{top_line}\n\n" if top_line else ""
    return (
        f"{top}{narration}\n\nSource to verify: {source}\n\n"
        f"{CHANNEL_CTA}\n\nStock footage: Pexels (pexels.com) and Pixabay (pixabay.com)\n\n"
        f"{hashtag_line(script_tags, extra_hashtags)}"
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
    description = make_description(narration, script["source"], script["tags"])
    tags = list(dict.fromkeys(script["tags"] + ["Shorts", "did you know", "geography", "geography facts", "world facts"]))
    video_id = post_video(video, title, description, tags, publish_time(), thumb)
    save(used, {"topic": script["topic"], "title": title, "video_id": video_id})


def run_two_part(used):
    story = generate_story([u["topic"] for u in used])
    n1 = " ".join(s["text"] for s in story["part1"]["segments"])
    n2 = " ".join(s["text"] for s in story["part2"]["segments"])
    print(f"[main] story: {story['topic']}\n[main] PART 1: {n1}\n[main] PART 2: {n2}")

    v1, v2 = OUT / "part1.mp4", OUT / "part2.mp4"
    build_video({"segments": story["part1"]["segments"]}, ROOT / "work" / "part1", v1, outro_text=PART1_OUTRO)
    build_video({"segments": story["part2"]["segments"]}, ROOT / "work" / "part2", v2)  # normal subscribe ender
    print("[main] both parts built")

    base = story["title"].strip()
    t1, t2 = f"{base} (Part 1)", f"{base} (Part 2)"
    tags = list(dict.fromkeys(story["tags"] + ["Shorts", "did you know", "geography", "history", "geography stories", "world facts"]))
    extra = ["#GeographyStories", "#History"]

    d1 = make_description(n1, story["source"], story["tags"], extra)
    d2 = make_description(n2, story["source"], story["tags"], extra)
    if not LINK_PARTS:
        id1 = post_video(v1, t1, d1, tags, publish_time())
        id2 = post_video(v2, t2, d2, tags, publish_time(PART2_GAP_HOURS))
    else:
        # Part 2 goes up first so Part 1's description can link to it; then Part 2 gets the link back to Part 1.
        id2 = post_video(v2, t2, d2, tags, publish_time(PART2_GAP_HOURS))
        d1 = make_description(n1, story["source"], story["tags"], extra,
                              top_line="" if DRY else f"Part 2: https://youtube.com/shorts/{id2}")
        id1 = post_video(v1, t1, d1, tags, publish_time())
        if not DRY:
            try:
                from upload import prepend_to_description
                prepend_to_description(id2, f"Part 1: https://youtube.com/shorts/{id1}")
                print("[main] linked Part 2 back to Part 1")
            except Exception as e:  # noqa: BLE001
                print(f"[main] WARNING could not add Part 1 link to Part 2: {e}")
    save(used, {"topic": story["topic"], "title": base, "video_id": id1, "part2_id": id2, "mode": "two_part"})


def main():
    OUT.mkdir(exist_ok=True)
    used = json.loads(USED.read_text()) if USED.exists() else []
    mode = (os.getenv("STORY_MODE") or "single").strip().lower()
    print("[main] mode:", mode)
    (run_two_part if mode == "two_part" else run_single)(used)


if __name__ == "__main__":
    main()
