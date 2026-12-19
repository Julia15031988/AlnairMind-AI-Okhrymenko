"""The archived baseline artifacts match the hashes published in the report."""

import hashlib
import json
import re
from pathlib import Path

from eval.dataset import dataset_dir, read_manifest

ROOT = Path(__file__).resolve().parents[1] / "eval"
ARCHIVE = ROOT / "artifacts" / "v1" / "semantic-dev"
REPORT = ROOT / "reports" / "baseline-v1-dev-semantic-phase7.md"
FILES = ("raw_results.jsonl", "config.json", "metrics.json")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_archived_artifacts_match_the_published_hashes() -> None:
    report = REPORT.read_text(encoding="utf-8")
    for name in FILES:
        match = re.search(rf"\| `{re.escape(name)}` \| `([0-9a-f]{{64}})` \|", report)
        assert match, name
        assert sha256(ARCHIVE / name) == match.group(1), name


def test_archive_describes_the_frozen_dataset_and_the_development_split() -> None:
    config = json.loads((ARCHIVE / "config.json").read_text(encoding="utf-8"))
    manifest = read_manifest(dataset_dir("v1"))
    assert config["dataset"]["sha256"] == manifest["dataset_sha256"]
    assert config["split"] == "dev"
    lines = (ARCHIVE / "raw_results.jsonl").read_text(encoding="utf-8").splitlines()
    ids = {json.loads(line)["query_id"] for line in lines}
    assert len(ids) == 60 and all(i.startswith("dev-") for i in ids)


def test_archive_holds_no_credentials_or_personal_paths() -> None:
    text = "".join((ARCHIVE / name).read_text(encoding="utf-8") for name in FILES)
    for marker in ("postgresql+", "C:\\", "/Users/", "127.0.0.1"):
        assert marker not in text, marker
    # The model signature has "name@revision"; an e-mail address has a dot after it.
    assert not re.search(r"\w@\w+\.\w", text)
