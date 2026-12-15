---
name: video-bridge
description: Watch and listen to videos through the Video Bridge connector on the user's PC. Use this whenever a message contains a video link (YouTube, youtu.be, Instagram Reel, TikTok, Shorts), even if the user never says "analyze" or "watch", and even when the question sounds like it could be answered from the title. Covers questions like "how did they do this transition", "what song/sound is this", "make this in Blender/Resolve/After Effects", "time my edit to this", "what happens at 1:12", and timing a build to a song. You CAN watch videos with this connector, so never tell the user you can't, and never answer about a video from its title, caption or memory alone.
---

# Video Bridge (Claude chat)

The Video Bridge connector runs on the user's PC. Gemini watches and listens and writes down what it perceives. The PC measures exact timing: beats, hits, cuts, motion and every frame. Use both: Gemini tells you **what** happens, and the PC tells you **when**, to the frame.

Tools: `analyze`, `read_result`, `frames`, `ask_gemini`, `measure_track`, `doctor`. You can't open files on the PC: everything comes back in the tool replies.

## When a video shows up

Call `analyze` straight away, before you answer anything about the video. Don't ask permission and don't ask how to download it. The user sent the link so that you'd look at it.

- `source`: the link, exactly as given. Only web links work here. If the user mentions a file on their PC, ask them to post it somewhere (or use Claude Code on the PC).
- `request`: what the user wants, in their words. It steers what Gemini looks for.
- `start` / `end`: if the user names a part ("at 23:38, the next 5 minutes", "the drop around 1:10"), pass that window as `start="23:38", end="28:38"`. Leave them out for the whole video. Only the part they care about is faster and uses less of their free Gemini quota.
- `moments`: exact times the user points at ("the transition at 0:14"). Each one gets a frame-by-frame close-up.
- `local=true`: when the user says the video is private or must not be uploaded. Nothing goes to Gemini then; see local-only mode below.

It takes about a minute, longer for long windows. Tell the user you're watching it, then wait.

### What analyze can return

- `"status": "ok"`: the reply holds a summary, `cue_sheet.json` and the overview contact sheets. Read them (next section).
- `"status": "running"`: still working. Call `analyze` again with exactly the same arguments to keep waiting; nothing is redone. Repeat until it returns something else.
- `"status": "choose_window"`: the video is long and no time was given. It returns the chapters, and `read_result("transcript.json")` has everything said, with times. Find the part the request is about and call again with `start`/`end` (a few minutes at most). If it's unclear which part they mean, show the likely options and ask.
- `"partial": "gemini_only"`: the site blocked the download, so only Gemini's half came back. No measured times, frames, transcript or close-ups, and Gemini's times can be a second or more off. Say so. `ask_gemini` still works; `frames` doesn't.
- `"no_sound": true`: the downloaded copy has no audio (Instagram often does this). Cuts and motion are measured, but there are no beats, transcript or sound descriptions. Say so, don't time anything to the music, and offer `measure_track` on the song's link if the question is about the audio.
- `"status": "need_file"`: the site blocked the download. Ask for another link to the same video (a YouTube or TikTok copy often works).
- `warnings`: pass on anything that matters, such as a Gemini pass that failed.
- `next_step`: what to do before anything else. It appears when the request asks you to make something.

## Reading the results

1. `cue_sheet.json` (in the analyze reply): the merged timeline and the main thing to read. Each line has a time, a `kind` and a `label`:
   - `perceived`: Gemini saw or heard it; the time is approximate.
   - `measured`: the PC measured it (a cut, a motion spike, a strong hit). Exact time, no description.
   - `perceived + measured`: Gemini's description snapped to a measured time. The most trustworthy lines.
   - `bpm` and `summary` (Gemini's description of the picture and the sound) sit at the top.
2. The overview contact sheets (in the analyze reply): numbered, timestamped thumbnails. Look at them when the question is visual.
3. Detail files, only when needed, with `read_result(file)`: `transcript.json` (what is said, with word times; in tutorials its `steps` are the spoken instructions), `beats.json` (every beat and hit, with strength), `motion.json` (camera and object motion, cuts), `scenes.json`, `loudness.json`, `closeups.json` and `gemini_closeup.json`. `read_result()` with no file lists them. Long files come in pages: pass the `offset` the reply gives.

All times are seconds in the **original** video, even when only a window was analyzed. Quote them as m:ss.

## Who to believe

- **What is seen or heard** (instruments, sound design, effects, what changes in a transition, mood): believe Gemini.
- **When it happens** (the exact frame of a cut, beat times, BPM, speed of motion): believe the PC's measurements.
- When they disagree, say so, and check with `frames` before picking one.

## When unsure, look closer

Don't guess about a video you can inspect.

- `frames(start, end)` shows every frame of a short window; `fps` lowers the rate for longer spans. Use it to see how a transition, whip pan or text animation is built, frame by frame.
- `ask_gemini(start, end, question)` asks Gemini about one short window at 24 fps ("what sound is on the hit at 0:41?", "is that a zoom or a cut?"). Keep windows to a few seconds, and ask one focused question rather than many: each call uses free daily quota.
- Both use the last analyzed video unless you pass `folder`.

## Making something from it

When the user wants to recreate the video (a Blender or Resolve script, After Effects steps, an edit plan):

- **Ask first, build second.** Unless they've already said, ask which music and which footage or images to use before you write any script. Make it your first reply after reading the results: a short summary of what that part of the video does, then the question. Placeholders for their photo, logo or footage are building without asking. If `analyze` returned a `next_step`, follow it. If they say there's no music, build on the video's own timing and say so.
- `measure_track(link)` measures their song from a link (YouTube, SoundCloud and similar): BPM, every beat time, the big hits and loudness. Time the build to **their** track, matching the structure of the analyzed video (cut on the same kinds of hits, the same number of beats per shot).
- Point out what came from measurements and what from Gemini, so the user knows which parts are exact.

## Local-only mode

When `mode` is `local-only` (the user asked for it, or no Gemini key is set up), you have timing, beats, cuts, motion, frames and the transcript, but no description of the sound. Say plainly that you can't describe the music, instruments or sound design, and don't fill the gap from the title or your own knowledge. Visual questions can still be answered from the frames.

When the user calls a video private, personal or confidential, or says not to upload it, use `local=true` without being asked.

## If the connector can't be reached

If the tools are missing or a call fails because the server can't be reached, the PC is probably off, asleep or offline.

1. Say so plainly: "I can't reach Video Bridge on your PC right now, so I haven't watched this."
2. Ask the user to send the link again once the PC is on.
3. Don't describe the video, and don't answer from its title, caption or what you might know about it. Saying you watched something you didn't is the one thing that must never happen.

If anything fails in a way that looks like setup (ffmpeg missing, no key), run `doctor()` and tell the user what it says needs fixing on the PC.

## Limits worth knowing

- Gemini's free tier allows about 20 requests a day on the better models, and one analysis uses 2 or 3. If every model is busy or out of quota, say so; the PC measurements are still valid.
- Instagram sometimes needs browser cookies on the PC, and some TikToks are region-blocked (`need_file`).
- Only analyze videos the user has a right to look at, and don't help re-upload other people's content.
