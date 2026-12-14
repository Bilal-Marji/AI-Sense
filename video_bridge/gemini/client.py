"""Upload, poll ACTIVE, model fallback, 429 wait."""

# Tried in order. Move to the next model on 429 RESOURCE_EXHAUSTED or 503 UNAVAILABLE.
MODELS = ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite"]

# Free-tier limits from AI Studio, read 2026-12-14. Google changes these; recheck there.
FREE_TIER_LIMITS = {
    "gemini-4-hydrogen": {"rpm": 5, "tpm": 250_000, "rpd": 20},
    "gemini-3.8-flash": {"rpm": 5, "tpm": 250_000, "rpd": 20},
    "gemini-3.5-flash-lite": {"rpm": 15, "tpm": 250_000, "rpd": 500},
}

# Measured on gemini-4-hydrogen (tests U1 and U3).
TOKENS_PER_SECOND = {1: 106, 24: 1850}

# A request has hung for about 14 minutes, so every call needs a timeout.
REQUEST_TIMEOUT_S = 180
RETRY_WAIT_S = 62
