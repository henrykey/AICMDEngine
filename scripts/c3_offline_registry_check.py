#!/usr/bin/env python
"""
C3: offline check of the form component tools through the MCP registry.

    python scripts/c3_offline_registry_check.py <path to Membership's form-component-manifest.json>

Does what src/main.py does for this server (MCPRegistry(), FORM_MCP(membership_base_url=settings.membership_service_url),
register_mcp) in an offline process, then looks the tools up and calls them through MCPRegistry.execute_command. It starts no
server, opens no database, calls no model and no Membership: the network calls of this process are made to fail on purpose.
The expected entries are read from the Membership file given on the command line, not from this repository's copy.
Exit code 0 only when every check holds.
"""

import asyncio
import hashlib
import json
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# nothing here may reach a network: any attempt is an error of the check
def _no_network(*args, **kwargs):
    raise AssertionError("network access attempted during the offline check")

socket.socket.connect = _no_network  # type: ignore[assignment]
socket.create_connection = _no_network  # type: ignore[assignment]

from src.core.config import settings  # noqa: E402
from src.mcp.registry import MCPRegistry  # noqa: E402
from src.mcp_servers.form_mcp import FORM_MCP  # noqa: E402

OLD_TOOLS = ["find_forms", "suggest_form"]
failures = []
lines = []


def check(ok, what):
    lines.append(("PASS" if ok else "FAIL") + "  " + what)
    if not ok:
        failures.append(what)


async def main(manifest_path):
    raw = Path(manifest_path).read_bytes()
    manifest = json.loads(raw)
    expected = {c["kind"]: c for c in manifest["components"]}
    print(f"python {sys.version.split()[0]}; manifest {manifest['manifestVersion']} sha256 {hashlib.sha256(raw).hexdigest()[:12]}, "
          f"{len(expected)} components")

    # the assembly of src/main.py for this server
    registry = MCPRegistry()
    form_mcp = FORM_MCP(membership_base_url=settings.membership_service_url)
    registry.register_mcp(form_mcp)
    check(form_mcp.component_manifest_error is None, "the manifest loaded without error")
    check(registry.has_mcp("form_mcp") and registry.get_mcp("form_mcp") is form_mcp, "form_mcp is registered")

    info = registry.get_mcp_info("form_mcp")
    listed = [t["name"] for t in info["tools"]]
    component_tools = ["form_component_" + k for k in expected]
    check(sorted(listed) == sorted(component_tools + OLD_TOOLS), f"the registry lists exactly {len(component_tools)} component tools and "
          f"{OLD_TOOLS} ({len(listed)} tools)")
    check(len([n for n in listed if n.startswith("form_component_")]) == 10, "exactly 10 form_component_* tools")
    check(all(registry.get_tool_info("form_mcp", n) is not None for n in listed), "every tool has tool info in the registry")
    check(info.get("version") == "2.4.0" or form_mcp.version == "2.4.0", f"form_mcp version is 2.4.0 (registry: {info.get('version')})")

    for kind, entry in expected.items():
        name = "form_component_" + kind
        result = await registry.execute_command("form_mcp", name)  # locale omitted
        ok = not result.is_error
        answer = json.loads(result.content) if ok else None
        check(ok, f"{name}: call succeeds")
        if not ok:
            continue
        check(set(answer) == {"manifestVersion", "component"}, f"{name}: answer has exactly manifestVersion and component")
        check(answer["manifestVersion"] == "1.0.0" == manifest["manifestVersion"], f"{name}: manifestVersion is 1.0.0")
        check(answer["component"]["kind"] == kind, f"{name}: component kind is {kind}")
        check(answer["component"] == entry, f"{name}: the full entry equals the Membership manifest's entry, field by field")
        check(json.dumps(answer["component"], sort_keys=True) == json.dumps(entry, sort_keys=True), f"{name}: same entry serialized")

    # the old tools are still registered and still answer through the registry as before (shape only: no Membership here)
    for old in OLD_TOOLS:
        check(old in form_mcp.tools and form_mcp.tools[old].input_schema is not None, f"{old} is still registered")

    print("\n".join(lines))
    print(f"\n{len(lines) - len(failures)} passed, {len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1])))
