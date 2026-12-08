"""Configuration loading for profile, asset classes, tax limits, and env settings."""

from __future__ import annotations

import io
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


@dataclass
class Settings:
    root: Path
    data_dir: Path
    reports_dir: Path
    inbox_dir: Path
    llm_backend: str
    cheap_model: str
    strong_model: str
    llm_max_calls_per_run: int
    llm_share_dollars: bool
    research_max_tickers: int
    weekly_report_weekday: int
    daily_digest_enabled: bool
    gemini_api_key: str
    sec_user_agent: str
    ntfy_url: str
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    smtp_to: str
    imap_host: str
    imap_port: int
    imap_scan_broker_emails: bool
    plaid_client_id: str
    plaid_secret: str
    plaid_env: str
    profile: dict[str, Any] = field(default_factory=dict)
    using_example_profile: bool = False
    asset_classes: dict[str, Any] = field(default_factory=dict)
    tax_limits: dict[str, Any] = field(default_factory=dict)


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Expected mapping in {path}")
    return data


def load_settings(root: Path | None = None) -> Settings:
    base = root or project_root()
    env_bundle = os.environ.get("INVEST_AGENT_ENV", "").strip()
    if env_bundle:
        load_dotenv(stream=io.StringIO(env_bundle), override=False)
    env_path = base / ".env"
    if env_path.exists():
        load_dotenv(env_path, override=False)

    profile_env = os.environ.get("INVEST_AGENT_PROFILE", "").strip()
    profile_path = Path(profile_env) if profile_env else (base / "config" / "profile.yaml")
    example_profile_path = base / "config" / "profile.example.yaml"
    using_example = False
    if profile_path.exists():
        profile = _load_yaml(profile_path)
        using_example = profile_path.resolve() == example_profile_path.resolve()
    elif example_profile_path.exists():
        profile = _load_yaml(example_profile_path)
        using_example = True
    else:
        profile = {}
        using_example = True

    asset_classes_path = base / "config" / "asset_classes.yaml"
    asset_classes = _load_yaml(asset_classes_path) if asset_classes_path.exists() else {}

    tax_limits_path = base / "config" / "tax_limits.yaml"
    tax_limits = _load_yaml(tax_limits_path) if tax_limits_path.exists() else {}

    default_inbox = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Downloads"
    inbox_env = os.environ.get("INBOX_DIR", "").strip()
    inbox_dir = Path(inbox_env) if inbox_env else default_inbox

    smtp_host = os.environ.get("SMTP_HOST", "").strip()
    imap_host = os.environ.get("IMAP_HOST", "").strip()
    if not imap_host and smtp_host.lower() == "smtp.gmail.com":
        imap_host = "imap.gmail.com"

    return Settings(
        root=base,
        data_dir=base / "data",
        reports_dir=base / "reports",
        inbox_dir=inbox_dir,
        llm_backend=os.environ.get("LLM_BACKEND", "agy_cli").strip().lower(),
        cheap_model=os.environ.get("CHEAP_MODEL", "gemini-4-neon-medium").strip(),
        strong_model=os.environ.get("STRONG_MODEL", "gemini-4-neon-high").strip(),
        llm_max_calls_per_run=int(os.environ.get("LLM_MAX_CALLS_PER_RUN", "6")),
        llm_share_dollars=os.environ.get("LLM_SHARE_DOLLARS", "false").strip().lower() in {"1", "true", "yes"},
        research_max_tickers=int(os.environ.get("RESEARCH_MAX_TICKERS", "3")),
        weekly_report_weekday=int(os.environ.get("WEEKLY_REPORT_WEEKDAY", "6") or "6"),
        daily_digest_enabled=os.environ.get("DAILY_DIGEST_ENABLED", "true").strip().lower() in {"1", "true", "yes"},
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        sec_user_agent=os.environ.get("SEC_USER_AGENT", "InvestAgent personal@example.com").strip(),
        ntfy_url=os.environ.get("NTFY_URL", "").strip(),
        smtp_host=smtp_host,
        smtp_port=int(os.environ.get("SMTP_PORT", "587")),
        smtp_user=os.environ.get("SMTP_USER", "").strip(),
        smtp_password=os.environ.get("SMTP_PASSWORD", "").strip(),
        smtp_to=os.environ.get("SMTP_TO", "").strip(),
        imap_host=imap_host,
        imap_port=int(os.environ.get("IMAP_PORT", "993")),
        imap_scan_broker_emails=os.environ.get("IMAP_SCAN_BROKER_EMAILS", "true").strip().lower()
        in {"1", "true", "yes"},
        plaid_client_id=os.environ.get("PLAID_CLIENT_ID", "").strip(),
        plaid_secret=os.environ.get("PLAID_SECRET", "").strip(),
        plaid_env=os.environ.get("PLAID_ENV", "sandbox").strip().lower(),
        profile=profile,
        using_example_profile=using_example,
        asset_classes=asset_classes,
        tax_limits=tax_limits,
    )
