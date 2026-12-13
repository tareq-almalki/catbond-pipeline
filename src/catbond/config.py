"""Runtime configuration: project paths, the source fund, and settings read from the environment.

Secrets (``SEC_USER_AGENT``, ``DATABASE_URL``) are looked up in this order:

1. the process environment (GitHub Actions secrets, a shell ``export``);
2. a ``.env`` file at the repository root (gitignored);
3. on Windows only, the user's persistent environment (``HKCU\\Environment``), so a variable set with
   ``[Environment]::SetEnvironmentVariable(..., 'User')`` works without restarting the shell.

They are never written to a tracked file.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("CATBOND_DATA_DIR", ROOT / "data"))
CACHE_DIR = DATA_DIR / "cache"
REFERENCE_DIR = DATA_DIR / "reference"
COVERAGE_DIR = DATA_DIR / "coverage"
WAREHOUSE_PATH = DATA_DIR / "warehouse" / "catbond.duckdb"
OUTPUT_DIR = Path(os.environ.get("CATBOND_OUTPUT_DIR", ROOT / "output"))
MARKET_OUTPUT_DIR = OUTPUT_DIR / "market"

# Source fund: Stone Ridge Trust II -> Stone Ridge Reinsurance Risk Premium Interval Fund.
CIK = "1581005"
FUND_NAME = "Stone Ridge Reinsurance Risk Premium Interval Fund"


class ConfigError(RuntimeError):
    """A required setting is missing or malformed."""


def _read_dotenv(path: Path) -> dict[str, str]:
    """Parse a minimal ``KEY=value`` file. Blank lines and ``#`` comments are skipped."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _read_windows_user_env(name: str) -> str | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    return str(value) if value else None


def get_setting(name: str, default: str | None = None) -> str | None:
    """Return a setting from the environment, ``.env`` or the Windows user environment."""
    value = os.environ.get(name)
    if value:
        return value
    value = _read_dotenv(ROOT / ".env").get(name)
    if value:
        return value
    return _read_windows_user_env(name) or default


def sec_user_agent() -> str:
    """The User-Agent SEC requires on every EDGAR request: a name and a contact email.

    Raises ``ConfigError`` (fail fast) when it is missing or has no email address.
    """
    value = (get_setting("SEC_USER_AGENT") or "").strip()
    if not value:
        raise ConfigError(
            "SEC_USER_AGENT is not set. SEC requires a descriptive User-Agent with a contact email, "
            "e.g. 'Jane Doe jane@example.edu'. Set it in the environment or in .env (see .env.example)."
        )
    if "@" not in value:
        raise ConfigError("SEC_USER_AGENT must include a contact email address.")
    return value


def database_url() -> str | None:
    """Optional Postgres target for the cloud sync (Phase 6)."""
    return get_setting("DATABASE_URL")


# Market (all funds): the SEC quarterly N-PORT data set zips (kept forever; about 12 GB) and the market
# warehouse built from them. Both can live elsewhere, such as an external drive, by setting
# CATBOND_BULK_DIR / CATBOND_MARKET_DB (environment, .env or the Windows user environment).
BULK_DIR = Path(get_setting("CATBOND_BULK_DIR") or CACHE_DIR / "bulk")
MARKET_WAREHOUSE_PATH = Path(get_setting("CATBOND_MARKET_DB") or DATA_DIR / "warehouse" / "market.duckdb")
