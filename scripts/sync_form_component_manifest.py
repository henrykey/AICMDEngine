#!/usr/bin/env python
"""
Takes Membership's form component manifest into this repository (C2).

    python scripts/sync_form_component_manifest.py /path/to/membership [--commit <hash>] [--target <directory>]

Copies ``membership-workflow/src/main/resources/workflow/form/form-component-manifest.json`` byte for byte into
``src/mcp_servers/form_manifest/`` and rewrites the record of its source (version, hash, commit). The commit is the last one of the
Membership checkout that touched the file, or --commit (a short hash or any name git resolves to a commit; the record keeps the full
hash). The file must be exactly what that commit holds, so the copy can be traced.
The two files are prepared in a staging directory and checked with the loader the Router uses; only then are they put in place, and if
that fails the target is left as it was. A missing record is rebuilt from the verified commit.
It changes no code: a manifest of another major.minor.patch also needs EXPECTED_MANIFEST_VERSION in src/mcp_servers/form_components.py.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from src.mcp_servers.form_components import ManifestError, load_manifest  # noqa: E402

SOURCE = "membership-workflow/src/main/resources/workflow/form/form-component-manifest.json"
TARGET = ROOT / "src" / "mcp_servers" / "form_manifest"
MANIFEST = "form-component-manifest.json"
PIN = "form-component-manifest.pin.json"
NOTE = (
    "form-component-manifest.json is a byte-for-byte copy of the file Membership ships. Do not edit it here: "
    "run scripts/sync_form_component_manifest.py against a Membership checkout, which rewrites both files."
)


class SyncError(Exception):
    pass


def git(checkout: Path, *args: str) -> bytes:
    done = subprocess.run(["git", "-C", str(checkout), *args], capture_output=True)
    if done.returncode != 0:
        raise SyncError(f"git {' '.join(args)} failed: {done.stderr.decode().strip()}")
    return done.stdout


def resolve_commit(checkout: Path, name: str | None) -> str:
    """The full hash of the commit to take the file from: --commit resolved to a commit, else the last one that touched the file."""
    if name:
        full = git(checkout, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}").decode().strip()
    else:
        full = git(checkout, "log", "-1", "--format=%H", "--", SOURCE).decode().strip()
    if not re.fullmatch(r"[0-9a-f]{40}", full):
        raise SyncError(f"'{name or SOURCE}' does not resolve to a commit of {checkout}")
    return full


def existing_note(target: Path) -> str:
    try:
        return json.loads((target / PIN).read_text())["note"]
    except (OSError, ValueError, KeyError, TypeError):
        return NOTE


def sync(membership: Path, commit: str | None = None, target: Path = TARGET) -> dict:
    """Puts the manifest of the commit and its record into target, both or (on any failure) neither. Returns the record."""
    raw = (membership / SOURCE).read_bytes()
    full = resolve_commit(membership, commit)
    if git(membership, "show", f"{full}:{SOURCE}") != raw:
        raise SyncError("The file in the checkout is not what the commit holds (uncommitted change?). Commit it in Membership first.")
    try:
        version = json.loads(raw)["manifestVersion"]
    except (ValueError, KeyError, TypeError) as e:
        raise SyncError(f"the manifest has no manifestVersion: {e}") from e
    pin = {
        "manifestVersion": version,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "source": {"repository": "membership", "commit": full, "path": SOURCE},
        "note": existing_note(target),
    }
    target.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".form_manifest_stage_", dir=target.parent))
    backup = Path(tempfile.mkdtemp(prefix=".form_manifest_backup_", dir=target.parent))
    try:
        (stage / MANIFEST).write_bytes(raw)
        (stage / PIN).write_text(json.dumps(pin, indent=2) + "\n")
        try:
            load_manifest(stage, expected_version=version)  # the loader of the Router must accept the pair
        except ManifestError as e:
            raise SyncError(f"the prepared files are refused by the loader ({e.code}): {e}") from e
        moved = []
        try:
            for name in (MANIFEST, PIN):
                if (target / name).exists():
                    shutil.copy2(target / name, backup / name)
                moved.append(name)
                os.replace(stage / name, target / name)
        except BaseException:
            for name in moved:  # put back what was there, remove what was not
                if (backup / name).exists():
                    os.replace(backup / name, target / name)
                else:
                    (target / name).unlink(missing_ok=True)
            raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(backup, ignore_errors=True)
    return pin


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("membership", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--target", type=Path, default=TARGET)
    args = parser.parse_args()
    try:
        pin = sync(args.membership, args.commit, args.target)
    except SyncError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"manifest {pin['manifestVersion']} from {pin['source']['commit'][:8]}, sha256 {pin['sha256'][:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
