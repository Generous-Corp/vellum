"""Pinned source prerequisite for the published installer and SDK version tests.

The product-quality and readme-quick-start checkouts fetch full history (depth 0).
Local shallow checkouts must fetch v0.1.6 before running these tests.
"""
from pathlib import Path
import hashlib
import subprocess

ROOT = Path(__file__).resolve().parents[1]
TAG = "v0.1.6"
COMMIT = "9595737b1903819bc497ee41f870b0f36e667c42"
INSTALLER_SHA256 = "5eb67345cb3f9a4273c8c7f785bf3f7387d8287cbb0acf23ce8abcc759313514"


def tagged_blob(path: str, root: Path = ROOT) -> bytes:
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", f"{TAG}^{{commit}}"], cwd=root, stderr=subprocess.PIPE,
        ).decode().strip()
        if commit != COMMIT:
            raise ValueError(f"{TAG} does not peel to {COMMIT}")
        data = subprocess.check_output(["git", "show", f"{COMMIT}:{path}"], cwd=root,
                                       stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as error:
        raise ValueError(f"published release tests require git fetch origin tag {TAG}") from error
    if path == "scripts/install.sh" and hashlib.sha256(data).hexdigest() != INSTALLER_SHA256:
        raise ValueError("tagged installer differs from the immutable HTTPS release asset")
    return data
