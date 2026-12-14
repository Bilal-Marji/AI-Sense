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


TIMES_FILE = ("Give every time in seconds on the video file's own timeline, counted from 0:00 of the file, as a number "
              "(84.2, not 1:24.2). Leave visual_link or sound_link empty when there is no link.")


def closeups(windows: list[tuple[float, float]]) -> str:
    listed = "\n".join(f"Window {i}: {a:.2f} s to {b:.2f} s" for i, (a, b) in enumerate(windows, start=1))
    return (f"{CLOSEUP}\n\nThere are {len(windows)} windows, one video part each, in this order:\n{listed}\n"
            "Answer for every window separately and only about what happens inside it.")


def question(q: str, start: float, end: float) -> str:
    return (f"Watch and listen to this part of the video ({start:.2f} s to {end:.2f} s) and answer only about what "
            f"happens inside it.\n\nQuestion: {q}\n\nList the moments that back up your answer as cues.")


def build(prompt: str, times: str = TIMES) -> str:
    return f"{prompt}\n\n{EVIDENCE}\n{times}"
