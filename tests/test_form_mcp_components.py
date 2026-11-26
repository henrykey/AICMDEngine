"""
Tests for the form_component_<kind> tools of form_mcp (C2): one read-only tool for each component of the manifest Membership ships.

The tools read only the manifest copy in src/mcp_servers/form_manifest/ (taken from Membership at a recorded commit). No model, no
Membership call; nothing in these tests needs a real Router (see the report for what was and was not run against one).
"""

import hashlib
import json
import re
import shutil
import sys
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from src.mcp.registry import MCPRegistry
from src.mcp_servers import form_components
from src.mcp_servers.form_components import (
    EXPECTED_MANIFEST_VERSION, MANIFEST_FILE, PIN_FILE, ManifestError, load_manifest,
)
from src.mcp_servers.form_mcp import FORM_MCP

# The ten components of Membership's designer, by the names of its own manifest and contract (B2, 2.3). This list is only what the
# tests expect to find: the tools come from the manifest, not from here.
TEN = ["text", "textarea", "select", "radio", "date", "number", "integer", "boolean", "attachment", "attachments"]
SOURCE = "membership-workflow/src/main/resources/workflow/form/form-component-manifest.json"
MANIFEST_DIR = form_components.DEFAULT_DIRECTORY
OLD_TOOLS = ["find_forms", "suggest_form"]


def shipped():
    return json.loads((MANIFEST_DIR / MANIFEST_FILE).read_bytes())


@pytest.fixture
def mcp():
    return FORM_MCP(membership_base_url="http://membership.test")


def body(result):
    assert not result.is_error, result.content
    return json.loads(result.content)


# ------------------------------------------------------------------ the tools are the manifest's components


def test_exactly_ten_component_tools_and_the_two_old_tools(mcp):
    names = sorted(mcp.tools)
    assert sorted(n for n in names if n.startswith("form_component_")) == sorted("form_component_" + k for k in TEN)
    assert sorted(n for n in names if not n.startswith("form_component_")) == sorted(OLD_TOOLS)
    assert len(names) == 12
    assert mcp.component_manifest_error is None


def test_tool_names_are_the_manifests_kinds_in_its_order(mcp):
    kinds = [c["kind"] for c in shipped()["components"]]
    assert kinds == TEN
    assert [n for n in mcp.tools if n.startswith("form_component_")] == ["form_component_" + k for k in kinds]


@pytest.mark.parametrize("kind", TEN)
async def test_each_tool_returns_its_component_and_the_version(mcp, kind):
    manifest = shipped()
    entry = next(c for c in manifest["components"] if c["kind"] == kind)
    result = await mcp.execute_tool("form_component_" + kind)
    answer = body(result)
    assert set(answer) == {"manifestVersion", "component"}
    assert answer["manifestVersion"] == manifest["manifestVersion"] == EXPECTED_MANIFEST_VERSION
    assert answer["component"] == entry
    assert result.data == answer


@pytest.mark.parametrize("kind", TEN)
def test_each_tool_is_described_and_takes_only_an_optional_locale(mcp, kind):
    tool = mcp.tools["form_component_" + kind]
    assert tool.input_schema["properties"] == {"locale": {"type": "string", "enum": ["zh", "en"], "description": tool.input_schema["properties"]["locale"]["description"]}}
    assert "required" not in tool.input_schema
    assert "read_only" in tool.tags


def test_the_tools_are_discoverable_through_the_registry(mcp):
    registry = MCPRegistry()
    registry.register_mcp(mcp)
    listed = [t["name"] for t in registry.get_mcp_info("form_mcp")["tools"]]
    assert sorted(listed) == sorted(["form_component_" + k for k in TEN] + OLD_TOOLS)
    assert registry.get_tool_info("form_mcp", "form_component_integer") is not None


async def test_a_call_through_the_registry_binds_the_callers_identity_and_ignores_it(mcp):
    registry = MCPRegistry()
    registry.register_mcp(mcp)
    token = "caller-token"
    result = await registry.execute_command("form_mcp", "form_component_integer", auth_token=token, tenant_id=7)
    assert body(result)["component"]["kind"] == "integer"
    assert token not in result.content


async def test_no_call_to_membership_and_nothing_written(mcp):
    async def refuse(*args, **kwargs):
        raise AssertionError("a component tool must not call Membership")

    with patch("src.services.http_client.HTTPClient._send_request", new=refuse):
        for kind in TEN:
            assert not (await mcp.execute_tool("form_component_" + kind)).is_error


# ------------------------------------------------------------------ locale


