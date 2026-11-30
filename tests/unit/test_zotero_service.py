import json
import socket
import pytest
from types import SimpleNamespace

from scripts import zotero_service


def test_concurrent_startup_and_shutdown_updates_are_complete_json(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import time
    state = tmp_path / "state.json"
    zotero_service.write_state(state, "initial", "checking", "initial")
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(zotero_service.write_state, state, str(i), "stopped", str(i) * (1000+i)) for i in range(80)]
        while not all(job.done() for job in futures):
            try:
                data = json.loads(state.read_text(encoding="utf-8"))
            except PermissionError:
                time.sleep(.001)
                continue
            if data["instance"] != "initial":
                i = int(data["instance"])
                assert data["message"] == str(i) * (1000+i)
            time.sleep(.001)
        for job in futures:
            job.result()
    assert not list(tmp_path.glob("*.tmp"))


def test_occupied_port_falls_back_without_stopping_existing_listener():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        occupied = listener.getsockname()[1]
        alternative = zotero_service.available_port(occupied)
        assert alternative != occupied
        assert listener.getsockname()[1] == occupied
        with socket.create_connection(("127.0.0.1", occupied), timeout=1):
            connection, _ = listener.accept()
            connection.close()


def test_available_preferred_port_is_preserved():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        preferred = probe.getsockname()[1]
    assert zotero_service.available_port(preferred) == preferred


def test_managed_wsl_workspace_uses_its_own_launcher_lock(tmp_path, monkeypatch):
    monkeypatch.delenv("PAPERLOOM_LAUNCHER_LOCK", raising=False)
    root = tmp_path / "runtime"
    workspace = tmp_path / "local-wsl"
    with zotero_service.acquire_lock(root), zotero_service.acquire_lock(root, str(workspace)):
        assert (root / "scripts" / "launcher.lock").exists()
        assert (workspace / "launcher.lock").exists()


def test_lease_requires_matching_instance_and_recent_heartbeat(tmp_path):
    lease = tmp_path / "lease.json"
    assert not zotero_service.lease_valid(lease, "one", 100)
    lease.write_text(json.dumps({"instance": "one", "time": 80}))
    assert zotero_service.lease_valid(lease, "one", 100)
    assert not zotero_service.lease_valid(lease, "other", 100)
    assert not zotero_service.lease_valid(lease, "one", 141)
    assert not zotero_service.lease_valid(lease, "one", 40)


def test_reuses_existing_service_without_taking_ownership(tmp_path, monkeypatch):
    lease = tmp_path / "lease.json"
    lease.write_text(json.dumps({"instance": "one", "time": 100}))
    monkeypatch.setattr(zotero_service.time, "time", lambda: 100)
    monkeypatch.setattr(zotero_service, "compatible_service", lambda url, *args: True)
    monkeypatch.setattr(zotero_service, "acquire_lock", lambda root: (_ for _ in ()).throw(AssertionError("no new process")))
    args = SimpleNamespace(state_file=tmp_path / "state.json", lease_file=lease, instance="one", port=8765)
    assert zotero_service.run(args) == 0
    state = json.loads(args.state_file.read_text(encoding="utf-8"))
    assert state["phase"] == "ready" and state["owned"] is False


def test_invalid_lease_fails_before_launching_any_process(tmp_path, monkeypatch):
    monkeypatch.setattr(zotero_service, "compatible_service", lambda url: (_ for _ in ()).throw(AssertionError("lease checked first")))
    args = SimpleNamespace(state_file=tmp_path / "state.json", lease_file=tmp_path / "missing", instance="one", port=8765)
    assert zotero_service.run(args) == 1
    assert json.loads(args.state_file.read_text(encoding="utf-8"))["phase"] == "failed"


