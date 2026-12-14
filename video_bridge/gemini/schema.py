"""JSON output schema."""

from enum import Enum

from pydantic import BaseModel, Field


class Confidence(str, Enum):
    high = "high"
    medium = "medium"
    low = "low"


class Kind(str, Enum):
    visual = "visual"
    motion = "motion"
    transition = "transition"
    vfx = "vfx"
    text = "text"
    audio = "audio"
    music = "music"
    speech = "speech"
    sync = "sync"


class Cue(BaseModel):
    t: float = Field(description="Start, in seconds from the start of this clip.")
    t_end: float = Field(description="End, in seconds from the start of this clip.")
    kind: Kind
    what: str = Field(description="What happens: on screen, or what is heard.")
    visual_link: str = Field(description="For a sound: the picture change it lines up with. Empty if none.")
    sound_link: str = Field(description="For a visual: the sound it lines up with. Empty if none.")
    too_fast: bool = Field(description="True if this moves too fast to judge at this frame rate.")
    confidence: Confidence
    evidence: str = Field(description="What you saw or heard that supports this.")


class Breakdown(BaseModel):
    summary: str = Field(description="Two or three sentences on the clip as a whole: style, pacing, mood.")
    cues: list[Cue]


class Window(BaseModel):
    window: int = Field(description="The window's number, as given in the prompt.")
    cues: list[Cue]


class Closeups(BaseModel):
    windows: list[Window]


class Answer(BaseModel):
    answer: str = Field(description="A direct answer to the question, about this window only.")
    cues: list[Cue]
