"""Cue sheet + labels, snap times to onsets.

Every line gets one label:
  perceived            from Gemini only (what is seen and heard)
  measured             from the PC only (exact times, levels, motion)
  perceived + measured Gemini's description at the PC's time; both times are kept
"""

import json
from pathlib import Path

SNAP_S = 0.5
# Gemini watches at 1 to 2 fps, so its cut and motion times can be a second or more off
# (a test cut came back 1.4 s early). Those snap from further away.
PICTURE_SNAP_S = 1.5
# Onsets this strong or more count as hits worth listing on their own, at most this many a
# minute (in a pop song almost every kick passes 0.6; beats.json still has all of them).
BIG_ONSET = 0.6
BIG_ONSETS_PER_MINUTE = 6
# Cues longer than this are sections; only their start can match a cut or onset, not a motion spike.
POINT_CUE_S = 3.0
# The two cut detectors report the same cut a frame or two apart.
SAME_CUT_S = 0.15
AUDIO_KINDS = {"audio", "music", "speech"}
CUT_KINDS = {"transition"}
MOTION_KINDS = {"motion", "vfx", "visual", "text"}


def merge(out_dir: Path) -> dict:
    """Read whatever analysis files exist in out_dir and write cue_sheet.json."""
    out_dir = Path(out_dir)
    load = lambda name: _load(out_dir / name)  # noqa: E731
    pass1, audio, close = load("gemini_pass1.json"), load("gemini_audio.json"), load("gemini_closeup.json")
    beats, scenes, motion = load("beats.json"), load("scenes.json"), load("motion.json")

    onsets = (beats or {}).get("onsets", [])
    cuts = _dedupe([s["start"] for s in (scenes or [])[1:]] + list((motion or {}).get("cuts", [])))
    spikes = (motion or {}).get("spikes", [])

    lines, used = [], set()
    for source, data in (("gemini_pass1", pass1), ("gemini_audio", audio), ("gemini_closeup", close)):
        for cue in (data or {}).get("cues", []):
            lines.append(_perceived(cue, source, onsets, cuts, spikes, used))

    # What the PC measured that Gemini didn't mention.
    for t in cuts:
        if ("cut", t) not in used:
            lines.append(_measured(t, t, "transition", "Hard cut (scene change)", "scenes"))
    for s in spikes:
        if s.get("major") and ("spike", s["t"]) not in used:
            lines.append(_measured(s["start"], s["end"], "motion",
                                   f"Fast {s['kind']} motion, {s['vs_normal']:.0f}x the clip's usual level", "motion"))
    if onsets:
        minutes = max((onsets[-1]["t"] - onsets[0]["t"]) / 60, 1 / 6)
        big = [o for o in onsets if o["strength"] >= BIG_ONSET]
        big = sorted(big, key=lambda o: -o["strength"])[:max(1, round(minutes * BIG_ONSETS_PER_MINUTE))]
    else:
        big = []
    for o in sorted(big, key=lambda o: o["t"]):
        if ("onset", o["t"]) not in used:
            lines.append(_measured(o["t"], o["t"], "audio", f"Big hit (onset strength {o['strength']:.2f})", "beats"))

    lines.sort(key=lambda x: (x["t"], x["label"]))
    sheet = {
        "bpm": (beats or {}).get("bpm"),
        "alt_bpm": (beats or {}).get("alt_bpm"),
        "summary": {"video": (pass1 or {}).get("summary"), "audio": (audio or {}).get("summary")},
        "labels": {k: sum(1 for x in lines if x["label"] == k) for k in ("perceived", "measured", "perceived + measured")},
        "lines": lines,
    }
    (out_dir / "cue_sheet.json").write_text(json.dumps(sheet, indent=1, ensure_ascii=False), encoding="utf-8")
    return sheet


def _perceived(cue, source, onsets, cuts, spikes, used):
    kind = cue["kind"]
    line = {"t": cue["t"], "t_end": cue["t_end"], "label": "perceived", "kind": kind, "what": cue["what"],
            "sound": cue.get("sound_link") or "", "picture": cue.get("visual_link") or "",
            "confidence": cue["confidence"], "evidence": cue["evidence"], "too_fast": cue.get("too_fast", False),
            "source": source}
    # Close-ups are watched at 24 fps, so their picture times are already tight.
    picture_snap = SNAP_S if source == "gemini_closeup" else PICTURE_SNAP_S
    match = _snap(cue["t"], cue["t_end"] - cue["t"], kind, onsets, cuts, spikes, picture_snap)
    if match:
        what, t = match
        used.add((what, t))
        line.update(label="perceived + measured", t=t, t_gemini=cue["t"], snapped_to=what,
                    t_end=round(max(cue["t_end"] + (t - cue["t"]), t), 3))
    return line


def _snap(t, length, kind, onsets, cuts, spikes, picture_snap=PICTURE_SNAP_S):
    """The measured event this cue most likely is, within SNAP_S seconds."""
    if kind == "speech":
        return None  # Sung or spoken lines get their timing from the transcript, not from drum hits.
    if kind in CUT_KINDS:
        return _nearest("cut", t, cuts, picture_snap)
    if kind in MOTION_KINDS:
        spike = _nearest("spike", t, [s["t"] for s in spikes], picture_snap) if length <= POINT_CUE_S else None
        return spike or _nearest("cut", t, cuts, picture_snap)
    # Sounds and syncs: the strongest onset nearby, not just the closest, since onsets are dense.
    near = [o for o in onsets if abs(o["t"] - t) <= SNAP_S and o["strength"] >= 0.2]
    if near:
        return "onset", max(near, key=lambda o: o["strength"])["t"]
    return _nearest("cut", t, cuts) if kind == "sync" else None


def _nearest(what, t, times, within=SNAP_S):
    near = [x for x in times if abs(x - t) <= within]
    return (what, min(near, key=lambda x: abs(x - t))) if near else None


def _dedupe(times):
    out = []
    for t in sorted(times):
        if not out or t - out[-1] > SAME_CUT_S:
            out.append(t)
    return out


def _measured(t, t_end, kind, what, source):
    return {"t": t, "t_end": t_end, "label": "measured", "kind": kind, "what": what, "source": source}


def _load(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
