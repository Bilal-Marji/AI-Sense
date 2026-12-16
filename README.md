# Video Bridge

*Let Claude watch and hear any video.*

Send Claude a YouTube link, a Reel, a TikTok or a video file, and it watches and listens to it: what's on screen, how it moves, every sound and when it lands, down to the frame.

## Features

- Claude watches YouTube videos, Reels, TikToks and local files from a single link or path.
- Close to smooth vision: every frame of the moments that matter, and Claude can look closer at any moment, any time.
- Full audio: music, instruments, sound effects, ambience, speech and mood, described in detail.
- Timestamped speech transcript, made locally.
- Precise timing: beats, hits and loudness measured to the millisecond.
- Sound and picture lined up on one timestamped timeline.
- Each detail marked as seen and heard, measured, or both.
- Local-only mode for private videos: nothing leaves your computer, and no API key needed.

## How it works

Two sides run at the same time:

- **Gemini watches and listens.** It describes what's on screen, the motion, transitions and effects, and every layer of sound. Video goes to Gemini through your own free API key.
- **Your PC measures.** It finds beats, hits, loudness, scene cuts and motion, makes a speech transcript, and saves every frame of the fast moments as numbered, timestamped contact sheets.

The two are merged into one timeline. Each line is marked *perceived* (Gemini), *measured* (your PC) or *perceived + measured*, so Claude knows which details are descriptions and which times are exact. Claude can then ask for any frame range or ask Gemini a follow-up question about a few seconds of the video.

## Setup

