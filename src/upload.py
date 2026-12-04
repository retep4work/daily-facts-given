"""Step 3: upload the finished video to YouTube via the Data API v3 (free quota)."""
import os
import time

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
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


def upload(path: str, title: str, description: str, tags: list[str], privacy: str = "private") -> str:
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:4900],
            "tags": tags[:15],
            "categoryId": "27",  # Education
        },
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(path, mimetype="video/mp4", chunksize=-1, resumable=True)
    req = _service().videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    return resp["id"]
