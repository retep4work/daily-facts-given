"""Step 3: upload the finished video to YouTube via the Data API v3 (free quota)."""
import os
import time

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",  # needed to upload caption tracks
]


def _service():
    creds = Credentials(
        None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
        scopes=SCOPES,
    )
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def upload_caption(video_id: str, srt_path: str, language: str = "en", name: str = "English") -> None:
    """Attach an .srt as a real YouTube caption track (viewers toggle it with CC)."""
    yt = _service()
    last = None
    for wait in (5, 20, 60):  # the video may still be processing right after upload
        try:
            yt.captions().insert(
                part="snippet",
                body={"snippet": {"videoId": video_id, "language": language, "name": name, "isDraft": False}},
                media_body=MediaFileUpload(srt_path, mimetype="application/octet-stream"),
            ).execute()
            return
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(wait)
    raise RuntimeError(f"caption upload failed: {last}")


def set_thumbnail(video_id: str, image_path: str, max_wait: int = 300) -> None:
    """Shorts need the video to finish processing before a custom thumbnail sticks."""
    yt = _service()
    waited = 0
    while waited <= max_wait:
        items = yt.videos().list(part="processingDetails", id=video_id).execute().get("items", [])
        status = items[0].get("processingDetails", {}).get("processingStatus") if items else None
        if status == "succeeded":
            break
        if status == "failed":
            raise RuntimeError("YouTube reports the video processing failed")
        time.sleep(15)
        waited += 15
    yt.thumbnails().set(
        videoId=video_id,
        media_body=MediaFileUpload(image_path, mimetype="image/jpeg"),
    ).execute()


def prepend_to_description(video_id: str, extra: str) -> None:
    """Put a line (e.g. a link to the other part) at the top of an existing video's description."""
    yt = _service()
    sn = yt.videos().list(part="snippet", id=video_id).execute()["items"][0]["snippet"]
    body = {k: sn[k] for k in ("title", "categoryId", "tags", "defaultLanguage", "defaultAudioLanguage") if k in sn}
    body["description"] = (extra + "\n\n" + sn.get("description", ""))[:4900]
    yt.videos().update(part="snippet", body={"id": video_id, "snippet": body}).execute()


def upload(path: str, title: str, description: str, tags: list[str],
           privacy: str = "private", publish_at: str | None = None) -> str:
    """Upload a video. With publish_at (UTC, e.g. 2026-12-05T02:00:00Z) it is stored as a
    private *scheduled* video that YouTube publishes automatically at that time."""
    yt = _service()
    for lang in ("en-US", "en"):  # Video language: English (United States); fall back to plain "en"
        body = {
            "snippet": {
                "title": title[:100],
                "description": description[:4900],
                "tags": tags[:15],
                "categoryId": "27",  # Education
                "defaultLanguage": lang,
                "defaultAudioLanguage": lang,
            },
            "status": {
                "privacyStatus": "private" if publish_at else privacy,
                "selfDeclaredMadeForKids": False,
            },
        }
        if publish_at:
            body["status"]["publishAt"] = publish_at
        try:
            media = MediaFileUpload(path, mimetype="video/mp4", chunksize=-1, resumable=True)
            req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
            resp = None
            while resp is None:
                _, resp = req.next_chunk()
            return resp["id"]
        except HttpError as e:
            if lang == "en-US" and "language" in str(e).lower():
                print(f"[upload] language en-US rejected, retrying with 'en': {e}")
                continue
            raise
    raise RuntimeError("upload failed")
