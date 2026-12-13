"""Run the MCP transport and approval UI against a disposable Windows Zotero library."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import shutil
import threading
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def wait_for(fn, message, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = fn()
        if result:
            return result
        time.sleep(.15)
    raise RuntimeError(message)


def install(port, xpi):
    def connect():
        try:
            return socket.create_connection(("127.0.0.1", port), timeout=1)
        except OSError:
            return None

    with wait_for(connect, "Marionette did not start") as sock, sock.makefile("rb") as stream:
        sock.settimeout(25)

        def receive():
            length = bytearray()
            while (value := stream.read(1)) != b":":
                if not value:
                    raise RuntimeError("Marionette disconnected")
                length.extend(value)
            return json.loads(stream.read(int(length)))

        def send(seq, name, values):
            data = json.dumps([0, seq, name, values]).encode()
            sock.sendall(str(len(data)).encode() + b":" + data)

        def call(seq, name, values):
            send(seq, name, values)
            while (reply := receive())[1] != seq:
                pass
            if reply[2]:
                raise RuntimeError(reply[2])
            return reply[3]

        receive()
        send(1, "WebDriver:NewSession", {"capabilities": {}})
        time.sleep(1)
        call(2, "Marionette:SetContext", {"value": "chrome"})
        seq = 2

        def window_handles():
            nonlocal seq
            seq += 1
            return call(seq, "WebDriver:GetWindowHandles", {})

        handles = wait_for(window_handles, "Zotero did not open a test window")
        call(seq + 1, "WebDriver:SwitchToWindow", {"handle": handles[0]})
        call(seq + 2, "Addon:Install", {"path": str(xpi), "temporary": True})


def probe_codex(run, url, token):
    executable = shutil.which("codex")
    if not executable:
        raise RuntimeError("Codex CLI is required for --codex")
    name = "paperloom_mcp_fixture"
    with (run / "codex.log").open("wb") as log, subprocess.Popen(
        [executable, "app-server", "-c", f'mcp_servers.{name}.url="{url}"',
         "-c", f'mcp_servers.{name}.bearer_token_env_var="PAPERLOOM_MCP_FIXTURE_TOKEN"'],
        cwd=ROOT, env={**os.environ, "PAPERLOOM_MCP_FIXTURE_TOKEN": token},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True, encoding="utf-8",
    ) as process:
        watchdog = threading.Timer(35, process.kill)
        watchdog.start()
        try:
            messages = [
                {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "mcp-fixture", "version": "1.0"}}},
                {"method": "initialized"},
                {"id": 2, "method": "mcpServerStatus/list", "params": {"serverName": name, "detail": "toolsAndAuthOnly"}},
            ]
            process.stdin.write("".join(json.dumps(message) + "\n" for message in messages))
            process.stdin.flush()
            for line in process.stdout:
                response = json.loads(line)
                if response.get("id") == 2:
                    status = next(row for row in response["result"]["data"] if row["name"] == name)
                    assert {"search_papers", "read_paper", "propose_ocr_edit"} <= set(status["tools"])
                    print("Codex app-server discovered the MCP tools via authenticated Streamable HTTP.")
                    return
            raise RuntimeError("Codex app-server did not return MCP tools")
        finally:
            watchdog.cancel()
            process.terminate()


def exercise(run, url, token, paper, pdf, use_codex=False):
    opener = build_opener(ProxyHandler({}))
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "Authorization": "Bearer " + token}
    seq = 0

    def rpc(method, params=None, *, expected=200, extra_headers=None):
        nonlocal seq
        seq += 1
        message = {"jsonrpc": "2.0", "id": seq, "method": method, "params": params or {}}
        try:
            with opener.open(Request(url, json.dumps(message).encode(),
                                     {**headers, **(extra_headers or {})}), timeout=10) as response:
                assert response.status == expected
                return json.load(response)["result"]
        except HTTPError as exc:
            assert exc.code == expected != 200, f"Expected {expected}, got {exc.code}"
            return None

    def tool(name, **args):
        output = rpc("tools/call", {"name": name, "arguments": args})
        if output.get("isError"):
            raise AssertionError(output["content"][0]["text"])
        return json.loads(output["content"][0]["text"])

    rpc("tools/list", expected=401, extra_headers={"Authorization": "Bearer wrong"})
    rpc("tools/list", expected=403, extra_headers={"Origin": "https://example.invalid"})
    assert rpc("initialize", {"protocolVersion": "2025-11-25"})["protocolVersion"] == "2025-11-25"
    assert len(rpc("tools/list")["tools"]) == 6
    if use_codex:
        probe_codex(run, url, token)
    by_title = tool("search_papers", query="MCP fixture")
    by_doi = tool("search_papers", query="10.9876/mcp-fixture")
    assert by_title == by_doi and by_title["papers"][0]["paper_id"] == paper
    assert by_title["papers"][0]["title"] == "MCP fixture 文献"

    def get(view="metadata", **options):
        return tool("read_paper", paper_id=paper, view=view, **options)

    def confirm(name, proposal, state):
        assert proposal["status"] == "pending"
        path = run / (name + ".json")
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps({"id": proposal["request_id"]}), encoding="utf-8")
        temp.replace(path)

        def completed():
            status = tool("edit_status", request_id=proposal["request_id"])
            return status if status["status"] not in {"pending", "applying"} else None

        result = wait_for(completed, f"{name} did not complete")
        assert result["status"] == state, result

    def metadata(expected, value):
        return tool("propose_metadata_edit", paper_id=paper, field="abstractNote", expected_value=expected, value=value)

    translation = get("translation", pdf_key=pdf, language="zh", limit=8)
    bilingual = get("bilingual", pdf_key=pdf, language="zh", limit=8)
    assert any(chunk["text"] == "测试译文" for chunk in translation["chunks"])
    assert any(chunk["text"] == "测试译文" and chunk["original"] for chunk in bilingual["chunks"])
    original = "Original abstract"
    proposal = metadata(original, "Rejected abstract")
    assert get()["abstract"] == original
    confirm("reject", proposal, "rejected")
    assert get()["abstract"] == original
    proposal = metadata(original, "Updated abstract")
    assert get()["abstract"] == original
    confirm("approve", proposal, "saved")
    assert get()["abstract"] == "Updated abstract"
    data = get("source", pdf_key=pdf)
    while not any(entry["type"] == "paragraph" for entry in data["chunks"]):
        assert data["next_offset"] is not None, "Fixture had no paragraph"
        data = get("source", pdf_key=pdf, offset=data["next_offset"])
    chunk = next(entry for entry in data["chunks"] if entry["type"] == "paragraph")
    proposal = tool("propose_ocr_edit", paper_id=paper, pdf_key=pdf, snapshot=data["snapshot"],
                    block_id=chunk["block_id"], markdown="OCR 已校订")
    assert get("source", pdf_key=pdf)["snapshot"] == data["snapshot"]
    confirm("ocr", proposal, "saved")
    assert get("source", pdf_key=pdf)["snapshot"] != data["snapshot"]
    updated = get("source", pdf_key=pdf, limit=8)
    assert any(entry["text"] == "OCR 已校订" and entry["block_id"] == chunk["block_id"] and entry["page"] == chunk["page"]
               for entry in updated["chunks"])
    confirm("conflict", metadata("Updated abstract", "Outdated proposal"), "failed")
    assert get()["abstract"] == "Updated separately in Zotero"
    (run / "done").touch()


def main():
    from app.pipeline.orchestrator import ConvertOptions, Orchestrator
    from app.services import translator
    from app.services.translation_export import create_ocr_export, create_translation
    from unittest.mock import patch

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zotero", default="C:/Program Files/Zotero/zotero.exe")
    parser.add_argument("--xpi", required=True, type=Path)
    parser.add_argument("--codex", action="store_true", help="Also verify discovery using the installed Codex client")
    args = parser.parse_args()
    run = Path(tempfile.mkdtemp(prefix="ptm-mcp-"))
    print(f"Isolated fixture: {run}", flush=True)
    profile = run / "profile"
    profile.mkdir()
    data_dir = run / "data"
    data_dir.mkdir()

    pdf_path = ROOT / "tests/fixtures/sample_native.pdf"
    source = Orchestrator(run / "workspace").convert(pdf_path, ConvertOptions(ocr_mode="native"))
    assert source.ok, source.errors
    ocr = source.doc_dir / "ocr" / create_ocr_export(source.doc_dir)["id"]
    with patch.object(translator, "translate_batch", side_effect=lambda directory, blocks, *args:
                      {"results": {block: {"text": "测试译文"} for block in blocks}}):
        translated = create_translation(source.doc_dir, {"lang_to": "zh",
                                        "llm_base_url": "https://example.invalid/v1", "llm_model": "fixture"},
                                        translator.TranslateCache(run / "cache.json"))
    translation = source.doc_dir / "translations" / translated["id"]
    (translation / "manifest.json").write_text(json.dumps({**translated, "ocr_revision":
        json.loads((ocr / "manifest.json").read_text(encoding="utf-8"))["source_revision"]}), encoding="utf-8")
    with socket.socket() as probe, socket.socket() as mcp_probe:
        probe.bind(("127.0.0.1", 0))
        mcp_probe.bind(("127.0.0.1", 0))
        marionette_port = probe.getsockname()[1]
        mcp_port = mcp_probe.getsockname()[1]

    prefs = {"extensions.zotero.useDataDir": True, "extensions.zotero.dataDir": str(data_dir),
             "extensions.paperloom.uiLocale": "fr", "extensions.zotero.firstRun": False, "extensions.zotero.sync.autoSync": False,
             "extensions.autoDisableScopes": 0, "extensions.enabledScopes": 15, "xpinstall.signatures.required": False, "extensions.logging.enabled": True,
             "extensions.zotero.automaticScraperUpdates": False, "app.update.disabledForTesting": True,
             "extensions.zoteroWinWordIntegration.skipInstallation": True, "marionette.port": marionette_port}
    (profile / "user.js").write_text("\n".join(
        f"user_pref({json.dumps(key)}, {json.dumps(value)});" for key, value in prefs.items()), encoding="utf-8")
    ready = run / "ready.json"
    result = run / "result.json"
    xpi = run / "test.xpi"
    constants = dict(run=str(run), pdf=str(pdf_path), ocr=str(ocr), ready=str(ready), result=str(result),
                     root=str(ROOT), python=sys.executable, translation=str(translation))
    harness = Path(__file__).with_name("mcp_smoke.js").read_bytes()
    with ZipFile(args.xpi) as source, ZipFile(xpi, "w") as test:
        for name in source.namelist():
            value = source.read(name)
            if name == "bootstrap.js":
                value += b"\nconst mcpTest = " + json.dumps(constants).encode() + b";\n" + harness
            if name == "modules/mcp.js":
                assert b"const port = 23129," in value
                value = value.replace(b"const port = 23129,", f"const port = {mcp_port},".encode(), 1)
            test.writestr(name, value)

    with (run / "zotero.log").open("wb") as log:
        process = subprocess.Popen(
            [args.zotero, "-no-remote", "-profile", str(profile), "-headless", "-ZoteroDebugText",
             "--marionette", "--remote-allow-system-access"], stdout=log, stderr=subprocess.STDOUT,
            env={**os.environ, "MOZ_HEADLESS": "1", "TEMP": str(run), "TMP": str(run)},
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            install(marionette_port, xpi)
            wait_for(lambda: ready.exists() or result.exists(), "MCP test add-on did not start")
            if result.exists():
                raise RuntimeError(result.read_text(encoding="utf-8"))
            connection = json.loads(ready.read_text(encoding="utf-8"))
            exercise(run, f"http://127.0.0.1:{mcp_port}/mcp", connection["token"], connection["paper_id"],
                     connection["pdf_key"], args.codex)
            report = wait_for(lambda: result.exists() and json.loads(result.read_text(encoding="utf-8")), "MCP test did not stop")
            assert report.get("ok"), report
            print("Zotero MCP smoke passed: HTTP authorization, search, source, translation, approval, rejection, stale proposal and shutdown.")
        finally:
            ready.unlink(missing_ok=True)
            import psutil
            for item in psutil.process_iter(["name", "cmdline"]):
                try:
                    cmd = item.info["cmdline"] or []
                    if item.name().lower() == "zotero.exe" and "-profile" in cmd and cmd[cmd.index("-profile") + 1] == str(profile):
                        item.terminate()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            if process.poll() is None:
                process.terminate()


if __name__ == "__main__":
    main()