async def test_locale_omitted_gives_both_names(mcp):
    names = body(await mcp.execute_tool("form_component_select"))["component"]["names"]
    assert names == {"zh": "下拉选择", "en": "Dropdown"}


@pytest.mark.parametrize("locale,expected", [("zh", {"zh": "下拉选择"}), ("en", {"en": "Dropdown"})])
async def test_locale_gives_only_that_name_and_the_rest_is_the_manifests(mcp, locale, expected):
    answer = body(await mcp.execute_tool("form_component_select", locale=locale))
    full = body(await mcp.execute_tool("form_component_select"))
    assert answer["component"]["names"] == expected
    assert {k: v for k, v in answer["component"].items() if k != "names"} == {k: v for k, v in full["component"].items() if k != "names"}
    assert answer["manifestVersion"] == full["manifestVersion"]


async def test_locale_none_is_the_same_as_omitted(mcp):
    assert body(await mcp.execute_tool("form_component_text", locale=None)) == body(await mcp.execute_tool("form_component_text"))


@pytest.mark.parametrize("locale", ["fr", "ZH", "", " zh", 1, True, ["zh"], {"zh": 1}])
async def test_an_invalid_locale_is_refused_and_nothing_is_answered(mcp, locale):
    result = await mcp.execute_tool("form_component_text", locale=locale)
    assert result.is_error and result.error_code == "INVALID_PARAMS"
    assert "manifestVersion" not in result.content


async def test_the_answer_does_not_change_the_manifest_in_memory(mcp):
    first = body(await mcp.execute_tool("form_component_text", locale="zh"))
    first["component"]["settable"].append("key")
    assert "key" not in body(await mcp.execute_tool("form_component_text"))["component"]["settable"]


# ------------------------------------------------------------------ a manifest that cannot be used


def copy_manifest(tmp_path: Path, *, text=None, version=None, pin_hash=None, pin=True, manifest=True) -> Path:
    """A directory with the shipped manifest (or a changed one) and a pin that matches what was written, unless told otherwise."""
    raw = (MANIFEST_DIR / MANIFEST_FILE).read_bytes() if text is None else text
    if version is not None:
        document = json.loads(raw)
        document["manifestVersion"] = version
        raw = json.dumps(document, ensure_ascii=False, indent=2).encode()
    if manifest:
        (tmp_path / MANIFEST_FILE).write_bytes(raw)
    if pin:
        record = json.loads((MANIFEST_DIR / PIN_FILE).read_bytes())
        record["sha256"] = pin_hash or hashlib.sha256(raw).hexdigest()
        if version is not None:
            record["manifestVersion"] = version
        (tmp_path / PIN_FILE).write_text(json.dumps(record))
    return tmp_path


def broken(tmp_path, **kwargs):
    with patch.object(FORM_MCP, "MANIFEST_DIRECTORY", copy_manifest(tmp_path, **kwargs)):
        return FORM_MCP(membership_base_url="http://membership.test")


def test_a_copy_that_matches_its_pin_loads(tmp_path):
    assert broken(tmp_path).component_manifest_error is None


@pytest.mark.parametrize("what,kwargs,code", [
    ("manifest missing", dict(manifest=False), "MANIFEST_MISSING"),
    ("pin missing", dict(pin=False), "MANIFEST_PIN_MISSING"),
    ("edited after it was taken", dict(text=(MANIFEST_DIR / MANIFEST_FILE).read_bytes() + b"\n", pin_hash="0" * 64), "MANIFEST_MODIFIED"),
    ("another version, consistently pinned", dict(version="2.0.0"), "MANIFEST_VERSION_MISMATCH"),
    ("not JSON", dict(text=b"not json"), "MANIFEST_INVALID"),
    ("no version", dict(text=b'{"components":[{"kind":"text"}]}'), "MANIFEST_INVALID"),
    ("no components", dict(text=b'{"manifestVersion":"1.0.0","components":[]}'), "MANIFEST_INVALID"),
    ("a kind that cannot be a tool name", dict(text=b'{"manifestVersion":"1.0.0","components":[{"kind":"Bad Kind"}]}'), "MANIFEST_INVALID"),
    ("a kind twice", dict(text=b'{"manifestVersion":"1.0.0","components":[{"kind":"a"},{"kind":"a"}]}'), "MANIFEST_INVALID"),
])
def test_an_unusable_manifest_is_named_and_offers_no_component_tools_but_keeps_the_old_ones(tmp_path, what, kwargs, code):
    server = broken(tmp_path, **kwargs)
    assert server.component_manifest_error == code, what
    assert server.component_manifest is None
    assert sorted(server.tools) == sorted(OLD_TOOLS)