You need Windows, macOS or Linux, Python 3.10 or newer, and [Claude Code](https://claude.com/claude-code).

1. **Install ffmpeg** and, for YouTube, **Deno**:
   ```
   winget install ffmpeg
   winget install DenoLand.Deno
   ```
   On macOS: `brew install ffmpeg deno`.

2. **Install Video Bridge** in a virtual environment:
   ```
   git clone https://github.com/Bilal-Marji/AI-Sense.git
   cd AI-Sense
   python -m venv .venv
   .venv\Scripts\pip install -e .        # macOS/Linux: .venv/bin/pip install -e .
   ```

3. **Check the setup:**
   ```
   .venv\Scripts\video-bridge-doctor
   ```
   It lists anything missing and creates a `.env` file for your key.

4. **Add your Gemini key.** Get a free key at [Google AI Studio](https://aistudio.google.com/apikey) and paste it into `.env` after `GEMINI_API_KEY=`. Paste it into the file yourself, never into a chat. Run the doctor again: it makes a tiny test call. No key? Everything still works in local-only mode.

5. **Connect it to Claude Code** (use the full path to your folder):
   ```
   claude mcp add --scope user video-bridge -- C:\path\to\AI-Sense\.venv\Scripts\video-bridge-mcp.exe
   ```
   Then copy the skill so Claude knows when and how to use it:
   ```
   mkdir %USERPROFILE%\.claude\skills\video-bridge
   copy .claude\skills\video-bridge\SKILL.md %USERPROFILE%\.claude\skills\video-bridge\
   ```
   On macOS/Linux: `mkdir -p ~/.claude/skills/video-bridge && cp .claude/skills/video-bridge/SKILL.md ~/.claude/skills/video-bridge/`.

Start a new Claude Code session and send a link.

## Using it

Paste a link or a file path and ask your question, in any words:

- "how did they sync the transitions to the beat here? https://www.instagram.com/reel/..."
- "at 23:38, the next 5 minutes, make that for me"
- "what's the sound on the hit at 0:41?"
- "this is private, don't upload it: C:\Videos\draft.mp4"

Claude analyzes the video on its own, looks closer where it needs to, and asks for your music and footage when you want something recreated, so the timing is built on your track.

Instagram sometimes needs you to be logged in to it in Firefox (or set `VIDEO_BRIDGE_COOKIES` in `.env` to a cookies.txt file). Some TikToks are blocked in some regions. When a download fails, Claude asks for the file instead.

### Tools Claude gets

| Tool | What it does |
| --- | --- |
| `analyze` | Runs the full analysis of a link or file, or a window of it |
| `frames` | Every frame (or a set rate) of any window, as contact sheets |
| `ask_gemini` | A follow-up question to Gemini about a few seconds of the video |
| `measure_track` | BPM, beats, hits and loudness of your own music |
| `queue_status` | What's waiting in the queue and what finished |
| `read_result` | Claude chat only: a file from the analysis, since chat can't open files on the PC |
| `doctor` | Setup checks and a test call |

## Local-only mode

For private videos, or with no Gemini key. Nothing is uploaded. Claude still gets the transcript, beats, hits, loudness, cuts, motion and every frame, but no description of the music or sound design, and it says so instead of guessing. Say the video is private, or ask Claude not to upload it.

## Claude chat on your phone

The regular Claude chat (claude.ai and the Claude app) can use Video Bridge too, as a custom connector. The work still runs on your PC, so the PC has to be on. A free Tailscale Funnel gives the PC a fixed https address without opening a port on your router, and a passphrase only you know keeps everyone else out.

1. **Passphrase.** In `.env`, set `VIDEO_BRIDGE_PASSPHRASE` to something long (at least 12 characters; a few random words works). You'll type it once when connecting Claude. Five wrong tries lock the login for 15 minutes.
2. **Tunnel.** Install [Tailscale](https://tailscale.com/download), sign in, then run:
   ```
   tailscale funnel --bg 8765
   ```
   The first time, it gives you a link to turn on Funnel for your account. It prints the address, like `https://your-pc.your-tailnet.ts.net`. Put that in `.env` as `VIDEO_BRIDGE_PUBLIC_URL`.
3. **Authenticator code.** Run this yourself in a terminal (not through Claude), and scan the QR code it shows with an authenticator app (Google Authenticator, Microsoft Authenticator, 2FAS, Aegis):
   ```
   .venv\Scripts\video-bridge-remote setup-2fa
   ```
   It saves the secret in `.env` and checks one code from the app. Logging in then needs the passphrase and the app's 6-digit code.
4. **Server.** Start it from the repo folder (and leave it running):
   ```
   .venv\Scripts\video-bridge-remote
   ```
5. **Connect Claude.** New logins are closed unless you open them on the PC. Open them for 15 minutes:
   ```
   .venv\Scripts\video-bridge-remote open-login
   ```
   Then in claude.ai, Settings > Connectors > Add custom connector, with the URL `https://your-pc.your-tailnet.ts.net/mcp`. A Video Bridge page opens and asks for the passphrase and the code. After one successful login, new logins close again. The connector then works in every chat, on every device.
6. **Skill.** Upload `dist/video-bridge-chat-skill.zip` in claude.ai under Settings > Capabilities > Skills. Build it with:
   ```
   powershell Compress-Archive -Path chat-skill\video-bridge -DestinationPath dist\video-bridge-chat-skill.zip -Force
   ```

In chat, results come back inside the replies (the cue sheet and contact sheets first; `read_result` for the transcript, beats and the rest), and `measure_track` takes a link to the song. The connector only accepts web links, and only reads Video Bridge's own analysis folders. Tool calls are answered only from Anthropic's published addresses (claude.ai's servers make them, not your phone); the login page stays reachable from any browser, but only while you've opened logins. Anyone who has your passphrase and your authenticator could make your PC download videos and spend your Gemini quota, so keep both private. Clients and tokens (hashed) are kept in `~/.video-bridge/remote_auth.json`; delete it to log every device out. If you ever need to log in again (a new device's claude.ai session, or after 90 days unused), run `open-login` first.

### Optional: run it only while the Claude app is open

`tools/tailscale-watcher` is a small Windows program (written in Rust, about 0.1 MB of RAM) that keeps Tailscale and the server off until you open the Claude desktop app:

- **Claude opens:** it starts the Tailscale service, closes Tailscale's tray app, and starts the server with no window. The server's output goes to `server.log` beside the watcher (the run before it in `server.log.1`).
- **Claude closes:** a couple of seconds later it stops the server, then Tailscale. If the watcher itself is closed, the server stops with it.
- **The server crashes while Claude is open:** it's started again after a minute.

The catch: the phone connector then only works while the Claude app is open on your PC, and closing the app stops any analysis that is still running. Logins are kept in `~/.video-bridge/remote_auth.json`, so a short stop doesn't log claude.ai out. claude.ai renews its access about once an hour, though, and if the server was off when that was due, it may not renew by itself; if the connector fails after the PC's Claude app was closed for a while, run `open-login` and reconnect it under Settings > Connectors.

1. **Build it.** Install Rust from [rustup.rs](https://rustup.rs), then:
   ```
   cd tools\tailscale-watcher
   cargo build --release
   ```
   That makes `target\release\tailscale-watcher.exe`. Copy it somewhere it can stay (a running exe can't be rebuilt in place), for example `%USERPROFILE%\Tools\tailscale-watcher\`.
2. **Let it start and stop Tailscale.** A normal account can't start or stop services, so give yours that right for the Tailscale service only. In a normal terminal, run `whoami /user` and copy your SID (the `S-1-5-21-...` part). Then in a terminal opened with **Run as administrator**:
   ```
   tailscale set --unattended
   sc.exe config Tailscale start= demand
   $sid = "S-1-5-21-..."   # yours, from whoami /user
   $sd = (sc.exe sdshow Tailscale | Where-Object { $_ }) -join ''
   $ace = "(A;;LCRPWPRC;;;$sid)"
   $new = if ($sd -match 'S:') { $sd -replace 'S:', "${ace}S:" } else { $sd + $ace }
   sc.exe sdset Tailscale $new
   ```
   `--unattended` keeps Tailscale connected without its tray app, `start= demand` stops Windows from starting it at boot, and the last lines allow your account to query, start and stop that one service. If Tailscale's installer put a `Tailscale` shortcut in the all-users Startup folder (`shell:common startup`), delete it so the tray app doesn't open at logon. Your Funnel setting is kept across stops and starts.
3. **Start it at logon.** Put a shortcut to the exe in your Startup folder (Win+R, `shell:startup`). Add the repo's location to the shortcut's target:
   ```
   "%USERPROFILE%\Tools\tailscale-watcher\tailscale-watcher.exe" --repo "C:\path\to\AI-Sense"
   ```
   Without `--repo` it uses `VIDEO_BRIDGE_REPO`, or the first folder above the exe that has `.venv`, so the copy in `target\release` finds the repo by itself. With no repo found it only starts and stops Tailscale.
4. **Try it** with any other program in Claude's place: `tailscale-watcher.exe --watch notepad.exe`. Opening Notepad should start the server (check `server.log`, and that no window appears); closing it should stop the server and Tailscale.

To undo it: delete the shortcut, run `sc.exe config Tailscale start= auto` as administrator, and start the server yourself again as in step 4 above.

## When your PC is off

The tools run on your PC, so Claude on your PC can't watch anything while it's off. From your phone you can use a **Claude Code cloud session** on this repository instead (claude.ai/code, or the Claude app):

- The repo includes `.mcp.json` and the skill, so the session picks up the tools by itself. The first call takes a minute or two while it installs its packages.
- In the cloud environment's settings, add `GEMINI_API_KEY` as an environment variable and allow network access to Google's API and the video sites.
- Sites often block downloads from cloud servers. YouTube still gets Gemini's full description, because Gemini reads the link itself, but without the measured timing, frames and transcript. Reels and TikToks may not work there. For the full analysis, ask again from your PC.

If the PC is on but the server isn't running, Claude Code saves the request to `~/.video-bridge/video-bridge-queue.jsonl`. The queue is worked through in the background the next time Claude Code starts, and asking about the same link again returns the finished analysis at once. To work through it as soon as you log in, add a shortcut to `.venv\Scripts\video-bridge-queue.exe` in your Startup folder (Win+R, `shell:startup`).

## Free-tier limits

Read from Google AI Studio on Dec 14, 2026. They change, so check yours under Usage in AI Studio.

| Model | Requests per minute | Tokens per minute | Requests per day |
| --- | --- | --- | --- |
| gemini-4-hydrogen | 5 | 250K | 20 |
| gemini-3.8-flash | 5 | 250K | 20 |
| gemini-3.5-flash-lite | 15 | 250K | 500 |

One analysis uses 3 or 4 requests. Requests are spaced under each model's per-minute limit. When a model is busy or its daily quota is used up, the next one takes over.

A 5-minute clip at 1 fps is about 32K tokens and takes about 45 s to upload and 26 s to answer. A 3-second close-up at 24 fps is about 5.5K tokens.

## Privacy

- Your Gemini key stays in `.env`, which is never committed.
- In full mode, video and audio go to Google's Gemini API. In local-only mode nothing leaves your computer.
- Analysis folders are temporary: the video and frames are deleted after an hour without use (`VIDEO_BRIDGE_KEEP_MEDIA_MIN`), and the rest after two days.

## Terms

- Gemini API terms require users to be 18 or older, and Google may use free-tier inputs to improve its products. Use public videos only.
- Downloading may go against YouTube's and Instagram's terms. This tool is for analyzing reference videos, and you are responsible for following each site's rules.

## Development

```
.venv\Scripts\pip install -e .[dev]
.venv\Scripts\python -m pytest              # offline tests
set VB_LIVE=1 && .venv\Scripts\python -m pytest   # also the live tests (network and Gemini quota)
cd tools\tailscale-watcher && cargo clippy --release   # the optional watcher
```

## License

MIT. See `LICENSE`. Third-party licenses are listed in `THIRD_PARTY_LICENSES.md`.
