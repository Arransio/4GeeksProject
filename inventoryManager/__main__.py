"""Run the inventory API locally."""

from __future__ import annotations

import os
from pathlib import Path

import uvicorn

from inventory import InventoryService
from api import create_app


def load_local_env() -> None:
    env_file = Path(__file__).resolve().parents[1] / ".env.local"
    if not env_file.is_file():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


def main() -> None:
    load_local_env()
    database_path = os.environ.get("INVENTORY_DATABASE", "inventory.sqlite3")
    host = os.environ.get("INVENTORY_HOST", "127.0.0.1")
    port = int(os.environ.get("INVENTORY_PORT", "8766"))
    inventory = InventoryService(database_path=database_path)
    try:
        uvicorn.run(create_app(inventory), host=host, port=port)
    finally:
        inventory.close()


if __name__ == "__main__":
    main()