async def test_calling_a_component_tool_when_there_is_no_manifest_is_an_error(tmp_path):
    server = broken(tmp_path, manifest=False)
    result = await server.execute_tool("form_component_integer")
    assert result.is_error and result.error_code == "TOOL_NOT_FOUND"
    assert server.component("integer").error_code == "MANIFEST_UNAVAILABLE"


def test_the_pin_that_does_not_match_the_file_is_refused_even_when_the_version_is_right(tmp_path):
    copy_manifest(tmp_path, pin_hash="f" * 64)
    with pytest.raises(ManifestError) as e:
        load_manifest(tmp_path)
    assert e.value.code == "MANIFEST_MODIFIED"
    assert "f" * 64 not in str(e.value)


def test_a_version_this_code_is_not_written_for_is_refused_even_when_the_file_is_untouched():
    with pytest.raises(ManifestError) as e:
        load_manifest(MANIFEST_DIR, expected_version="1.1.0")
    assert e.value.code == "MANIFEST_VERSION_MISMATCH"
    assert "1.0.0" in str(e.value) and "1.1.0" in str(e.value)


# ------------------------------------------------------------------ the copy can be traced to Membership


def test_the_pin_records_where_the_copy_came_from():
    pin = json.loads((MANIFEST_DIR / PIN_FILE).read_bytes())
    raw = (MANIFEST_DIR / MANIFEST_FILE).read_bytes()
    assert pin["sha256"] == hashlib.sha256(raw).hexdigest()
    assert pin["manifestVersion"] == json.loads(raw)["manifestVersion"] == EXPECTED_MANIFEST_VERSION
    assert re.fullmatch(r"[0-9a-f]{40}", pin["source"]["commit"])
    assert pin["source"]["repository"] == "membership" and pin["source"]["path"] == SOURCE


def test_the_copy_is_what_membership_holds_at_the_recorded_commit_when_the_checkout_is_there():
    pin = json.loads((MANIFEST_DIR / PIN_FILE).read_bytes())
    checkout = Path(__file__).resolve().parent.parent.parent / "membership"
    if not (checkout / ".git").exists():
        pytest.skip("the Membership checkout is not next to this repository")
    try:
        held = subprocess.run(["git", "-C", str(checkout), "show", f"{pin['source']['commit']}:{SOURCE}"], check=True, capture_output=True).stdout
    except subprocess.CalledProcessError:
        pytest.skip("the recorded commit is not in this checkout")
    assert (MANIFEST_DIR / MANIFEST_FILE).read_bytes() == held


def test_the_manifest_is_inside_src_so_the_router_image_carries_it():
    # Dockerfile.mcp-router copies src/ into the image; the manifest must be under it and not ignored
    root = Path(__file__).resolve().parent.parent
    assert "COPY src/ src/" in (root / "Dockerfile.mcp-router").read_text()
    assert MANIFEST_DIR.relative_to(root).parts[0] == "src"
    ignore = root / ".dockerignore"
    assert not ignore.exists() or "form_manifest" not in ignore.read_text()


def test_the_sync_script_is_there_and_refuses_an_uncommitted_file(tmp_path):
    script = Path(__file__).resolve().parent.parent / "scripts" / "sync_form_component_manifest.py"
    assert script.exists()
    checkout = tmp_path / "membership"
    target = checkout / SOURCE
    target.parent.mkdir(parents=True)
    shutil.copy(MANIFEST_DIR / MANIFEST_FILE, target)
    run = lambda *a: subprocess.run(["git", "-C", str(checkout), *a], check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    run("-c", "user.name=t", "-c", "user.email=t@t", "add", ".")
    run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "m")
    target.write_bytes(target.read_bytes() + b" ")
    result = subprocess.run([sys.executable, str(script), str(checkout)], capture_output=True, text=True)
    assert result.returncode == 1 and "not what the commit holds" in result.stderr


# ------------------------------------------------------------------ the sync script: record rebuilt, short hash, all or nothing

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "sync_form_component_manifest.py"


