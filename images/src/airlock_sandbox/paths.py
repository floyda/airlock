"""Where the image, the policies and the token live."""
import os
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
IMAGE = os.environ.get("AIRLOCK_IMAGE", "airlock-base:dev")
POLICIES = HERE / "policies"
TOKEN_FILE = Path.home() / ".config" / "airlock" / "claude-token"
TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
