"""Shared defaults; explicit directories always take precedence."""

import os
from pathlib import Path


def default_state_dir() -> Path:
    if os.getenv("HANDOFF_STATE_DIR"):
        return Path(os.environ["HANDOFF_STATE_DIR"]).expanduser().resolve()
    shared = Path.home() / ".agents" / "relay-mcp" / "state"
    legacy = Path.home() / ".workbuddy" / "relay-mcp" / "sessions"
    # Do not silently abandon existing sessions on a source-only upgrade.
    if legacy.is_dir() and not shared.exists():
        return legacy.resolve()
    return shared.resolve()
