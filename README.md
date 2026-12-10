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

## Get started (Mac)
1. On this page click the green **Code** button, then **Download ZIP**, and unzip it (or `git clone` the repo).
2. Open the folder and double-click **Start Clipping Tool.command**.
   - If macOS says it can't be opened, right-click it, choose **Open**, then **Open** again.
     (Or go to System Settings → Privacy & Security and click **Open Anyway**.)
   - The first run installs everything it needs (Homebrew, Python, ffmpeg, deno). It can ask for your Mac
     password and takes 10–20 minutes. Later runs start in seconds.
3. Your browser opens the tool. The first time, it asks for two things, saved only on your Mac:
   - **A Gemini API key**: free from https://aistudio.google.com/apikey (click *Create API key*).
   - **Your YouTube cookies file**: install the Chrome extension *Get cookies.txt LOCALLY*, open youtube.com
     while signed in, click the extension, then *Export*, and choose that file. This stops YouTube's
     "confirm you're not a bot" errors.

Keep the black Terminal window open while you use the tool. Close it to stop the tool.

## Updating
Download the new version and replace the files in your tool folder (or replace the whole folder), then
double-click **Start Clipping Tool.command** again. Your key, YouTube sign-in and save folder are kept in
`~/.clipping-tool/` on your Mac, outside the tool's folder, so you never set them up again. Any new Python
packages install automatically.

## Command line (optional)
```bash
.venv/bin/python clip.py "https://www.youtube.com/watch?v=..." --clips 5 --mode crop
```

Output: clips are saved to `Movies/Clipping Tool` unless you pick another folder with
**Choose folder…** on the page (it's remembered), or pass `--out <folder>` on the
command line. The finished videos are saved directly in that folder, named after their titles. Each video's
title, description and hashtags go in a `.txt` with the same name inside a `Clip Details` subfolder:

```
Your folder/
├── GTA 6 Ending Broke iShowSpeed.mp4
└── Clip Details/
    └── GTA 6 Ending Broke iShowSpeed.txt
```

Advanced settings (clip length, viral score bar, Whisper model, OpenAI instead of Gemini) are listed in
`.env.example`.

Only download videos you own or have permission to reuse.
