"""
The form component manifest as the Form MCP uses it (C2).

Membership (``membership-workflow``) maintains the one machine-readable manifest of the form designer's components and ships it with
its releases. The Form MCP only consumes it: ``form_manifest/form-component-manifest.json`` is a byte-for-byte copy of Membership's
file, taken at a recorded commit (``form-component-manifest.pin.json``) and baked into the Router image with the rest of ``src/``.
Nothing here defines a component, reads Membership's database or calls Membership.

Loading refuses a manifest that is missing, unreadable, edited after it was taken (hash), or not the version this code was written for.
Each refusal has a code; the Form MCP reports it and registers no component tools, and its other tools are not affected.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

#: The manifest version this code was written for. Taking a manifest of another version is a deliberate change of this line.
EXPECTED_MANIFEST_VERSION = "1.0.0"
DEFAULT_DIRECTORY = Path(__file__).resolve().parent / "form_manifest"
MANIFEST_FILE = "form-component-manifest.json"
PIN_FILE = "form-component-manifest.pin.json"
LOCALES = ("zh", "en")

_VERSION = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_KIND = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


class ManifestError(Exception):
    """The manifest cannot be used. ``code`` says why; the message holds no file content."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ComponentManifest:
    version: str
    components: Dict[str, Dict[str, Any]]  # by kind, in the manifest's order
    sha256: str
    source_commit: str

    @property
    def kinds(self) -> List[str]:
        return list(self.components)


def load_manifest(directory: Optional[Path] = None, expected_version: str = EXPECTED_MANIFEST_VERSION) -> ComponentManifest:
    directory = Path(directory) if directory is not None else DEFAULT_DIRECTORY
    try:
        raw = (directory / MANIFEST_FILE).read_bytes()
    except OSError:
        raise ManifestError("MANIFEST_MISSING", "the component manifest is not in the image") from None
    try:
        pin = json.loads((directory / PIN_FILE).read_bytes())
        pinned_hash = pin["sha256"]
        pinned_version = pin["manifestVersion"]
        commit = pin["source"]["commit"]
        if not all(isinstance(v, str) and v for v in (pinned_hash, pinned_version, commit)):
            raise ValueError("pin")
    except (OSError, ValueError, KeyError, TypeError):
        raise ManifestError("MANIFEST_PIN_MISSING", "the record of where the component manifest came from is missing or unreadable") from None
    digest = hashlib.sha256(raw).hexdigest()
    if digest != pinned_hash:
        raise ManifestError("MANIFEST_MODIFIED", "the component manifest is not the file that was taken from Membership (hash differs)")
    try:
        document = json.loads(raw)
    except ValueError:
        raise ManifestError("MANIFEST_INVALID", "the component manifest is not valid JSON") from None
    version = document.get("manifestVersion") if isinstance(document, dict) else None
    if not isinstance(version, str) or not _VERSION.match(version):
        raise ManifestError("MANIFEST_INVALID", "the component manifest has no version of the form major.minor.patch")
    if version != expected_version or pinned_version != version:
        raise ManifestError("MANIFEST_VERSION_MISMATCH",
                            f"the component manifest is version {version} but this Form MCP is written for {expected_version}")
    entries = document.get("components")
    if not isinstance(entries, list) or not entries:
        raise ManifestError("MANIFEST_INVALID", "the component manifest lists no components")
    components: Dict[str, Dict[str, Any]] = {}
    for entry in entries:
        kind = entry.get("kind") if isinstance(entry, dict) else None
        if not isinstance(kind, str) or not _KIND.match(kind) or kind in components:
            raise ManifestError("MANIFEST_INVALID", "a component of the manifest has no usable, unique kind")
        components[kind] = entry
    return ComponentManifest(version=version, components=components, sha256=digest, source_commit=commit)
