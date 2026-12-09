"""Where the image, the policies, the provider profile and the token live."""
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
DEFAULT_IMAGE = "airlock-base:dev"
# An image name as `name:tag` or `name:tag@sha256:<digest>`: an optional registry host (with an optional port), then
# path parts of lower-case letters and digits joined by `.`, `_`, `__` or dashes, then a tag. Docker's own grammar,
# less the forms with no tag and the other digest kinds.
IMAGE_NAME = re.compile(
    r"(?:(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*(?::[0-9]+)?/)?"
    r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*(?:/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)*"
    r":[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}"
    r"(?:@sha256:[0-9a-f]{64})?")
_chosen: str | None = None   # the lane file's base_image, when the lane file last loaded names one
POLICIES = HERE / "policies"
TOKEN_FILE = Path.home() / ".config" / "airlock" / "claude-token"
TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
PROFILE = HERE / "providers" / "airlock-model.json"
PROVIDER = "airlock-model"
KEY_PROFILE = HERE / "providers" / "airlock-model-key.json"
KEY_PROVIDER = "airlock-model-key"
KEY_ENV = "ANTHROPIC_API_KEY"


def image_name_problem(name: str) -> str | None:
    """Why `name` is not an image name airlock takes, or None when it is one."""
    if len(name) > 255 or not IMAGE_NAME.fullmatch(name):
        return (f"{name!r} is not an image name: write name:tag or name:tag@sha256:<digest>, such as "
                "registry.example.com/owner/airlock-base:1")
    return None


def use_base(name: str | None) -> None:
    """Make `name` the base image every sandbox starts from, or with None go back to AIRLOCK_IMAGE or the default.
    The engine calls it each time it loads a lane file, with that file's base_image."""
    global _chosen
    if name is not None and (why := image_name_problem(name)):
        raise ValueError(why)
    _chosen = name


def base() -> str:
    """The base image's name: the lane file's base_image, else AIRLOCK_IMAGE, else airlock-base:dev. Asked at each
    use, never kept, so that every sandbox start, image check and layer build goes by the same configured name."""
    return _chosen or os.environ.get("AIRLOCK_IMAGE") or DEFAULT_IMAGE


# kind of credential -> (provider name, profile file, environment variable the provider fills)
CREDENTIALS = {
    "subscription": (PROVIDER, PROFILE, TOKEN_ENV),
    "api_key": (KEY_PROVIDER, KEY_PROFILE, KEY_ENV),
}
