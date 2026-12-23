import json
import zipfile
from pathlib import Path

import pytest

from scripts.import_pack import import_pack


def test_import_pack_creates_missing_data_directories_and_keeps_reference_files(tmp_path: Path):
    archive = tmp_path / "claims.zip"
    data_dir = tmp_path / "new" / "data"
    index = [{"claim_id": f"CLM{number:03d}", "files": []} for number in range(60)]
    with zipfile.ZipFile(archive, "w") as pack:
        pack.writestr("claims/CLM000/bill.pdf", b"synthetic")
        pack.writestr("claims_index.json", json.dumps(index))
        pack.writestr("gold_set_20.json", "[]")
        pack.writestr("policies/policy.pdf", b"policy")

    assert import_pack(archive, data_dir) == 60
    assert (data_dir / "claims" / "CLM000" / "bill.pdf").read_bytes() == b"synthetic"
    assert json.loads((data_dir / "reference" / "claims_index.json").read_text()) == index
    assert (data_dir / "reference" / "gold_set_20.json").read_text() == "[]"
    assert (data_dir / "reference" / "policies" / "policy.pdf").read_bytes() == b"policy"


def test_import_pack_rejects_archive_path_traversal(tmp_path: Path):
    archive = tmp_path / "malicious.zip"
    data_dir = tmp_path / "data"
    with zipfile.ZipFile(archive, "w") as pack:
        pack.writestr("../outside.txt", b"unsafe")

    with pytest.raises(ValueError, match="Unsafe archive path"):
        import_pack(archive, data_dir)
    assert not (tmp_path / "outside.txt").exists()
