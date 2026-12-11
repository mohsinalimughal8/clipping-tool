# Channel watcher: keep every channel stocked automatically

## Why
The user runs YouTube Shorts channels fed by clips of other creators' long videos. Today they paste each video
into Create clips by hand. They want the loop to run on its own: watch chosen source channels, clip their new
videos, and let the Scheduler post them, so a channel never runs out of content and no one has to press anything.

## Goals
- The user adds source channel links and picks which of their own channels (Scheduler channels) receives the clips.
- Only videos posted after a source is added are ever clipped. Older videos are never clipped.
- New videos are found when the tool starts and once a day while it runs.
- Each receiving channel is kept stocked with about a week of content. When it has less, the tool clips the
  newest found video by itself and keeps going until the week is covered. No user action.
- Clips go into the receiving channel's folder; the existing Scheduler uploads and schedules them.
- As soon as YouTube accepts a scheduled upload, the clip and its .txt are deleted (all channels).

## Non-goals
- Clipping a source channel's back catalogue.
- Shorts from source channels (only the regular Videos tab is watched).
- Running while the tool is closed or the computer is off (the Scheduler has the same rule).

## Anti-goals
- Spending AI (Gemini) money on clips that would sit unposted for weeks.
- Uploading the same clip twice, or clipping the same source video twice.
- Hitting YouTube's upload limits harder than today.

## Approaches considered
1. **Watcher inside the tool (chosen).** A background thread in the running app finds new videos and hands them to
   the same clip queue Create clips uses. Visible in the tool, works the same on Windows and Mac, no extra setup.
2. Separate background program or system timer (cron / Task Scheduler). Needs per-computer setup and is invisible
   in the tool. Rejected.
3. YouTube Data API to list channel uploads. Uses API quota and needs a sign-in. Rejected in favour of yt-dlp's
   listing of the channel's Videos tab, which downloads nothing and uses no quota.

## Behaviour (as decided)
**Sources.** A "Watched channels" section on the Scheduler page. Each entry: source channel link, which of the
user's channels receives its clips, On/Off, last check, last video clipped, problems. On adding, the source's
current videos are recorded as already seen.

**Finding new videos.** At start-up and then once every 24 hours, each source's newest ~15 Videos-tab entries are
listed (nothing downloaded). Unseen ones go onto the receiving channel's "to clip" list with the time they were
found. Live streams and premieres that haven't finished are left for a later check. A video on the list for more
than 7 days without being clipped is dropped.

**Deciding to clip (every hour, local only).** For each receiving channel:
runway = (time until its last scheduled video goes live) + (clips waiting in its folder ÷ its daily pace).
Daily pace = the channel's "Max going live per day", or the upload limit YouTube showed for it, whichever is lower.
If runway < the channel's target (default 7 days, a per-channel setting), the newest video on its list is clipped.
When that job ends, it is re-evaluated straight away, so clipping continues until the week is covered.
Only one watcher job per receiving channel at a time. Several sources feeding one channel share one list,
newest first.

**Clipping.** A normal job in the existing queue (shown on Create clips) with the usual defaults: Auto number of
clips, crop, lower captions. Destination = the receiving channel's folder.

**Failures.** A video that fails to clip is retried at the next hourly check; after 3 failures it is dropped and
the reason shown on the watched channel.

**Delete after scheduling.** In the Scheduler, once YouTube accepts an upload that has a publish time, the video
and its .txt are deleted immediately. The fingerprint and history are kept, so the clip can never be uploaded
again and the "going live" list still works. Trade-off: no local copy is kept until it goes live.

## Left to the builder
- Storage: a `watch.json` in the data folder (kept by updates).
- Exact layout of the new section, following the existing Scheduler page style.
- Counting waiting clips must include files written in the last 2 minutes (the Scheduler's settle time), so a
  just-finished job counts toward the runway.
