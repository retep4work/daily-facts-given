# Daily Facts Given: "Did You Know?" World Facts Auto Shorts Bot (100% free tools)

Every run: Gemini writes a "Did you know…?" script -> Edge TTS voice -> Pixabay stock footage ->
ffmpeg builds a clean 1080x1920 video -> uploads to YouTube -> uploads the subtitles as a separate caption track (CC). GitHub Actions runs it on a schedule.

## One-time setup (about 30 minutes)

### 1. Free API keys
- **Gemini:** https://aistudio.google.com/apikey -> Create key -> `GEMINI_API_KEY`
  (If the default model name is retired, set a repo variable `GEMINI_MODEL` to a current Flash model.)
- **Pixabay (stock footage):** sign up at https://pixabay.com, log in, open https://pixabay.com/api/docs/ -> your key is shown on the page -> `PIXABAY_API_KEY`
- **Pexels** is optional (their key issuance was paused at time of writing). If you ever get a key, add `PEXELS_API_KEY` and it is used as a backup source.

### 2. YouTube API access
1. https://console.cloud.google.com -> create a project -> enable **YouTube Data API v3**.
2. APIs & Services -> OAuth consent screen: External, add yourself as a test user,
   then **click "Publish app" (set to In production)**. If left in "Testing", the refresh
   token expires after 7 days and uploads will stop.
3. Credentials -> Create credentials -> OAuth client ID -> **Desktop app**. Download the JSON
   and save it as `client_secret.json` in this folder.
4. On your computer: `pip install -r requirements.txt` then `python src/get_refresh_token.py`.
   Log in with the Google account that owns your YouTube channel (pick the right channel).
   Copy the 3 values it prints.

### 3. GitHub
1. Create a GitHub repo (private is fine) and push this folder. Do NOT commit `client_secret.json`.
2. Repo -> Settings -> Secrets and variables -> Actions -> **Secrets**, add:
   `GEMINI_API_KEY`, `PIXABAY_API_KEY`, `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN`
3. Actions tab -> "Post a Did You Know Short" -> **Run workflow** to test.

### 4. Go live safely
The workflow uploads as **private** by default. Check the first several videos in YouTube Studio
for accuracy and quality. When happy, add a repo **Variable** (Settings -> Variables) named
`PRIVACY` with value `public`.

> Note: uploads from new, unverified Google API projects may be forced to private by YouTube
> until the project passes Google's API compliance audit. If your "public" uploads stay private,
> that is why. Fallback: keep PRIVACY=private, then bulk-publish/schedule from YouTube Studio.

## Subtitles
Subtitles are NOT burned into the video. An `.srt` file is generated and uploaded as an English
caption track, which viewers can switch on/off with CC. To burn them into the video instead, set
`BURN_CAPTIONS=1`. Re-run `src/get_refresh_token.py` if you made your token before this version
(captions need the extra `youtube.force-ssl` scope). Quota: video upload 1600 + caption 400 = 2000
units, so the default 10,000/day allows about 5 posts per day.

## Local test (no upload)
```
export GEMINI_API_KEY=... PIXABAY_API_KEY=... DRY_RUN=1
python src/main.py      # result: output/short.mp4
```
Needs `ffmpeg` and the DejaVu Sans font installed.

## Customize
- Schedule: edit the `cron` line in `.github/workflows/post.yml` (times are UTC).
- Voice: set env/variable `TTS_VOICE` (run `edge-tts --list-voices`), speed via `TTS_RATE`.
- Channel name / description footer: edit `CHANNEL_NAME`, `CHANNEL_HANDLE` and `CHANNEL_CTA` in `src/main.py`.
- Topics: the channel starts with **geography facts**. Edit GEOGRAPHY_THEMES / REGIONS in `src/generate_script.py`.
  To switch back to mixed random facts, add a repo variable `THEME_SET` = `general` (and pass it in the workflow `env:` block).
- Repeats are avoided via `used_facts.json`, which the workflow commits back automatically.

## Keeping the channel monetizable
YouTube demonetizes mass-produced, templated content. Review scripts, fact-check, vary
topics, and consider adding your own voice, intro, or commentary over time.
Public repos' scheduled workflows are paused after 60 days with no repo activity; check Actions occasionally.
