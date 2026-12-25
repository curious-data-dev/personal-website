"""Logging configuration: console + persistent rotating file on the data volume."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.config import settings


def log_dir_path() -> Path:
    if settings.log_dir:
        return Path(settings.log_dir)
    return Path(settings.data_dir) / "logs"


def configure_logging(level: int = logging.INFO, *, log_dir: str | Path | None = None) -> Path:
    """Configure root logging with console + rotating file handler.

    The log file lives under ``<data_dir>/logs/worker.log`` by default, which is
    on the mounted Docker volume and therefore survives container recreation.
    Returns the log directory path.
    """
    target_dir = Path(log_dir) if log_dir is not None else log_dir_path()
    target_dir.mkdir(parents=True, exist_ok=True)
    log_file = target_dir / "worker.log"

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    root = logging.getLogger()
    root.setLevel(level)

    # Make repeated calls deterministic in tests/reloads.
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    root.addHandler(console)

    file_handler = RotatingFileHandler(
        str(log_file),
        maxBytes=settings.log_max_bytes,
        backupCount=settings.log_backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    return target_dir
