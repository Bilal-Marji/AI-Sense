"""Write THIRD_PARTY_LICENSES.md from the packages installed in the current environment.

Run it from a clean virtual environment with only this project installed:
    python -m venv lic && lic/Scripts/pip install . pip-licenses && lic/Scripts/python scripts/third_party_licenses.py
"""

import json
import re
import subprocess
import sys
from pathlib import Path

SKIP = ["pip-licenses", "prettytable", "wcwidth", "video-bridge"]
FLAG = ("GPL", "UNKNOWN")
NAMES = re.compile(r"MIT|BSD|Apache|GPL|MPL|Mozilla|ISC|PSF|Python Software|Unlicense|Zlib|LLVM|UNKNOWN")

NOTES = """## Notes

- **soxr** (LGPL-2.1): used by librosa for resampling. It's installed from PyPI as a separate library and not
  bundled or modified here, so it can be swapped for another build, as LGPL requires.
- **scipy** (BSD-3-Clause): its Windows wheels include the GCC runtime, which is GPL with the GCC Runtime Library
  Exception; that exception allows this use.
- **MPL-2.0** packages: file-level copyleft that applies only to changes to those files. None are modified.

## Not installed through pip

| Tool | License | How it's used |
| --- | --- | --- |
| ffmpeg | LGPL/GPL, depending on the build | Not bundled. Users install it themselves (`winget install ffmpeg`). |
| Deno | MIT | Optional, installed by the user; yt-dlp uses it for YouTube. |
| Whisper model weights (faster-whisper "small", converted by Systran) | MIT | Downloaded from Hugging Face on first use. |
| demucs (optional `stems` extra) | MIT | Not installed by default. |
| cobalt | AGPL-3.0 | Only called over HTTP when the user runs their own instance and sets `COBALT_URL`. No code is copied. |

The Gemini API is a Google service with its own terms (see the README).
"""


def _licenses(source):
    out = subprocess.run([sys.executable, "-m", "piplicenses", "--format=json", "--with-urls", f"--from={source}",
                          "--ignore-packages", *SKIP], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def main():
    classifiers = {p["Name"]: p["License"] for p in _licenses("classifier")}
    rows = []
    for p in sorted(_licenses("mixed"), key=lambda p: p["Name"].lower()):
        if not NAMES.search(p["License"][:50]):
            p["License"] = classifiers.get(p["Name"], p["License"])
        # Some packages put the whole license text in the field; keep only the license names.
        parts = (x.strip() for x in re.split(r"[;\n]", p["License"]))
        lic = "; ".join(dict.fromkeys(x for x in parts if len(x) < 80 and NAMES.search(x))) or "see URL"
        url = p["URL"] if p["URL"] != "UNKNOWN" else ""
        rows.append(f"| {p['Name']} | {p['Version']} | {lic} | {url} |")
    flagged = [r for r in rows if any(f in r.split("|")[3].upper() for f in FLAG)]
    text = ("# Third-party licenses\n\nPython packages Video Bridge installs, made with pip-licenses from a clean "
            "environment. Run `scripts/third_party_licenses.py` again whenever a dependency changes.\n\n"
            "| Package | Version | License | URL |\n| --- | --- | --- | --- |\n" + "\n".join(rows) + "\n\n" + NOTES)
    Path("THIRD_PARTY_LICENSES.md").write_text(text, encoding="utf-8")
    print(f"{len(rows)} packages; flagged: {[r.split('|')[1].strip() for r in flagged]}")


if __name__ == "__main__":
    main()
