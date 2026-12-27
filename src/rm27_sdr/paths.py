"""Cross-OS external asset path resolution driven by RM27_ASSETS_ROOT."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path

WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
ENV_KEY = "RM27_ASSETS_ROOT"


def repo_root() -> Path:
    """Return the root directory of the RM27-SDR repository."""
    return Path(__file__).resolve().parents[2]


def configs_dir() -> Path:
    """Return the configs directory inside the repository."""
    return repo_root() / "configs"


def load_dotenv_value(key: str, env_path: Path | None = None) -> str | None:
    """Read a single KEY=VALUE entry from a .env file without external deps."""
    path = Path(env_path) if env_path is not None else repo_root() / ".env"
    if not path.is_file():
        return None
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == key:
            val = v.strip().strip('"').strip("'")
            return val or None
    return None


def assets_root(
    cli_override: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    env_file: Path | None = None,
) -> Path:
    """Resolve RM27_ASSETS_ROOT via CLI override > env > .env file."""
    if cli_override is not None and str(cli_override).strip():
        return Path(cli_override).expanduser()

    source_env = env if env is not None else os.environ
    env_val = source_env.get(ENV_KEY)
    if env_val and env_val.strip():
        return Path(env_val.strip()).expanduser()

    dotenv_val = load_dotenv_value(ENV_KEY, env_path=env_file)
    if dotenv_val:
        return Path(dotenv_val).expanduser()

    raise RuntimeError(
        f"{ENV_KEY} is not set. Export {ENV_KEY}, add it to .env, "
        "or pass --assets-root explicitly."
    )


def _reject_absolute_or_drive_path(rel_path: str | Path) -> Path:
    text = str(rel_path)
    if WINDOWS_DRIVE_RE.match(text):
        raise ValueError(
            f"Asset relative path must not contain a Windows drive prefix: {text!r}"
        )
    p = Path(text)
    if p.is_absolute():
        raise ValueError(f"Asset relative path must be relative: {text!r}")
    return p


def resolve_asset(
    relative_path: str | Path,
    *,
    cli_override: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    env_file: Path | None = None,
) -> Path:
    """Resolve a relative path underneath RM27_ASSETS_ROOT."""
    rel = _reject_absolute_or_drive_path(relative_path)
    return assets_root(cli_override=cli_override, env=env, env_file=env_file) / rel


def datasets_dir(
    *,
    cli_override: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    env_file: Path | None = None,
) -> Path:
    return resolve_asset(
        "Datasets", cli_override=cli_override, env=env, env_file=env_file
    )


def docs_dir(
    *,
    cli_override: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    env_file: Path | None = None,
) -> Path:
    return resolve_asset(
        "Docs", cli_override=cli_override, env=env, env_file=env_file
    )


def hardware_dir(
    *,
    cli_override: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    env_file: Path | None = None,
) -> Path:
    return resolve_asset(
        "Hardware", cli_override=cli_override, env=env, env_file=env_file
    )
