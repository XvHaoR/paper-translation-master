import subprocess
from types import SimpleNamespace

import pytest

from scripts import wsl_model as model


def test_model_lock_is_shared_across_runtime_directories(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    first = model.acquire_model_lock()
    try:
        with pytest.raises(RuntimeError, match="另一个 Zotero"):
            model.acquire_model_lock()
    finally:
        first.close()
    model.acquire_model_lock().close()


def test_vram_pressure_fails_before_systemd_start(monkeypatch):
    commands = []
    monkeypatch.setattr(model, "acquire_model_lock", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(model.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout="12288, 986\n"))
    def command(*args, **kwargs):
        commands.append(args)
        return SimpleNamespace(stdout="inactive\n")
    monkeypatch.setattr(model, "command", command)
    with pytest.raises(RuntimeError, match="显存不足"):
        model.WSLModel().start(lambda: False)
    assert [args[:2] for args in commands] == [("systemctl", "show")]


def test_failed_start_never_restarts_and_close_verifies_stop(monkeypatch):
    commands, closed = [], []
    monkeypatch.setattr(model, "acquire_model_lock", lambda: SimpleNamespace(close=lambda: closed.append(True)))
    monkeypatch.setattr(model, "check_gpu_memory", lambda: None)
    def command(*args, **kwargs):
        commands.append(args)
        return SimpleNamespace(stdout="failed\n")
    monkeypatch.setattr(model, "command", command)
    owner = model.WSLModel()
    with pytest.raises(RuntimeError, match="已停止自动重启"):
        owner.start(lambda: False)
    owner.close()
    assert commands.count(("systemctl", "start", model.UNIT)) == 1
    assert not any("restart" in args for args in commands)
    assert ("systemctl", "stop", "--no-block", model.UNIT) in commands
    assert closed == [True]
    owner.close()
    with pytest.raises(RuntimeError, match="取消"):
        owner.start(lambda: False)


def test_warm_external_model_is_borrowed_without_systemd_changes(monkeypatch):
    released = []
    monkeypatch.setattr(model, "acquire_model_lock", lambda: SimpleNamespace(close=lambda: released.append(True)))
    monkeypatch.setattr(model, "check_gpu_memory", lambda: pytest.fail("warm model must not reserve twice"))
    monkeypatch.setattr(model, "command", lambda *a, **kw: pytest.fail("borrowed model must stay running"))
    owner = model.WSLModel()
    owner.start(lambda: True)
    owner.close()
    assert released == [True]


def test_owned_model_shutdown_failure_is_not_success(monkeypatch):
    commands = []
    monkeypatch.setattr(model, "acquire_model_lock", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(model, "check_gpu_memory", lambda: None)
    def command(*args, **kwargs):
        commands.append(args)
        if "stop" in args:
            raise subprocess.TimeoutExpired(args, 15)
        return SimpleNamespace(stdout="inactive\n")
    monkeypatch.setattr(model, "command", command)
    owner = model.WSLModel()
    readiness = iter([False, True])
    owner.start(lambda: next(readiness))
    assert ("systemctl", "start", model.UNIT) in commands
    with pytest.raises(subprocess.TimeoutExpired):
        owner.close()
    assert not owner.closed


def test_vl18_user_service_lifetime_does_not_touch_legacy_unit(monkeypatch):
    calls = []
    unit = "paperloom-vl18-vllm.service"
    monkeypatch.setattr(model, "acquire_model_lock", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(model, "check_gpu_memory", lambda: None)

    def command(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(stdout="inactive\n")

    monkeypatch.setattr(model, "command", command)
    owner = model.WSLModel(user_unit=unit)
    readiness = iter([False, True])
    owner.start(lambda: next(readiness))
    owner.close()
    assert [args[2] for args, _ in calls] == ["show", "reset-failed", "start", "stop", "show"]
    assert all(args[:2] == ("systemctl", "--user") and args[-1] == unit and kwargs["as_user"]
               for args, kwargs in calls)
