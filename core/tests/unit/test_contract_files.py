"""``contracts/`` stays in sync with the code, and CONTRACT.md stays verbatim."""

from __future__ import annotations

import hashlib

from santro.api.schemas import CONTRACT_VERSION
from tests.contract.harness import REPO_ROOT, load_script

CONTRACT = REPO_ROOT / "contracts" / "CONTRACT.md"

# sha256 of contracts/CONTRACT.md for v1.2.3. Update only together with a version bump (§13).
CONTRACT_SHA256 = "0abb329a10c5a33515238d82c32602fc56ba170af24067c74fc4cace88c39ca1"


def test_generated_contract_files_match_code() -> None:
    check_contract = load_script("check_contract")
    problems = check_contract.check()
    assert not problems, "\n".join(problems[:80])


def test_contract_md_is_unchanged() -> None:
    text = CONTRACT.read_text(encoding="utf-8")
    assert text.startswith(f"# SANTRO CONTRACT — v{CONTRACT_VERSION}\n")
    digest = hashlib.sha256(CONTRACT.read_bytes()).hexdigest()
    assert digest == CONTRACT_SHA256, (
        "contracts/CONTRACT.md changed. Contract edits must follow §13: bump the version, update "
        "CHANGELOG.md and this checksum in the same commit."
    )


def test_changelog_mentions_current_version() -> None:
    changelog = (REPO_ROOT / "contracts" / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## {CONTRACT_VERSION}" in changelog
