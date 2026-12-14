"""Full vs local-only."""

from video_bridge.gemini.client import api_key

FULL = "full"
LOCAL_ONLY = "local-only"

LOCAL_ONLY_NOTE = (
    "Local-only mode: nothing was uploaded. Timing, frames, motion and speech are measured, but there is no "
    "description of instruments, sound design or mood. Don't guess what the audio sounds like."
)


def choose(local: bool = False) -> tuple[str, str]:
    """(mode, reason). Local-only when asked for, or when there's no Gemini key."""
    if local:
        return LOCAL_ONLY, "asked for local-only"
    if not api_key():
        return LOCAL_ONLY, "no Gemini key in .env"
    return FULL, "Gemini key found"
