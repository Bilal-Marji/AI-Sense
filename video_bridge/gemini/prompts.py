"""Pass-1, audio-only, close-up prompts."""

EVIDENCE = "For each item, give a confidence (high, medium, low) and say what you saw or heard that supports it."

TIMES = ("Give every time in seconds from the start of this clip, as a number (84.2, not 1:24.2). "
         "Leave visual_link or sound_link empty when there is no link.")

TIMES_FULL_VIDEO = ("Give every time in seconds on the full video's own timeline, counted from 0:00 of the whole "
                    "video, as a number (84.2, not 1:24.2). Leave visual_link or sound_link empty when there is no link.")

PASS1 = (
    "You are a technical director breaking down a reference video so another AI can rebuild its techniques. "
    "For every moment that matters, give the timestamp and describe: what is on screen, the motion and its easing "
    "(ease-in, overshoot, bounce, motion blur), VFX and transitions, the music and sound at that moment, and how "
    "sound and picture are synced. Flag the moments that move too fast to judge at this frame rate."
)

AUDIO = (
    "Describe this audio in as much detail as you can hear. List every layer (instruments, synths, percussion, SFX, "
    "foley, risers, impacts, drops) with when it enters and leaves, playing technique, and what each section does "
    "for mood and tension. Include faint and background layers."
)

CLOSEUP = (
    "Describe exactly what happens in this window frame by frame: what moves, how far, the easing, and which sound "
    "each visual change lines up with."
)


def build(prompt: str, times: str = TIMES) -> str:
    return f"{prompt}\n\n{EVIDENCE}\n{times}"
