"""``contracts/`` stays in sync with the code, and CONTRACT.md stays verbatim."""

from __future__ import annotations

import hashlib

from santro.api.schemas import CONTRACT_VERSION
from tests.contract.harness import REPO_ROOT, load_script

CONTRACT = REPO_ROOT / "contracts" / "CONTRACT.md"

# sha256 of contracts/CONTRACT.md for v1.8.0. Update only together with a version bump (§13).
# pragma: allowlist nextline secret
CONTRACT_SHA256 = "0a4358ab0fb502a9e3fc5d5a333e849e43666c1e0fb456a0c75956be427431fb"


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
