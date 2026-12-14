# Video Bridge

*Let Claude watch and hear any video.*

> Work in progress.

## Features

- Claude watches YouTube videos, Reels, TikToks and local files from a single link or path.
- Close to smooth vision: every frame of the moments that matter, and Claude can look closer at any moment, any time.
- Full audio: music, instruments, sound effects, ambience, speech and mood, described in detail.
- Timestamped speech transcript, made locally.
- Precise timing: beats, hits and loudness measured to the millisecond.
- Sound and picture lined up on one timestamped timeline.
- Each detail marked as seen and heard, measured, or both.
- Local-only mode for private videos: nothing leaves your computer, and no API key needed.

## Setup

1. Install Python 3.10+, [ffmpeg](https://ffmpeg.org/) (`winget install ffmpeg`) and yt-dlp.
2. `pip install -e .`
3. Copy `.env.example` to `.env` and paste your free Gemini key from Google AI Studio. Paste it into `.env` yourself, never into a chat.
4. Run `doctor()` to check everything works.

No key? Everything runs in local-only mode.

## Free-tier limits

Read from Google AI Studio on Dec 14, 2026. They change, so check yours under Usage in AI Studio.

| Model | Requests per minute | Tokens per minute | Requests per day |
| --- | --- | --- | --- |
| gemini-4-hydrogen | 5 | 250K | 20 |
| gemini-3.8-flash | 5 | 250K | 20 |
| gemini-3.5-flash-lite | 15 | 250K | 500 |

A 5-minute clip at 1 fps is about 32K tokens and takes about 45 s to upload and 26 s to answer. A 3-second close-up at 24 fps is about 5.5K tokens.

## Terms

- Gemini API terms require users to be 18 or older, and Google may use free-tier inputs to improve its products. Use public videos only.
- Downloading may go against YouTube's and Instagram's terms. This tool is for analyzing reference videos, and you are responsible for following each site's rules.

## License

MIT. See `LICENSE`.
