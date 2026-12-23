from __future__ import annotations

import argparse
import json
import shutil
import stat
import zipfile
from pathlib import Path, PurePosixPath


def safe_destination(root: Path, archive_name: str) -> Path:
    relative = PurePosixPath(archive_name)
    if relative.is_absolute() or any(part in {"..", ""} for part in relative.parts):
        raise ValueError(f"Unsafe archive path: {archive_name}")
    destination = root.joinpath(*relative.parts).resolve()
    if root.resolve() not in destination.parents and destination != root.resolve():
        raise ValueError(f"Archive path escapes data directory: {archive_name}")
    return destination


def import_pack(archive: Path, data_dir: Path) -> int:
    data_dir.mkdir(parents=True, exist_ok=True)
    claims_root = data_dir / "claims"
    reference_root = data_dir / "reference"
    claims_root.mkdir(parents=True, exist_ok=True)
    reference_root.mkdir(parents=True, exist_ok=True)
    allowed = {"claims_index.json", "gold_set_20.json"}
    with zipfile.ZipFile(archive) as pack:
        for item in pack.infolist():
            if item.is_dir():
                continue
            unix_mode = item.external_attr >> 16
            if stat.S_ISLNK(unix_mode):
                raise ValueError(f"Archive symlink is not allowed: {item.filename}")
            destination = safe_destination(data_dir, item.filename)
            if item.filename.startswith("claims/"):
                target = safe_destination(claims_root, item.filename.removeprefix("claims/"))
            elif item.filename.startswith("policies/"):
                target = safe_destination(reference_root, item.filename)
            elif item.filename in allowed:
                target = safe_destination(reference_root, item.filename)
            else:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with pack.open(item) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)
    index = json.loads((reference_root / "claims_index.json").read_text(encoding="utf-8"))
    if len(index) != 60:
        raise ValueError(f"Expected 60 claims, got {len(index)}")
    return len(index)


def main() -> None:
    parser = argparse.ArgumentParser(description="Import the synthetic pack to ignored local data storage")
    parser.add_argument("archive", type=Path)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args()
    count = import_pack(args.archive, args.data_dir)
    print(f"Imported {count} claim folders and local reference files to {args.data_dir.resolve()}")


if __name__ == "__main__":
    main()

