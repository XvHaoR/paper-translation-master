"""Hidden, leased service process controlled by the Zotero plugin.

The UI reads atomic stage updates. A Zotero heartbeat owns this process; losing
that lease or the parent process stops the owned API tree and dedicated model.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import threading
import tempfile
import urllib.request

if __package__:
    from . import launcher
    from .ocr_health import probe_vlm
    from .process_lifetime import WindowsJob, ParentProcess
    from .runtime_config import runtime_environment
    from .wsl_model import WSLModel, StartupCancelled
else:
    # Windows embeddable Python's ._pth may point at an older engine checkout.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import launcher
    from ocr_health import probe_vlm
    from process_lifetime import WindowsJob, ParentProcess
    from runtime_config import runtime_environment
    from wsl_model import WSLModel, StartupCancelled


def write_state(path: Path, instance: str, phase: str, message: str, **extra) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Startup and the owner watcher may both report shutdown. A shared .tmp
    # filename can be truncated by one writer while the other renames it.
    descriptor, filename = tempfile.mkstemp(prefix=path.stem + ".", suffix=".tmp", dir=path.parent)
    temporary = Path(filename)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump({"instance": instance, "phase": phase, "message": message,
                       "updated_at": time.time(), **extra}, stream, ensure_ascii=False)
        for attempt in range(50):
            try:
                temporary.replace(path)
                break
            except PermissionError:
                # Windows readers may briefly open without delete sharing.
                if attempt == 49:
                    raise
                time.sleep(.02)
    finally:
        temporary.unlink(missing_ok=True)


def lease_valid(path: Path, instance: str, now: float | None = None) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        age = (time.time() if now is None else now) - float(data["time"])
        return data.get("instance") == instance and -30 < age < 60
    except (OSError, ValueError, KeyError, TypeError):
        return False


def compatible_service(url: str, ocr_mode: str = "official", owner: str | None = None, cloud: bool = False) -> bool:
    try:
        release_path = Path(__file__).resolve().parents[1] / "release.json"
        release = json.loads(release_path.read_text(encoding="utf-8")) if release_path.is_file() else {}
        minimum = max(7, int(release.get("minimumExportSchema", 7)))
        with urllib.request.urlopen(url + "/api/zotero/status", timeout=2) as response:
            status = json.load(response)
            return (status.get("protocol") == 2 and status.get("export_schema", 0) >= minimum
                    and bool(status.get("cloud_ocr")) == cloud
                    and (not status.get("managed_owner") or status["managed_owner"] == owner)
                    and (ocr_mode != "rapidocr" or "rapidocr" in status.get("ocr_modes", []))
                    and (ocr_mode != "layout" or ("unified-recognition" in status.get("features", [])
                        and {"mineru", "mineru-local"}.issubset(status.get("ocr_modes", []))))
                    and {"force-ocr", "cancel-ocr", "edited-source"}.issubset(status.get("features", [])))
    except Exception:
        return False


def available_port(preferred: int) -> int:
    """Leave any existing service alone and choose another loopback port."""
    for candidate in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if os.name == "nt":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                probe.bind(("127.0.0.1", candidate))
                return probe.getsockname()[1]
            except OSError:
                if candidate == 0:
                    raise RuntimeError("无法分配本机服务端口，请检查网络设置")
    raise RuntimeError("无法分配本机服务端口")


def signal_process_group(pid: int, sig: signal.Signals) -> None:
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass


def acquire_lock(root: Path, workspace: str | None = None):
    # An isolated test workspace can supply its own lock without contending
    # with the user's live project service or sharing any model processes.
    lock_dir = Path(workspace).resolve() if workspace else root / "scripts"
    path = Path(os.environ.get("PAPERLOOM_LAUNCHER_LOCK", lock_dir / "launcher.lock"))
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.open("a+b")
    lock.seek(0)
    deadline = time.monotonic() + 30
    while True:
        try:
            lock.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if time.monotonic() >= deadline:
                lock.close()
                raise RuntimeError("另一个 PaperLoom 启动器仍在运行，请停止该启动器后重试")
            time.sleep(.25)
    return lock


def probe_warm_model(update, base_url=None, expected_model=None) -> None:
    """One slow/failed warm-up request is not evidence that a restart is needed."""
    for attempt in range(2):
        try:
            if base_url is None:
                probe_vlm()
            else:
                probe_vlm(base_url, expected_model=expected_model)
            return
        except Exception:
            if attempt:
                raise
            update("checking_ocr", "OCR 自检暂未通过，正在重试；保留已加载模型…")
            time.sleep(1)


def bypass_loopback_proxy(environment, system_proxies=None):
    # Windows Python uses either environment proxies or the registry. Adding
    # only NO_PROXY would hide the registry proxies from external requests.
    proxy_schemes = ("http", "https", "all")
    explicit = any(environment.get(f"{scheme}_proxy") or environment.get(f"{scheme.upper()}_PROXY")
                   for scheme in proxy_schemes)
    if system_proxies is not None and not explicit:
        environment["PAPERBRIDGE_USE_WINDOWS_SYSTEM_PROXY"] = "1"
        for scheme in proxy_schemes:
            if system_proxies.get(scheme):
                environment[f"{scheme.upper()}_PROXY"] = system_proxies[scheme]
    existing = ",".join(environment.get(name, "") for name in ("NO_PROXY", "no_proxy"))
    hosts = [host.strip() for host in existing.split(",") if host.strip()]
    exclusions = ",".join(dict.fromkeys([*hosts, "localhost", "127.0.0.1", "::1"]))
    environment["NO_PROXY"] = exclusions
    environment["no_proxy"] = exclusions


def run(args) -> int:
    root = Path(__file__).resolve().parents[1]
    state = Path(args.state_file).resolve()
    lease = Path(args.lease_file).resolve()
    port = args.port
    url = f"http://127.0.0.1:{port}"
    instance = args.instance
    process = None
    lock = None
    model = None
    owns_keepalive = False
    log_file = None
    failed = False
    update = lambda phase, message, **kw: write_state(state, instance, phase, message, **kw)
    parent = ParentProcess(getattr(args, "parent_pid", None))
    job = None
    finished = threading.Event()
    cancelled = threading.Event()
    cleanup_lock = threading.Lock()
    cleaned = False

    def cleanup():
        nonlocal cleaned
        with cleanup_lock:
            if cleaned:
                return
            if job:
                job.close()  # Also kills venv grandchildren and OCR subprocesses.
            if process is not None:
                if os.name != "nt":
                    signal_process_group(process.pid, signal.SIGTERM)
                elif process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    if os.name != "nt":
                        signal_process_group(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                    process.wait(timeout=5)
                if os.name != "nt":
                    signal_process_group(process.pid, signal.SIGKILL)
            if model is not None:
                model.close()
            if owns_keepalive:
                launcher.stop_recorded_process(root, "wsl-keepalive.pid", "sleep 2147483")
            cleaned = True

    def watch_owner():
        # This also runs while model startup/probing is blocking the main thread.
        while not finished.wait(.5):
            if not parent.alive() or not lease_valid(lease, instance):
                cancelled.set()
                try:
                    cleanup()
                    update("stopped", "Zotero 已关闭，OCR 进程已停止")
                except Exception as exc:
                    update("failed", "停止 OCR 失败：" + str(exc))
                finally:
                    os._exit(0)  # Release the launcher lock even during startup.

    try:
        update("checking", "检查本地运行环境…")
        if not lease_valid(lease, instance):
            raise RuntimeError("Zotero 启动请求已失效，请重试")
        requested_mode = getattr(args, "ocr_mode", None) or "official"
        if compatible_service(url, requested_mode, instance, getattr(args, "backend", None) == "cloud"):
            update("ready", "服务已就绪", owned=False, service_url=url)
            return 0
        if getattr(args, "parent_pid", None):
            threading.Thread(target=watch_owner, name="zotero-owner-watch", daemon=True).start()
        lock = acquire_lock(root, args.workspace) if args.workspace else acquire_lock(root)
        port = available_port(port)
        url = f"http://127.0.0.1:{port}"
        if port != args.port:
            update("checking", "原端口被占用，正在使用空闲端口启动…", service_url=url)
        env = os.environ.copy()
        if args.backend == "local" and getattr(args,"runtime_config",None):
            for name in ("PAPERBRIDGE_OCR_VL_BACKEND", "PAPERBRIDGE_OCR_VL_SERVER_URL",
                         "PAPERBRIDGE_OFFICIAL_ACCELERATOR", "PAPERBRIDGE_OFFICIAL_WSL_URL"):
                env.pop(name, None)
        env.update(runtime_environment(getattr(args, "runtime_config", None)))
        if sys.platform == "darwin":
            env["PYTHONNOUSERSITE"] = "1"
        env["PAPERBRIDGE_ZOTERO_OWNER"] = instance
        if requested_mode != "layout":
            env.pop("PAPERBRIDGE_UNIFIED", None)
        if requested_mode == "layout":
            env["PAPERBRIDGE_UNIFIED"] = "1"
            mineru_config = getattr(args, "mineru_config", None)
            if mineru_config:
                env["PAPERBRIDGE_MINERU_CONFIG"] = str(Path(mineru_config).resolve())
            env["PAPERBRIDGE_OCR_MODE"] = "layout"
            env.pop("PAPERBRIDGE_OFFICIAL_ACCELERATOR", None)
            token_file = getattr(args, "cloud_token_file", None)
            if token_file:
                env["PAPERBRIDGE_CLOUD_TOKEN_FILE"] = str(Path(token_file).resolve())
        elif args.backend == "cloud":
            env["PAPERBRIDGE_OFFICIAL_ACCELERATOR"] = "aistudio-vl18"
            token_file = getattr(args, "cloud_token_file", None)
            if token_file:
                env["PAPERBRIDGE_CLOUD_TOKEN_FILE"] = str(Path(token_file).resolve())
        elif env.get("PAPERBRIDGE_OFFICIAL_ACCELERATOR") in {"aistudio-vl16", "aistudio-vl18"}:
            env.pop("PAPERBRIDGE_OFFICIAL_ACCELERATOR", None)
        if requested_mode == "rapidocr":
            env["PAPERBRIDGE_OCR_MODE"] = "rapidocr"
            env["PAPERBRIDGE_OCR_DEVICE"] = "cpu"
            if args.backend != "local":
                raise RuntimeError("RapidOCR 版使用本地 CPU，请在设置中将后端改为 local")
        env["PAPERBRIDGE_WORKSPACE"] = str(Path(args.workspace).resolve() if args.workspace
                                          else Path(env.get("PAPERBRIDGE_WORKSPACE", root / "workspace")).resolve())
        accelerator = None
        if os.name == "nt" and args.backend == "local" and requested_mode == "official":
            choice = root / "scripts" / "vl18-accelerator"
            if choice.is_file():
                accelerator = choice.read_text(encoding="utf-8").strip()
                if accelerator not in {"fastdeploy", "vllm"}:
                    raise ValueError("1.8 加速配置须为 fastdeploy 或 vllm")
        accelerate_vl18 = accelerator is not None
        if args.backend == "wsl" or accelerate_vl18:
            # All frozen runtime directories share this one model ownership lock.
            # Cleanup cannot race the assignment and leave a late model behind.
            with cleanup_lock:
                if cleaned or not lease_valid(lease, instance):
                    raise StartupCancelled("Zotero 已取消启动")
                model = WSLModel(user_unit=f"paperloom-vl18-{accelerator}.service") if accelerate_vl18 else WSLModel()
                owns_keepalive = launcher.ensure_wsl_keepalive(root)
            update("starting_ocr", "正在启动 WSL OCR 服务…")
            update("loading_model", "正在加载 OCR 模型，首次启动可能需要几分钟…")
            base_url = launcher.VLM_URL.removesuffix("/models")
            if accelerate_vl18:
                model_port = 8228 if accelerator == "vllm" else 8218
                base_url = f"http://127.0.0.1:{model_port}/v1"
            model.start(lambda: launcher.is_up(base_url + "/models"))
            update("checking_ocr", "正在检查 OCR 模型实际识别能力…")
            # A failed probe stops this attempt; it must not create restart loops.
            if accelerate_vl18:
                probe_warm_model(update, base_url, "PaddleOCR-VL-1.8-0.9B")
                env["PAPERBRIDGE_OCR_PIPELINE_VERSION"] = "1.8"
            else:
                probe_warm_model(update)
            env.update({
                "PAPERBRIDGE_OFFICIAL_ACCELERATOR": f"{accelerator}-vl18" if accelerate_vl18 else "fastdeploy-vl16",
                "PAPERBRIDGE_OCR_VL_BACKEND": "vllm" if accelerator == "vllm" else "fastdeploy-server",
                "PAPERBRIDGE_OCR_VL_SERVER_URL": base_url,
                "PAPERBRIDGE_OCR_VL_MAX_CONCURRENCY": "8" if accelerate_vl18 else "4",
                "PAPERBRIDGE_OCR_USE_QUEUES": "true",
                "PAPERBRIDGE_OCR_PAGE_BATCH_SIZE": "2",
            })
            env.pop("PAPERBRIDGE_OFFICIAL_WSL_URL", None)
        if not lease_valid(lease, instance):
            raise StartupCancelled("Zotero 已取消启动")
        update("starting_api", "正在启动文档处理服务…")
        log_dir = root / "log"
        log_dir.mkdir(exist_ok=True)
        log_file = (log_dir / "paperloom-zotero.log").open("a", encoding="utf-8")
        with cleanup_lock:
            if cleaned or not lease_valid(lease, instance):
                raise StartupCancelled("Zotero 已取消启动")
            if os.name == "nt":
                job = WindowsJob()
                # Suspend the venv launcher until it belongs to the Job Object.
                options = {"creationflags": subprocess.CREATE_NO_WINDOW | 0x4}
            else:
                options = {"start_new_session": True}
            process = subprocess.Popen(
                [sys.executable, "-X", "utf8", str(root / "app" / "cli.py"), "serve", "--port", str(port)],
                cwd=root, env=env, stdout=log_file, stderr=subprocess.STDOUT, **options,
            )
            if job:
                job.assign(process)
                job.resume(process)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("文档处理服务启动失败，请查看 log/paperloom-zotero.log")
            if not lease_valid(lease, instance):
                raise StartupCancelled("Zotero 已取消启动")
            if compatible_service(url, requested_mode, instance, getattr(args, "backend", None) == "cloud"):
                break
            time.sleep(.5)
        else:
            raise RuntimeError("文档处理服务启动超时，请查看 log/paperloom-zotero.log")
        update("ready", "服务已就绪", owned=True, pid=process.pid, service_url=url)
        while parent.alive() and lease_valid(lease, instance) and process.poll() is None:
            time.sleep(.5)
        update("stopping", "正在释放文档处理服务…")
    except Exception as exc:
        if isinstance(exc, StartupCancelled) or cancelled.is_set():
            cancelled.set()
            update("stopping", "启动已取消，正在释放模型…")
        else:
            failed = True
            update("failed", str(exc))
    finally:
        finished.set()
        try:
            cleanup()
        except Exception as exc:
            failed = True
            update("failed", "停止 OCR 失败：" + str(exc))
        parent.close()
        if log_file:
            log_file.close()
        if lock:
            lock.close()
        if not failed and (process is not None or cancelled.is_set()):
            update("stopped", "服务已停止")
    return 1 if failed else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--lease-file", required=True)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--backend", choices=["wsl", "local", "cloud"], default="wsl" if os.name == "nt" else "local")
    parser.add_argument("--workspace")
    parser.add_argument("--cloud-token-file")
    parser.add_argument("--mineru-config")
    parser.add_argument("--runtime-config", help="Installer runtime descriptor")
    parser.add_argument("--ocr-mode", choices=["official", "rapidocr", "layout"], default="official")
    parser.add_argument("--parent-pid", type=int, help="Owning Zotero main process")
    arguments = parser.parse_args()
    if not 1 <= arguments.port <= 65535:
        parser.error("invalid port")
    system_proxies = urllib.request.getproxies_registry() if os.name == "nt" else None
    bypass_loopback_proxy(os.environ, system_proxies)
    sys.exit(run(arguments))
