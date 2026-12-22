"""
Configuration management for SwingAutomate.
Loads settings from environment variables and provides validated defaults.
"""

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Optional


def _load_env_file(filepath: Path) -> None:
    """Minimal .env file loader to avoid strict dependency order."""
    if not filepath.exists():
        return
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'\"")
                if k not in os.environ:
                    os.environ[k] = v
    except Exception:
        pass


# Automatically load .env if present
_env_path = Path(__file__).resolve().parent.parent.parent / ".env"
_load_env_file(_env_path)


@dataclass(frozen=True)
class AppConfig:
    """Master application configuration."""

    environment: str = os.getenv("ENVIRONMENT", "development")
    log_level: str = os.getenv("LOG_LEVEL", "INFO")
    timezone: str = os.getenv("TIMEZONE", "Asia/Kolkata")

    # Chartink Credentials
    chartink_xsrf_token: str = os.getenv("CHARTINK_XSRF_TOKEN", "")
    chartink_ci_session: str = os.getenv("CHARTINK_CI_SESSION", "")

    # Kite Connect Official / Session Credentials
    kite_api_key: str = os.getenv("KITE_API_KEY", "")
    kite_api_secret: str = os.getenv("KITE_API_SECRET", "")
    kite_access_token: str = os.getenv("KITE_ACCESS_TOKEN", "")
    kite_user_id: str = os.getenv("KITE_USER_ID", "")
    kite_enctoken: str = os.getenv("KITE_ENCTOKEN", "")

    # Telegram Configuration
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    telegram_enabled: bool = os.getenv("TELEGRAM_ENABLED", "false").lower() == "true"

    # Risk & Capital Configuration
    total_capital: float = float(os.getenv("TOTAL_CAPITAL", "600000.0"))
    max_positions: int = int(os.getenv("MAX_POSITIONS", "10"))
    max_portfolio_risk_pct: float = float(os.getenv("MAX_PORTFOLIO_RISK_PCT", "2.5"))
    max_allocation_per_stock_pct: float = float(os.getenv("MAX_ALLOCATION_PER_STOCK_PCT", "20.0"))

    # Execution Safeguards
    dry_run: bool = os.getenv("DRY_RUN", "true").lower() == "true"
    max_alerts_per_day: int = int(os.getenv("MAX_ALERTS_PER_DAY", "10"))

    # Corporate Actions & Historical Data Policy
    # "auto_adjust" applies Yahoo Finance total-return (splits + cash dividends) adjustment.
    # Future integration with Kite Historical API will support "splits_only" or "raw".
    corporate_actions_mode: str = os.getenv("CORPORATE_ACTIONS_MODE", "auto_adjust")

    # Database & Cache paths
    base_dir: Path = field(default_factory=lambda: Path(__file__).resolve().parent.parent.parent)
    cache_db_path: Path = field(
        default_factory=lambda: Path(__file__).resolve().parent.parent.parent / "data_cache.db"
    )
    results_dir: Path = field(
        default_factory=lambda: Path(__file__).resolve().parent.parent.parent / "evaluations"
    )


# Singleton instance
config = AppConfig()

