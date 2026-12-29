import os
from datetime import timedelta, timezone
from pathlib import Path


def load_env() -> None:
    """Читает .env рядом с ботом; переменные хостинга имеют приоритет."""
    path = Path(__file__).with_name(".env")
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                if value.strip():
                    os.environ.setdefault(key.strip(), value.strip())


load_env()
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
OWNER_ID = int(os.getenv("OWNER_ID") or 0)
DATA_DIR = Path(os.getenv("DATA_DIR") or "/app/data")
MSK = timezone(timedelta(hours=3))