def load_script():
    import importlib.util
    spec = importlib.util.spec_from_file_location("sync_form_component_manifest", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def membership_checkout(tmp_path, content=None):
    """A git checkout holding the manifest (or the given bytes) at its committed path; returns (checkout, full commit hash)."""
    checkout = tmp_path / "membership"
    file = checkout / SOURCE
    file.parent.mkdir(parents=True)
    file.write_bytes(content if content is not None else (MANIFEST_DIR / MANIFEST_FILE).read_bytes())
    git = lambda *a: subprocess.run(["git", "-C", str(checkout), "-c", "user.name=t", "-c", "user.email=t@t", *a],  # noqa: E731
                                    check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "m")
    return checkout, git("rev-parse", "HEAD")


def snapshot(directory):
    return {p.name: p.read_bytes() for p in sorted(directory.iterdir())} if directory.exists() else None


def test_sync_rebuilds_a_missing_record_from_the_verified_commit(tmp_path):
    sync = load_script()
    checkout, full = membership_checkout(tmp_path)
    target = tmp_path / "target"
    target.mkdir()
    (target / MANIFEST_FILE).write_bytes(b"{}")  # a manifest is there, its record is not
    pin = sync.sync(checkout, target=target)
    raw = (MANIFEST_DIR / MANIFEST_FILE).read_bytes()
    assert (target / MANIFEST_FILE).read_bytes() == raw
    written = json.loads((target / PIN_FILE).read_text())
    assert written == pin
    assert written["manifestVersion"] == EXPECTED_MANIFEST_VERSION == json.loads(raw)["manifestVersion"]
    assert written["sha256"] == hashlib.sha256(raw).hexdigest()
    assert written["source"] == {"repository": "membership", "commit": full, "path": SOURCE}
    assert load_manifest(target).version == EXPECTED_MANIFEST_VERSION  # and the Router's loader accepts the pair
    assert sorted(p.name for p in tmp_path.iterdir()) == ["membership", "target"]  # no staging left behind


def test_sync_into_an_empty_target_by_the_command_line(tmp_path):
    checkout, full = membership_checkout(tmp_path)
    target = tmp_path / "target"
    done = subprocess.run([sys.executable, str(SCRIPT), str(checkout), "--target", str(target)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert json.loads((target / PIN_FILE).read_text())["source"]["commit"] == full


@pytest.mark.parametrize("target_before", ["empty", "both files", "manifest only"])
def test_a_failure_while_putting_the_files_in_place_leaves_the_target_as_it_was(tmp_path, target_before):
    sync = load_script()
    checkout, _ = membership_checkout(tmp_path)
    target = tmp_path / "target"
    target.mkdir()
    if target_before == "both files":
        shutil.copy(MANIFEST_DIR / MANIFEST_FILE, target)
        shutil.copy(MANIFEST_DIR / PIN_FILE, target)
        (target / MANIFEST_FILE).write_bytes((target / MANIFEST_FILE).read_bytes() + b"\n")  # something different to be replaced
    elif target_before == "manifest only":
        (target / MANIFEST_FILE).write_bytes(b"old manifest")
    before = snapshot(target)
    real = sync.os.replace
    calls = []

    def second_one_fails(src, dst):
        calls.append(Path(dst).name)
        if len(calls) == 2:
            raise OSError("disk trouble")
        return real(src, dst)

    with patch.object(sync.os, "replace", second_one_fails), pytest.raises(OSError):
        sync.sync(checkout, target=target)
    assert len(calls) >= 2  # the first file was in place when the second failed
    assert snapshot(target) == before  # not a manifest without its record, nor a record without its manifest
    assert sorted(p.name for p in tmp_path.iterdir()) == ["membership", "target"]


def test_a_manifest_the_loader_refuses_is_not_put_in_place(tmp_path):
    sync = load_script()
    bad = json.dumps({"manifestVersion": "1.0.0", "components": "none"}).encode()
    checkout, _ = membership_checkout(tmp_path, bad)
    target = tmp_path / "target"
    target.mkdir()
    (target / MANIFEST_FILE).write_bytes(b"old manifest")
    before = snapshot(target)
    with pytest.raises(sync.SyncError, match="refused by the loader"):
        sync.sync(checkout, target=target)
    assert snapshot(target) == before


def test_a_short_commit_hash_is_recorded_as_the_full_hash(tmp_path):
    sync = load_script()
    checkout, full = membership_checkout(tmp_path)
    target = tmp_path / "target"
    pin = sync.sync(checkout, commit=full[:8], target=target)
    assert pin["source"]["commit"] == full and re.fullmatch(r"[0-9a-f]{40}", full)
    assert json.loads((target / PIN_FILE).read_text())["source"]["commit"] == full
    load_manifest(target)


def test_a_commit_that_does_not_exist_is_refused_and_writes_nothing(tmp_path):
    sync = load_script()
    checkout, _ = membership_checkout(tmp_path)
    target = tmp_path / "target"
    with pytest.raises(sync.SyncError):
        sync.sync(checkout, commit="deadbeef", target=target)
    assert not target.exists() or not list(target.iterdir())
