from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
MANAGED_KEYS = {"SARVAM_API_KEY", "CLAUSE_LLM_PROVIDER", "CLAUSE_LLM_MODEL"}


def write_private_config(env_file: Path, api_key: str) -> None:
    existing = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
    retained = [
        line for line in existing.splitlines()
        if not ("=" in line and line.split("=", 1)[0].strip() in MANAGED_KEYS)
    ]
    if retained and retained[-1].strip():
        retained.append("")
    retained.extend([
        "CLAUSE_LLM_PROVIDER=sarvam",
        "CLAUSE_LLM_MODEL=sarvam-105b",
        f"SARVAM_API_KEY={api_key}",
    ])

    env_file.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=env_file.parent, prefix=".env.", delete=False) as handle:
        temporary_path = Path(handle.name)
        handle.write("\n".join(retained) + "\n")
    if os.name != "nt":
        temporary_path.chmod(0o600)
    temporary_path.replace(env_file)
    if os.name != "nt":
        env_file.chmod(0o600)

    gitignore = env_file.parent / ".gitignore"
    ignored = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
    if ".env" not in {line.strip() for line in ignored.splitlines()}:
        with gitignore.open("a", encoding="utf-8") as handle:
            if ignored and not ignored.endswith("\n"):
                handle.write("\n")
            handle.write(".env\n")


def wait_for_health() -> bool:
    for _ in range(30):
        try:
            with urllib.request.urlopen("http://127.0.0.1:8003/health", timeout=2) as response:
                return response.status == 200
        except Exception:
            time.sleep(2)
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Enable Sarvam Chat privately for this app.")
    parser.add_argument("--restart", action="store_true", help="Recreate the claims container after saving the key (run on the Oracle VM).")
    args = parser.parse_args()

    api_key = getpass.getpass("Sarvam API key (hidden; stored only in the ignored .env file): ").strip()
    if not api_key:
        raise SystemExit("No key entered; nothing changed.")
    write_private_config(ENV_FILE, api_key)
    print("Sarvam provider and model configured. The key was not displayed.")

    if args.restart:
        subprocess.run(
            ["sudo", "-n", "docker", "compose", "-p", "starr-claims-copilot", "up", "-d", "--force-recreate", "claims-copilot"],
            cwd=ROOT,
            check=True,
        )
        if wait_for_health():
            print("Claims service is healthy with Sarvam Chat enabled.")
        else:
            raise SystemExit("Configuration was saved, but the claims service health check did not pass.")


if __name__ == "__main__":
    main()

