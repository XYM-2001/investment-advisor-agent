"""Module entrypoint for python -m invest_agent."""

import os
import sys
from pathlib import Path


def _redirect_headless_output() -> None:
    """pythonw has no console (stdout/stderr are None); log to data/autorun.log instead."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    data_dir = Path(__file__).resolve().parents[2] / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    log = open(data_dir / "autorun.log", "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = log
    if sys.stderr is None:
        sys.stderr = log
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")


_redirect_headless_output()

from invest_agent.cli import app  # noqa: E402

if __name__ == "__main__":
    app()
