"""Bounded, resource-free Markdown export through LibreOffice Writer."""

import asyncio
import base64
import html
import json
import os
import signal
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from markdown_it import MarkdownIt

from ..mcp import BaseMCPServer, Tool, ToolResult

MAX_INPUT_BYTES = 1_000_000
MAX_OUTPUT_BYTES = 10_000_000
TIMEOUT_SECONDS = 60
_slots = threading.BoundedSemaphore(2)


def _render(markdown):
    parser = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")
    # Never pass a URL, path, or raw HTML from the document to the converter.
    parser.add_render_rule("link_open", lambda *args: "")
    parser.add_render_rule("link_close", lambda *args: "")
    parser.add_render_rule("image", lambda self, tokens, idx, *args: html.escape(tokens[idx].content))
    return parser.render(markdown)


def _failure(code, message):
    return ToolResult.error(json.dumps({"error": {"code": code, "message": message}}), error_code=code)


def _convert(markdown, output_format):
    if not _slots.acquire(blocking=False):
        return _failure("CONVERTER_BUSY", "Conversion capacity is busy; try again later.")
    try:
        executable = shutil.which("soffice") or shutil.which("libreoffice")
        if not executable:
            return _failure("CONVERTER_UNAVAILABLE", "LibreOffice is unavailable.")
        with tempfile.TemporaryDirectory(prefix="document-export-") as directory:
            root = Path(directory)
            source = root / "document.html"
            source.write_text('<!doctype html><html><head><meta charset="utf-8"></head><body>'
                              + _render(markdown) + '</body></html>', encoding="utf-8")
            target = "docx:Office Open XML Text" if output_format == "docx" else "pdf:writer_pdf_Export"
            command = [executable, "--headless", "--nologo", "--nodefault", "--nofirststartwizard",
                       f"-env:UserInstallation={(root / 'profile').as_uri()}",
                       "--infilter=HTML (StarWriter)", "--convert-to", target,
                       "--outdir", str(root), str(source)]
            try:
                process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           start_new_session=True)
                returncode = process.wait(timeout=TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
                return _failure("CONVERSION_TIMEOUT", "Document conversion timed out.")
            output = root / f"document.{output_format}"
            if returncode != 0 or not output.is_file():
                return _failure("CONVERSION_FAILED", "Document conversion failed.")
            if output.stat().st_size > MAX_OUTPUT_BYTES:
                return _failure("OUTPUT_TOO_LARGE", "Converted document exceeds the output size limit.")
            content = output.read_bytes()
            if not content.startswith(b"PK\x03\x04" if output_format == "docx" else b"%PDF-"):
                return _failure("CONVERSION_FAILED", "Document conversion failed.")
            result = {"filename": f"document.{output_format}",
                      "mime_type": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                                    if output_format == "docx" else "application/pdf"),
                      "output_base64": base64.b64encode(content).decode("ascii")}
            return ToolResult.success(json.dumps(result))
    except Exception:
        # Converter diagnostics may contain document data or paths; do not log them.
        return _failure("CONVERSION_FAILED", "Document conversion failed.")
    finally:
        _slots.release()


class DocumentExportMCPServer(BaseMCPServer):
    def __init__(self):
        super().__init__("document-export", "1.0")
        self.is_builtin = True
        self.register_tool(Tool(name="convert_markdown", description="Convert Markdown to an editable DOCX or searchable PDF.",
            input_schema={"type": "object", "properties": {"markdown": {"type": "string"},
                          "format": {"type": "string", "enum": ["docx", "pdf"]}},
                          "required": ["markdown", "format"]}, handler=self.convert_markdown))

    async def convert_markdown(self, markdown=None, format=None):
        if not isinstance(markdown, str) or not markdown.strip():
            return _failure("INVALID_MARKDOWN", "Markdown must be a non-empty string.")
        if format not in ("docx", "pdf"):
            return _failure("INVALID_FORMAT", "Format must be docx or pdf.")
        try:
            size = len(markdown.encode("utf-8"))
        except UnicodeEncodeError:
            return _failure("INVALID_MARKDOWN", "Markdown must be valid UTF-8 text.")
        if size > MAX_INPUT_BYTES:
            return _failure("INPUT_TOO_LARGE", "Markdown exceeds the input size limit.")
        return await asyncio.to_thread(_convert, markdown, format)
