"""Step 2: turn a script into a captioned 1080x1920 video (voice + stock footage)."""
import asyncio
import os
import random
import re
import subprocess
from pathlib import Path

import edge_tts
import requests

VOICE = os.getenv("TTS_VOICE", "en-US-GuyNeural")
RATE = os.getenv("TTS_RATE", "+8%")  # slightly faster = more Shorts-like
W, H = 1080, 1920
# Spoken + captioned ender added to every video. Set OUTRO_TEXT to "" to disable.
OUTRO_TEXT = os.getenv("OUTRO_TEXT", "Subscribe to Daily Facts Given for more facts!")
OUTRO_VISUAL = os.getenv("OUTRO_VISUAL", "earth from space")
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
async def _tts(text: str, mp3: Path):
    try:
        comm = edge_tts.Communicate(text, VOICE, rate=RATE, boundary="WordBoundary")
    except TypeError:  # older edge-tts without the boundary argument
        comm = edge_tts.Communicate(text, VOICE, rate=RATE)
    words = []
    with open(mp3, "wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 1e7
                words.append((chunk["text"], start, start + chunk["duration"] / 1e7))
    return words


def _even_words(text: str, total: float):
    toks = text.split()
    step = total / max(len(toks), 1)
    return [(t, i * step, (i + 1) * step) for i, t in enumerate(toks)]


# ---------- captions (ASS) ----------
def _ts(sec: float) -> str:
    cs = int(round(sec * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def build_ass(chunks: list[tuple[str, float, float]]) -> str:
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {W}\nPlayResY: {H}\nWrapStyle: 0\n\n"
        "[V4+ Styles]\n"
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,"
        "Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,"
        "Alignment,MarginL,MarginR,MarginV,Encoding\n"
        f"Style: Default,DejaVu Sans,{CAPTION_SIZE},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,"
        "-1,0,0,0,100,100,0,0,1,5,2,2,90,90,560,1\n\n"
        "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    )
    lines = [
        f"Dialogue: 0,{_ts(s)},{_ts(e)},Default,,0,0,0,,{t.upper()}"
        for t, s, e in chunks
    ]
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


# ---------- stock footage (Pixabay and/or Pexels, both free APIs) ----------
def _fetch_pexels(query: str, used_ids: set, dest: Path, require_match: bool = False) -> bool:
    r = requests.get(
        "https://api.pexels.com/videos/search",
        headers={"Authorization": os.environ["PEXELS_API_KEY"]},
        params={"query": query, "orientation": "portrait", "size": "medium", "per_page": 15},
        timeout=30,
    )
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
    if require_match and best_score == 0:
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
    if require_match and best_score == 0:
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


def fetch_clip(query: str, used_ids: set, dest: Path, require_match: bool = False) -> bool:
    """Try each stock provider that has an API key. Order via STOCK_ORDER (default: pexels,pixabay)."""
    table = {"pexels": (_fetch_pexels, "PEXELS_API_KEY"), "pixabay": (_fetch_pixabay, "PIXABAY_API_KEY")}
    order = [p.strip().lower() for p in (os.getenv("STOCK_ORDER") or "pexels,pixabay").split(",")]
    providers = [table[p][0] for p in order if p in table and os.getenv(table[p][1])]
    if not providers:
        raise RuntimeError("Set PEXELS_API_KEY and/or PIXABAY_API_KEY")
    for fn in providers:
        try:
            if fn(query, used_ids, dest, require_match):
                return True
        except requests.RequestException as e:
            print(f"[video] {fn.__name__} failed for '{query}': {e}")
    return False


# ---------- main builder ----------
def build_video(script: dict, workdir: Path, out_path: Path, outro_text: str | None = None) -> float:
    workdir.mkdir(parents=True, exist_ok=True)
    segs = list(script["segments"])
    outro = OUTRO_TEXT if outro_text is None else outro_text
    if outro.strip():
        segs.append({"text": outro.strip(), "visual": OUTRO_VISUAL})
    used_ids: set = set()
    seg_videos, seg_audios, all_words = [], [], []
    t = 0.0

    for i, seg in enumerate(segs):
        mp3 = workdir / f"a{i}.mp3"
        words = asyncio.run(_tts(seg["text"], mp3))
        dur = duration(mp3)
        if not words:
            words = _even_words(seg["text"], dur)
        all_words += [(w, a + t, b + t) for w, a, b in words]
        seg_audios.append(mp3)

        raw = workdir / f"clip{i}.mp4"
        # 1) the specific phrase, 2) a simpler alternative phrase (both must really match),
        # 3) generic fallbacks so a video is never blocked
        ok = False
        for q in (seg["visual"], seg.get("visual_alt")):
            if q and not ok:
                ok = fetch_clip(q, used_ids, raw, require_match=True)
        for q in FALLBACK_QUERIES:
            if ok:
                break
            ok = fetch_clip(q, used_ids, raw)
        if not ok:
            raise RuntimeError(f"No stock clip found for '{seg['visual']}'")

        seg_mp4 = workdir / f"v{i}.mp4"
        run([
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", str(raw), "-t", f"{dur:.3f}",
            "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps=30,setsar=1",
            "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
            str(seg_mp4),
        ])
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

    if BURN_CAPTIONS:
        (workdir / "subs.ass").write_text(build_ass(caption_chunks(all_words, 0, 3)), encoding="utf-8")
        vcodec = ["-vf", "ass=subs.ass", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p"]
    else:
        vcodec = ["-c:v", "copy"]  # clean video, no text embedded
    run([
        "ffmpeg", "-y", "-i", "video.mp4", "-i", "audio.m4a", *vcodec,
        "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-shortest",
        "-movflags", "+faststart", str(out_path.resolve()),
    ], cwd=workdir)
    return t
