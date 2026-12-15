---
name: video-bridge
description: Watch and listen to videos. Use this whenever a message contains a video link (YouTube, youtu.be, Instagram Reel, TikTok, Shorts) or a path to a video file (.mp4, .mov, .webm, .mkv), even if the user never says "analyze" or "watch", and even when the question sounds like it could be answered from the title. Covers questions like "how did they do this transition", "what song/sound is this", "make this in Blender/Resolve/After Effects", "time my edit to this", "what happens at 1:12", and timing a build to the user's own music track. You CAN watch videos with this skill, so never tell the user you can't, and never answer about a video from its title, caption or memory alone.
---

# Video Bridge

The video-bridge MCP server lets you see and hear a video. Gemini watches and listens and writes down what it perceives. The user's PC measures exact timing: beats, hits, cuts, motion and every frame. Use both: Gemini tells you **what** happens, and the PC tells you **when**, to the frame.

Tools: `analyze`, `frames`, `ask_gemini`, `measure_track`, `queue_status`, `doctor`.

## When a video shows up

Call `analyze` straight away, before you answer anything about the video. Don't ask permission and don't ask how to download it. The user sent the link so that you'd look at it.

- `source`: the link or file path, exactly as given.
- `request`: what the user wants, in their words. It steers what Gemini looks for.
- `start` / `end`: if the user names a part ("at 23:38, the next 5 minutes", "the drop around 1:10"), pass that window as `start="23:38", end="28:38"`. Leave them out for the whole video. Analyzing only the part they care about is faster and uses less of their free Gemini quota.
- `moments`: exact times the user points at ("the transition at 0:14"). Each one gets a frame-by-frame close-up.
- `local=true`: when the user says the video is private or must not be uploaded. See local-only mode below.

It takes one to a few minutes, so tell the user you're watching it, then wait.

If they asked you to make or recreate something from the video, the reply after you've read the results is a question, not a build: see "Making something from it" below.

### What analyze can return

- `"status": "ok"`: read the folder (next section).
- `"status": "running"`: it's still working. Call `analyze` again with exactly the same arguments to keep waiting; the work carries on in between and nothing is redone. Repeat until it returns something else.
- `"status": "choose_window"`: the video is long and no time was given. It returns the chapters and, when the video has speech, `transcript.json` (everything said, with times). Use them to find the part the request is about and call again with `start`/`end` (a few minutes at most). If it's still unclear which part they mean, show the user the likely options and ask.
- `"partial": "gemini_only"` (with status ok): the site blocked the download, so only Gemini's half came back. You have Gemini's descriptions of the picture and sound, but no measured times, frames, transcript or close-ups, and Gemini's times can be a second or more off. Say so in your answer. `ask_gemini` still works; `frames` doesn't.
- `"no_sound": true` (with status ok): the copy that could be downloaded has no audio (Instagram often does this). Cuts and motion are measured, but there are no beats, transcript or sound descriptions. Say so, don't describe or time anything to the music, and ask for the file with sound or for the song itself (`measure_track`) if the question is about the audio.
- `"status": "need_file"`: the site blocked the download. Ask the user to download the video and give you the file path, then analyze that.
- `warnings`: pass on anything that matters, such as a Gemini pass that failed and leaves part of the picture missing.
- `next_step`: what to do before anything else. It appears when the request asks you to make something.

## Reading the results

Read in this order, and stop when you have enough:

