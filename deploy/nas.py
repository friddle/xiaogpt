"""Start the speaker bridge or private console from NAS-only configuration.

Keep ``config.json`` and ``secrets.json`` outside the Git checkout. This file
contains no credentials or device addresses.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from pathlib import Path


def _private_json(path: Path) -> dict:
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise PermissionError(f"Private file must be owner-only: {path.name}")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Private file must contain an object: {path.name}")
    return value


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("admin", "speaker"))
    parser.add_argument("--private-root", type=Path, required=True)
    args = parser.parse_args()

    os.umask(0o077)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    root = args.private_root.resolve()
    secrets = _private_json(root / "secrets.json")
    config_path = root / "config.json"
    _private_json(config_path)

    os.environ["XIAOGPT_CONFIG"] = str(config_path)
    os.environ["XIAOGPT_CONVERSATION_LOG"] = str(root / "conversations.jsonl")
    os.environ["XIAOGPT_SPEAKER_STATUS_FILE"] = str(root / "speaker-status.json")
    os.environ["XIAOGPT_MI_TOKEN_PATH"] = str(root / ".mi.token")

    if args.mode == "admin":
        os.environ["XIAOGPT_ADMIN_PASSWORD"] = secrets["admin_password"]
        os.environ["XIAOGPT_ADMIN_USER"] = secrets.get("admin_user", "admin")
        os.environ["XIAOGPT_ADMIN_ALLOW_SHORT_PASSWORD"] = (
            "1" if secrets.get("admin_allow_short_password") is True else "0"
        )
        os.environ["DEEPSEEK_API_KEY"] = secrets["deepseek_api_key"]
        os.environ["XIAOGPT_ADMIN_HOST"] = secrets["admin_host"]
        os.environ["XIAOGPT_ADMIN_PORT"] = str(secrets.get("admin_port", 8767))
        from xiaogpt.admin import main as run_admin

        run_admin()
    else:
        speaker_host = secrets["speaker_host"]
        os.environ["XIAOGPT_HOSTNAME"] = speaker_host
        os.environ["XIAOGPT_BIND_HOST"] = speaker_host
        os.environ["XIAOGPT_PORT"] = str(secrets.get("speaker_port", 9527))
        from xiaogpt.cli import main as run_speaker

        sys.argv = ["xiaogpt", "--config", str(config_path)]
        run_speaker()


if __name__ == "__main__":
    main()
