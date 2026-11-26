import asyncio
import base64
import io
import json
import shutil
import subprocess
import time
import zipfile

import pytest

from src.mcp import MCPRegistry
from src.mcp.protocol_handler import MCPMessage, MCPProtocolHandler
from src.mcp_servers import document_export_mcp as export
from src.routers.mcp_ws import _log_tool_execution
from fastapi import FastAPI
from fastapi.testclient import TestClient
from src.routers import mcp_ws


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_validation_and_converter_errors(monkeypatch):
    server = export.DocumentExportMCPServer()
    async def code(markdown, fmt):
        result = await server.convert_markdown(markdown, fmt)
        assert result.is_error
        return json.loads(result.content)["error"]["code"]
    assert await code("  ", "pdf") == "INVALID_MARKDOWN"
    assert await code("hello", "PDF") == "INVALID_FORMAT"
    assert await code("x" * (export.MAX_INPUT_BYTES + 1), "pdf") == "INPUT_TOO_LARGE"
    monkeypatch.setattr(export.shutil, "which", lambda _: None)
    assert await code("hello", "pdf") == "CONVERTER_UNAVAILABLE"
    monkeypatch.setattr(export.shutil, "which", lambda _: "/converter")
    class TimeoutProcess:
        pid = 99999999
        def wait(self, timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired("converter", 1)
            return -9
    monkeypatch.setattr(export.subprocess, "Popen", lambda *a, **k: TimeoutProcess())
    assert await code("hello", "pdf") == "CONVERSION_TIMEOUT"
    class FailedProcess:
        def wait(self, timeout=None):
            return 1
    monkeypatch.setattr(export.subprocess, "Popen", lambda *a, **k: FailedProcess())
    assert await code("hello", "pdf") == "CONVERSION_FAILED"
    export._slots.acquire()
    export._slots.acquire()
    try:
        assert await code("hello", "pdf") == "CONVERTER_BUSY"
    finally:
        export._slots.release()
        export._slots.release()


def test_render_never_emits_resource_references():
    rendered = export._render('![remote](https://example.com/a) [local](file:///etc/passwd)\n\n'
                              '<img src="file:///etc/passwd">')
    assert '<img' not in rendered and '<a ' not in rendered
    assert 'src=' not in rendered.replace('&lt;img src=', '')
    assert 'https://example.com' not in rendered


def test_timeout_kills_converter_children_and_cleans_up(tmp_path, monkeypatch):
    marker = tmp_path / "child-survived"
    executable = tmp_path / "converter"
    executable.write_text(f"#!/bin/sh\n(sleep 1; touch '{marker}') &\nwait\n")
    executable.chmod(0o755)
    monkeypatch.setattr(export.shutil, "which", lambda _: str(executable))
    monkeypatch.setattr(export, "TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(export.tempfile, "tempdir", str(tmp_path))
    result = export._convert("test", "pdf")
    assert json.loads(result.content)["error"]["code"] == "CONVERSION_TIMEOUT"
    assert not list(tmp_path.glob("document-export-*"))
    time.sleep(1.2)
    assert not marker.exists()


@pytest.mark.anyio
async def test_audit_does_not_record_markdown():
    class Audit:
        async def log_operation(self, **kwargs):
            self.record = kwargs
    audit = Audit()
    await _log_tool_execution({"params": {"name": "document-export.convert_markdown",
        "arguments": {"markdown": "private content", "format": "pdf"}}},
        {"result": {"isError": False}}, {"tenant_id": 1, "member_id": 2}, audit)
    assert audit.record["arguments"] == {}


@pytest.mark.skipif(not shutil.which("soffice"), reason="LibreOffice required")
def test_websocket_mcp_boundary(monkeypatch):
    registry = MCPRegistry()
    registry.register_mcp(export.DocumentExportMCPServer())
    monkeypatch.setattr("src.core.dependencies.get_mcp_registry", lambda: registry)
    async def authenticate(self, websocket):
        return {"client_id": "export-test", "tenant_id": 1}
    monkeypatch.setattr(mcp_ws.MCPJWTAuth, "authenticate_websocket", authenticate)
    app = FastAPI()
    app.include_router(mcp_ws.router)
    with TestClient(app) as client, client.websocket_connect("/mcp/v1?token=test") as ws:
        ws.send_json({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert any(t["name"] == "document-export.convert_markdown" for t in ws.receive_json()["result"]["tools"])
        ws.send_json({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "document-export.convert_markdown", "arguments": {"markdown": "# 测试", "format": "docx"}}})
        response = ws.receive_json()["result"]
        assert not response["isError"]
        assert base64.b64decode(json.loads(response["content"][0]["text"])["output_base64"]).startswith(b"PK")


@pytest.mark.anyio
@pytest.mark.skipif(not shutil.which("soffice") or not shutil.which("pdftotext"), reason="LibreOffice and pdftotext required")
async def test_mcp_conversion_real_files(tmp_path):
    registry = MCPRegistry()
    registry.register_mcp(export.DocumentExportMCPServer())
    handler = MCPProtocolHandler()
    context = {"registry": registry, "jwt_token": "test-token", "client_info": {"tenant_id": 1}}
    listing = await handler._handle_tools_list(MCPMessage(), context)
    assert any(t["name"] == "document-export.convert_markdown" for t in listing["tools"])
    markdown = '# 会议纪要 Meeting Minutes\n\n**决议 Approved**\n\n- 第一项 123\n- Second item 456\n\n| 姓名 | 数量 |\n| --- | --- |\n| 张三 | 12345 |\n\n' + ('本次会议讨论项目进度和质量。 Project progress 2026.\n\n' * 150)
    for fmt in ("docx", "pdf"):
        call = MCPMessage(params={"name": "document-export.convert_markdown", "arguments": {"markdown": markdown, "format": fmt}})
        result = await handler._handle_tools_call(call, context)
        assert not result["isError"], result
        payload = json.loads(result["content"][0]["text"])
        assert payload["filename"] == f"document.{fmt}"
        content = base64.b64decode(payload["output_base64"])
        path = tmp_path / payload["filename"]
        path.write_bytes(content)
        if fmt == "docx":
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                xml = archive.read("word/document.xml").decode()
                assert "会议纪要" in xml and "12345" in xml and "<w:tbl>" in xml and "<w:b" in xml
        else:
            text = subprocess.check_output(["pdftotext", str(path), "-"], text=True)
            assert "会议纪要" in text and "张三" in text and "12345" in text
            assert text.count('\f') > 1
    with pytest.raises(ValueError, match="Authenticated token"):
        await handler._handle_tools_call(call, {"registry": registry})