1. `MANIFEST.md`: what each file in the folder is.
2. `cue_sheet.json`: the merged timeline, and the main thing to read. Each line has a time, a `kind` and a `label`:
   - `perceived`: Gemini saw or heard it, and the time is approximate.
   - `measured`: the PC measured it (a cut, a motion spike, a strong hit). The time is exact, but there's no description.
   - `perceived + measured`: Gemini's description snapped to a measured time. These are the most trustworthy lines.
   - `bpm` and `summary` (Gemini's description of the picture and the sound) sit at the top.
3. `frames/`: contact sheets of numbered, timestamped thumbnails. Look at them when the question is visual.
4. The detail files, only when needed: `transcript.json` (what is said, with word times; in tutorials its `steps` are the spoken instructions), `beats.json` (every beat and hit, with strength), `motion.json` (camera and object motion, cuts), `scenes.json`, `loudness.json`, `closeups.json` and `gemini_closeup.json` (24 fps close-ups of the fastest moments).

All times everywhere are seconds in the **original** video, even when only a window was analyzed. Quote them as m:ss to the user.

## Who to believe

- **What is seen or heard** (instruments, sound design, effects, what changes in a transition, mood): believe Gemini. The PC can't describe sound.
- **When it happens** (the exact frame of a cut, beat times, BPM, how fast something moves): believe the PC's measurements. Gemini's times can be off by a second or more.
- When they disagree, say so, and check with `frames` before you pick one.

## When unsure, look closer

Don't guess. Guessing about a video you can actually inspect is the main way this goes wrong.

- `frames(start, end)` gives you every frame of a short window, and `fps` lowers the rate for longer spans. Use it to see exactly how a transition, a whip pan or a text animation is built, frame by frame.
- `ask_gemini(start, end, question)` asks Gemini about one short window at 24 fps, for example "what sound is on the hit at 0:41?" or "is that a zoom or a cut?". Keep the window to a few seconds. Each call uses a little of the free daily quota, so ask one focused question rather than many small ones.
- Both use the last analyzed video unless you pass `folder`.

## Making something from it

When the user wants to recreate the video (a Blender or Resolve script, After Effects steps, an edit plan):

- **Ask first, build second.** Unless they've already said, ask which music and which footage or images to use before you write any script or file. Make it your first reply after reading the results: a short summary of what that part of the video makes, then the question. Don't write a script with made-up timing first. The timing is the part that has to come from their track, and redoing a whole script afterwards wastes their time.
  - This holds even when the video is a tutorial with only a voiceover, when Gemini's audio pass failed, and when you could fill the gaps with placeholders. Placeholders for their photo, logo or footage are building without asking.
  - If `analyze` returned a `next_step`, follow it.
  - If they say there's no music, or to go ahead without it, build it on the video's own timing and say so.
- Run `measure_track(path)` on the user's music to get its BPM, beats and hits. Time the build to **their** track, matching the structure of the analyzed video (cut on the same kinds of hits, the same number of beats per shot, and so on).
- Point out what you took from the measurements and what from Gemini's descriptions, so the user knows which parts are exact.

## Local-only mode

`mode.txt` (and the `mode` that analyze returns) says `full` or `local-only`. Local-only is used when the user asks for it (`local=true`) or when no Gemini key is set up. Nothing leaves the PC.

In local-only mode you still have timing, beats, cuts, motion, frames and the transcript. You don't have any description of the sound. Say plainly that you can't describe the music, instruments or sound design in this mode. Don't fill the gap with guesses from the title or your own knowledge. `ask_gemini` returns a note saying the same. Visual questions can still be answered from the frames.

When the user calls a video private, personal or confidential, or says not to upload it, use `local=true` without being asked.

## If the tools aren't there

If the video-bridge tools are missing, or a call fails because the server can't be reached, the user's PC is probably off or the server isn't running.

1. Say so plainly: "I can't reach Video Bridge on your PC right now, so I haven't watched this."
2. If you can write files on the user's computer (Claude Code with the server stopped), queue the request so it runs when the server is back: append one JSON line to `~/.video-bridge/video-bridge-queue.jsonl`. Other requests may already be waiting in it, so add to the end (read it first, or use Edit) and never replace the file:
   `{"source": "<link>", "request": "<their words>", "start": null, "end": null, "local": false}`
   Otherwise (for example on the phone while the PC is off), ask the user to send the link again once the PC is on.
3. Don't describe the video, and don't answer from its title, caption or what you might already know about it. Saying you watched something you didn't is the one thing that must never happen.

When the user comes back to a queued video, call `analyze` with the same link and times: a finished queued run comes back at once (`from_queue`). `queue_status` lists what is still waiting and what finished.

## In a cloud session

In a Claude Code cloud session (`doctor` reports `cloud_session: true`), the tools run on a cloud machine, not the user's PC:

- The first call can take a minute or two longer while packages install.
- Sites often block downloads from cloud servers. YouTube still gets Gemini's view, because Gemini reads the link itself (`gemini_only`); Reels and TikToks may fail with `need_file`.
- Files on the user's computer aren't there. Ask them to upload the file, or to run it on their PC later for exact timing.
- If `doctor` says the Gemini key is missing, the user adds `GEMINI_API_KEY` as an environment variable in the cloud environment's settings (not in the chat). Cloud sessions also need network access to Google's API and the video sites.

## First use and setup

The first time the tools are used in a conversation, or when anything fails in a way that looks like setup (ffmpeg missing, no key, a module not found), run `doctor()`. It checks Python, ffmpeg, yt-dlp, Deno and the Gemini key, and makes a tiny test call to Gemini. Walk the user through each item under `todo`, one step at a time.

The Gemini key is free from Google AI Studio. Ask the user to paste it into the `.env` file themselves, never into the chat, so it stays out of chat logs. Without a key everything still runs in local-only mode.

## Limits worth knowing

- Gemini's free tier allows about 20 requests a day on the better models, and a single analysis uses 2 or 3. If it reports that every model is busy or out of quota, say so. The PC measurements are still valid, so offer what can be done without Gemini.
- Instagram sometimes needs browser cookies, and some TikToks are region-blocked. A `need_file` status covers this.
- Only analyze videos the user has a right to look at, and don't help re-upload other people's content.
