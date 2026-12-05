"""Where the image, the policies, the provider profile and the token live."""
import os
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
IMAGE = os.environ.get("AIRLOCK_IMAGE", "airlock-base:dev")
POLICIES = HERE / "policies"
TOKEN_FILE = Path.home() / ".config" / "airlock" / "claude-token"
TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
PROFILE = HERE / "providers" / "airlock-model.json"
PROVIDER = "airlock-model"
KEY_PROFILE = HERE / "providers" / "airlock-model-key.json"
KEY_PROVIDER = "airlock-model-key"
KEY_ENV = "ANTHROPIC_API_KEY"
# kind of credential -> (provider name, profile file, environment variable the provider fills)
CREDENTIALS = {
    "subscription": (PROVIDER, PROFILE, TOKEN_ENV),
    "api_key": (KEY_PROVIDER, KEY_PROFILE, KEY_ENV),
}