def test_unhealthy_live_model_stops_without_restarting_or_launching_api(tmp_path, monkeypatch):
    monkeypatch.setattr(zotero_service, "__file__", str(tmp_path / "scripts" / "zotero_service.py"))
    monkeypatch.setattr(zotero_service, "lease_valid", lambda *a: True)
    monkeypatch.setattr(zotero_service, "compatible_service", lambda *a: False)
    monkeypatch.setattr(zotero_service, "acquire_lock", lambda *a: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(zotero_service, "available_port", lambda value: value)
    monkeypatch.setattr(zotero_service.launcher, "ensure_wsl_keepalive", lambda *a: None)
    calls = []
    monkeypatch.setattr(zotero_service, "WSLModel", lambda: SimpleNamespace(start=lambda ready:calls.append("start"),close=lambda:calls.append("stop")))
    monkeypatch.setattr(zotero_service.time, "sleep", lambda *a: None)
    monkeypatch.setattr(zotero_service, "probe_vlm", lambda: (_ for _ in ()).throw(RuntimeError("OCR probe failed")))
    monkeypatch.setattr(zotero_service.subprocess, "Popen", lambda *a, **kw: pytest.fail("no API before healthy OCR"))
    args = SimpleNamespace(state_file=tmp_path / "state.json", lease_file=tmp_path / "lease.json",
                           instance="test", port=8765, workspace=str(tmp_path / "data"), backend="wsl")
    assert zotero_service.run(args) == 1
    assert calls == ["start", "stop"]
    state = json.loads(args.state_file.read_text(encoding="utf-8"))
    assert state["phase"] == "failed" and state["message"] == "OCR probe failed"


def test_zotero_service_bypasses_proxy_only_for_loopback_and_existing_exclusions():
    env = {
        "HTTP_PROXY": "http://proxy.example:8080",
        "NO_PROXY": " corp.example,127.0.0.1 ",
        "no_proxy": "internal.example",
    }
    zotero_service.bypass_loopback_proxy(env)
    zotero_service.bypass_loopback_proxy(env)
    assert env["NO_PROXY"] == env["no_proxy"] == "corp.example,127.0.0.1,internal.example,localhost,::1"
    assert env["HTTP_PROXY"] == "http://proxy.example:8080"


def test_adding_loopback_exclusions_preserves_windows_registry_proxy():
    system = {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"}
    env = {"NO_PROXY": "corp.example"}
    zotero_service.bypass_loopback_proxy(env, system)
    assert env["HTTP_PROXY"] == system["http"]
    assert env["HTTPS_PROXY"] == system["https"]
    assert env["NO_PROXY"] == "corp.example,localhost,127.0.0.1,::1"
    assert env["PAPERBRIDGE_USE_WINDOWS_SYSTEM_PROXY"] == "1"

    explicit = {"https_proxy": "http://other.example:8080"}
    zotero_service.bypass_loopback_proxy(explicit, system)
    assert explicit["https_proxy"] == "http://other.example:8080"
    assert "HTTPS_PROXY" not in explicit
    assert "HTTP_PROXY" not in explicit
    assert "PAPERBRIDGE_USE_WINDOWS_SYSTEM_PROXY" not in explicit


def test_single_slow_probe_reuses_warm_model(monkeypatch):
    probes = []
    def probe():
        probes.append(True)
        if len(probes) == 1:
            raise TimeoutError("model still warming up")
    monkeypatch.setattr(zotero_service, "probe_vlm", probe)
    monkeypatch.setattr(zotero_service.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(zotero_service.subprocess, "run", lambda *a, **kw: pytest.fail("healthy model must not restart"))
    zotero_service.probe_warm_model(lambda *a: None)
    assert len(probes) == 2
def test_old_export_service_is_not_mistaken_for_current_backend(monkeypatch):
    from io import BytesIO
    monkeypatch.setattr(zotero_service.urllib.request, "urlopen", lambda *a, **kw: BytesIO(b'{"protocol":2}'))
    assert not zotero_service.compatible_service("http://127.0.0.1:8765")
    monkeypatch.setattr(zotero_service.urllib.request, "urlopen", lambda *a, **kw: BytesIO(b'{"protocol":2,"export_schema":3}'))
    assert not zotero_service.compatible_service("http://127.0.0.1:8765")
    monkeypatch.setattr(zotero_service.urllib.request, "urlopen", lambda *a, **kw: BytesIO(b'{"protocol":2,"export_schema":3,"features":["force-ocr","cancel-ocr"]}'))
    assert not zotero_service.compatible_service("http://127.0.0.1:8765")
    monkeypatch.setattr(zotero_service.urllib.request, "urlopen", lambda *a, **kw: BytesIO(b'{"protocol":2,"export_schema":5,"features":["force-ocr","cancel-ocr"]}'))
    assert not zotero_service.compatible_service("http://127.0.0.1:8765")
    monkeypatch.setattr(zotero_service.urllib.request, "urlopen", lambda *a, **kw: BytesIO(b'{"protocol":2,"export_schema":7,"features":["force-ocr","cancel-ocr","edited-source"]}'))
    assert not zotero_service.compatible_service("http://127.0.0.1:8765")
    monkeypatch.setattr(zotero_service.urllib.request, "urlopen", lambda *a, **kw: BytesIO(b'{"protocol":2,"export_schema":13,"features":["force-ocr","cancel-ocr","edited-source"]}'))
    assert zotero_service.compatible_service("http://127.0.0.1:8765")


def test_another_managed_session_is_not_reused_as_an_external_service(monkeypatch):
    from io import BytesIO
    status = {"protocol":2,"export_schema":13,"features":["force-ocr","cancel-ocr","edited-source"],"managed_owner":"first"}
    monkeypatch.setattr(zotero_service.urllib.request, "urlopen", lambda *a, **kw: BytesIO(json.dumps(status).encode()))
    assert not zotero_service.compatible_service("http://127.0.0.1:8765")
    assert not zotero_service.compatible_service("http://127.0.0.1:8765",owner="second")
    assert zotero_service.compatible_service("http://127.0.0.1:8765",owner="first")


