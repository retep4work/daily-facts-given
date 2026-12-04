"""Pipeline entry point: script -> video -> upload -> remember topic."""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from generate_script import generate  # noqa: E402
from make_video import BURN_CAPTIONS, build_video  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
USED = ROOT / "used_facts.json"
OUT = ROOT / "output"
CHANNEL_NAME = "Daily Facts Given"
CHANNEL_HANDLE = "@dailyfactsgiven"
CHANNEL_CTA = f"Follow {CHANNEL_NAME} ({CHANNEL_HANDLE}) for a new fact from around the world every day. Facts given. Every day."


def main():
    OUT.mkdir(exist_ok=True)
    used = json.loads(USED.read_text()) if USED.exists() else []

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
            print("[main] thumbnail built:", thumb)
        except Exception as e:  # noqa: BLE001
            print(f"[main] WARNING thumbnail not built: {e}")
            thumb = None

    title = script["title"].strip()
    if "#shorts" not in title.lower():
        title = f"{title} #Shorts"
    hashtags = " ".join("#" + t.replace(" ", "") for t in script["tags"][:5])
    description = (
        f"{narration}\n\nSource to verify: {script['source']}\n\n"
        f"{CHANNEL_CTA}\n\nStock footage: Pixabay / Pexels\n\n"
        f"{hashtags} #Shorts #DidYouKnow #Geography #GeographyFacts #WorldFacts"
    )
    tags = list(dict.fromkeys(script["tags"] + ["Shorts", "did you know", "geography", "geography facts", "world facts"]))

    video_id = "DRY_RUN"
    if os.getenv("DRY_RUN") == "1":
        print("[main] DRY_RUN=1 -> skipping upload. File:", video)
    else:
        from upload import set_thumbnail, upload, upload_caption
        publish_at = None
        delay = float(os.getenv("PUBLISH_DELAY_HOURS") or 0)
        if delay > 0:
            when = (datetime.now(timezone.utc) + timedelta(hours=delay)).replace(second=0, microsecond=0)
            publish_at = when.strftime("%Y-%m-%dT%H:%M:%SZ")
            ph = when + timedelta(hours=8)
            print(f"[main] scheduled to go public at {publish_at} (Philippine time {ph:%Y-%m-%d %H:%M})")
        video_id = upload(str(video), title, description, tags, os.getenv("PRIVACY", "private"), publish_at)
        print(f"[main] uploaded: https://youtube.com/shorts/{video_id}")
        srt = video.with_suffix(".srt")
        if not BURN_CAPTIONS and srt.exists():
            try:
                upload_caption(video_id, str(srt))
                print("[main] caption track uploaded")
            except Exception as e:  # noqa: BLE001  (video is already live; don't fail the run)
                print(f"[main] WARNING caption upload failed: {e}")

        if thumb:
            try:
                set_thumbnail(video_id, str(thumb))
                print("[main] custom thumbnail set")
            except Exception as e:  # noqa: BLE001  (video is already uploaded; don't fail the run)
                print(f"[main] WARNING thumbnail upload failed: {e}")

    used.append({"topic": script["topic"], "title": title, "video_id": video_id})
    USED.write_text(json.dumps(used, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
