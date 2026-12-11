# Clipping Tool

Turns a long video (YouTube link or uploaded file) into 40–60 second vertical YouTube Shorts with
animated word-by-word captions, plus a ready-to-paste title, description and hashtags for each clip.

## How it works
**YouTube links (any length, including 10+ hours). Nothing is downloaded except the finished clips:**
1. YouTube's own transcript is fetched (in seconds, with no download).
2. **Gemini watches the video online** in 30-minute parts (4 at a time), using what it sees and hears plus
   the transcript. It picks the strongest moments and writes a title, description and hashtags for each.
3. Only the chosen 40–60s sections are downloaded in 1080p.
4. Each section is transcribed locally with Whisper, which gives more accurate word timing for the captions.
5. **Render**: each clip is cut to 9:16 (1080×1920). The crop follows the speaker's face, or you can pick
   full frame on a blurred background. Captions are burned in, audio is normalised to YouTube loudness,
   and the file is encoded as H.264/AAC.

**Uploaded files:** transcribed locally with Whisper, then the AI picks the moments from the transcript.

Notes: Gemini can only watch *public* YouTube videos. If watching fails (for example a private video, or the
free tier's daily limit on YouTube video), the tool falls back to the transcript for that part.
If a video has no captions, only its audio is downloaded and transcribed locally.

**Viral score and number of clips:** every moment is rated 0–20 on five things (hook, emotion, makes sense
without context, payoff, shareability), adding up to a score out of 100. "Number of clips" defaults to **Auto**,
which keeps every moment scoring 70+ (change it with `MIN_VIRAL_SCORE` in `.env`), so long videos give more clips.
Pick "Best N" for a fixed number. Gemini can watch about the first 16.7 hours of a YouTube video; past that the
transcript is used.

## Start it (Windows and Mac)
**New users: open `START HERE.html`.** It explains every step in plain words.

- **Windows:** double-click `Start Clipping Tool.bat`
- **Mac:** double-click `Start Clipping Tool.command`

The first start installs everything into this folder (Python, ffmpeg with caption support, and the YouTube download
helper). Nothing else needs to be installed, and nothing is installed outside the folder. The browser opens at
http://127.0.0.1:5050. Then open **Setup** to add your AI key (and, optionally, connect YouTube).

Personal data (AI key in `.env`, `client_secret.json`, `tokens/`, `youtube_cookies.txt`, `channels.json`,
`settings.json`) is kept outside the tool's folder, in `%APPDATA%\Clipping Tool` on Windows and
`~/Library/Application Support/Clipping Tool` on a Mac (override with `CLIPPER_DATA_DIR`). Older versions kept these
files in the tool's folder; they're moved there automatically on first start. New installs save clips and channel
folders under the computer's Videos (Movies on a Mac) folder.

Command line (after the first start):
```bash
.venv/bin/python clip.py "https://www.youtube.com/watch?v=..." --mode crop   # Windows: .venv\Scripts\python clip.py ...
```

Output: pick a folder with **Choose folder…** on the page (it's remembered), or pass `--out <folder>` on the
command line. The finished videos are saved directly in that folder, named after their titles. Each video's
title, description and hashtags go in a `.txt` with the same name, right next to the video:

```
Your folder/
├── GTA 6 Ending Broke iShowSpeed.mp4
└── GTA 6 Ending Broke iShowSpeed.txt
```

## YouTube Scheduler
Open the **Scheduler** tab (http://127.0.0.1:5050/scheduler). Each channel gets **its own folder** (in `Channels/<name>/` by default, or
any folder you pick), connected to that channel's YouTube account.

**Schedule all now** uploads every video in the folder right away, one after the other (oldest first). Each video
gets its own **publish time** and YouTube publishes it then. So the computer only needs to be on while the uploads run.
When the channel says "All caught up", you can turn it off.

- **Publish times**: "Hours between publish times" plus a random ± offset, a daily cap, and a publishing window
  (e.g. 09:00–23:00). New batches continue after the last scheduled video, and a full day spills into the next day's
  window. The page shows the time each waiting video would get before you start.
- **Auto-schedule** (toggle): while the app is running, videos added to the folder are uploaded and scheduled
  automatically.
- **No repeats, no clutter**: as soon as YouTube has a video, its `.mp4` and `.txt` are deleted from the folder
  (YouTube publishes it by itself at its time). A fingerprint of every uploaded file is kept, so if the same file
  shows up again it's removed, not scheduled again. If a scheduled video is deleted on YouTube, or never goes public,
  the page warns you.
- **Safe failures**: if an upload fails, the video stays in the folder and is retried in 15 minutes (skipped after
  3 failures). If the API's daily quota runs out, the rest wait until it resets (midnight Pacific) and continue
  then, as long as the app is running. If a sign-in expires, the channel shows "Reconnect".
- Files changed in the last 2 minutes are ignored, so half-rendered or half-copied videos are never uploaded.
- Title, description and hashtags come from the `.txt` with the same name next to the video (the older
  `Clip Details/<same name>.txt` also works); otherwise the file name
  is used as the title.
- **Hashtags for videos without any:** if a video has no `.txt`, or its `.txt` has no hashtags, the AI watches the
  video and picks hashtags that are trending right now for its topic (it searches Google for what's current).
  `#shorts #shortvideo #viral` are always included. They're saved into the video's `.txt` before the upload, so
  this happens once per video. Without an AI key, just those three are added.
- Visibility "Unlisted now" or "Private now" uploads without a schedule (YouTube can only schedule public videos).
- In the Clipper, choose **Channel: …** under "Save clips to" to send new clips straight into a channel's folder.

## Watching channels (fully automatic)
On the Scheduler page, under **Watched channels**, paste a YouTube channel link and choose which of your channels
gets its clips. From then on:

- When the tool starts, and once a day while it runs, it looks at each watched channel's newest videos (nothing is
  downloaded). Videos that were already there when you added the channel are never clipped; Shorts are skipped, and
  live streams wait until they've ended.
- Each of your channels keeps about **a week of videos lined up** (change it under Publishing settings → "Days to
  keep lined up"). Lined up = time until its last scheduled video goes live, plus the clips waiting in its folder at
  its daily pace. Whenever it's under that, the tool clips the **newest** found video into the channel's folder by
  itself, and keeps going until the week is covered. Turn on **Auto-schedule** for that channel so the clips are
  uploaded and scheduled too.
- A found video that isn't clipped within a week is dropped. One that fails to clip is tried again an hour later,
  and dropped after 3 tries (the reason shows under the watched channel).
- Clip jobs show on Create clips as "Watching: <video>", with your usual settings (Auto number of clips, fill the
  screen, lower captions). Nothing is clipped until an AI key is added in Setup.
- The tool (and the computer) must be running for any of this to happen.

### One-time Google setup
Follow **Setup → YouTube posting** in the app: it links to each Google Cloud page and says exactly what to click
(create a project, enable YouTube Data API v3, configure the sign-in screen as External, add yourself as a test user,
create a **Desktop app** OAuth client, then drop its JSON file on the page). It's saved as `client_secret.json`;
sign-ins are stored in `tokens/`. Keep both private. While the Google app is in "Testing", sign-ins expire every 7
days (the Scheduler shows Reconnect); publishing the app avoids that.

**Important limits from YouTube:**
- YouTube has restricted uploads from **unaudited** Google Cloud projects to private (scheduled videos then
  never go public). Check the current rule on https://developers.google.com/youtube/v3/docs/videos/insert, and
  after your first scheduled upload, confirm in YouTube Studio that it shows as "Scheduled", not locked private.
  The audit form: https://support.google.com/youtube/contact/yt_api_form
- Uploads have their own quota: by default **100 uploads a day** per Google Cloud project (1 unit each), shared
  by all connected channels. Other calls (like reading channel info) use the separate 10,000-unit daily budget.
  YouTube also caps how many videos **each channel** can upload in 24 hours. The cap is much lower for new or
  unverified channels (verify yours at https://www.youtube.com/verify to raise it). The first time a channel hits
  its cap, the tool remembers how many went through and from then on uploads about that many a day, spread out,
  so it doesn't hit the limit again. The waiting videos continue by themselves while the app runs; the channel
  shows "Waiting for YouTube's daily limit" with the time the next one goes. Nothing is lost or deleted.
  See https://developers.google.com/youtube/v3/determine_quota_cost

## Getting the newest version
The newest version is always on GitHub: https://github.com/mohsinalimughal8/clipping-tool. Click **Code →
Download ZIP**, unzip it, and copy its files over your tool folder (or use it as a fresh folder).

## Releasing an update
Raise `__version__` in `clipper/__init__.py`, commit and push to GitHub. (`.venv/bin/python make_export.py` still
builds `dist/Clipping Tool.zip` if you want to send a zip directly.) Users replace the files in their tool folder with the new ones (START HERE.html explains
how). Their keys, sign-ins, channels and settings live outside the folder, so nothing needs setting up again.

## Sharing or moving the tool
The zip and the tool's folder contain no personal data, so they're safe to share. `.venv/`, `.tools/` and
`workspace/` are re-created by the start file if missing.

Only download videos you own or have permission to reuse.
