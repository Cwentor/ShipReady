"""Shared bootstrap for the Windows and Unix launchers."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator

ROOT = Path(__file__).resolve().parents[1]
# Isolated (-I) subprocesses do not implicitly add the checkout to sys.path.
# Only the launcher-owned checkout is added, never the caller's PYTHONPATH.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
VENV = ROOT / ".venv"
FRONTEND = ROOT / "frontend"
DIST = FRONTEND / "dist"
RUNTIME_PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
DOTENV = ROOT / ".env"
CACHE_DIR = ROOT / ".shipready_deps"
BUILD_CACHE = CACHE_DIR / "workbench-build.json"
INSTALL_CACHE = VENV / ".shipready-python.json"
LOCKFILE = ROOT / "requirements.lock"
CONFIG_NAMES = ("SHIPREADY_PORT", "SHIPREADY_CHROMIUM_EXECUTABLE", "PLAYWRIGHT_BROWSERS_PATH")
WINDOWS = os.name == "nt"
CACHE_SCHEMA = 1


class StartupError(RuntimeError):
    """An actionable launcher error, without spilling configuration values."""


def log(message: str) -> None:
    print(f"[shipready] {message}", flush=True)


def _pins_are_ready() -> bool:
    # Runtime packages are deliberately checked inside .venv, not in system Python.
    from importlib.metadata import version
    from importlib.util import find_spec
    if sys.version_info[:2] != (3, 12):
        return False
    try:
        from packaging.requirements import Requirement
        for line in LOCKFILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            need = Requirement(line)
            if (need.marker is None or need.marker.evaluate()) and not need.specifier.contains(
                version(need.name), prereleases=True,
            ):
                return False
        return all(find_spec(name) for name in ("uvicorn", "fastapi", "playwright", "dotenv"))
    except (ValueError, ImportError, OSError):
        return False


def _local_config() -> dict[str, str]:
    from dotenv import dotenv_values

    values = dotenv_values(DOTENV, encoding="utf-8-sig", verbose=False) if DOTENV.is_file() else {}
    return {key: value for key in CONFIG_NAMES if (value := os.environ.get(key, values.get(key))) is not None}


def _browser_probe() -> int:
    from playwright.sync_api import Error, sync_playwright

    executable = os.environ.get("SHIPREADY_CHROMIUM_EXECUTABLE") or None
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=executable, timeout=12_000, chromium_sandbox=True)
            browser.close()
    except Error as exc:
        if not executable and "Executable doesn't exist at" in str(exc):
            return 3  # installation, not an OS/browser startup failure
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def _serve(port: str, mode: str = "personal", open_browser: bool = True) -> int:
    # The formal executable always selects real auth. The demo never loads
    # the user's dotenv configuration or model credentials.
    if mode not in {"personal", "demo"}:
        raise StartupError("Unsupported workbench mode.")
    if mode == "demo":
        _demo_data_guard()
        cleaned = _demo_env()
        os.environ.clear()
        os.environ.update(cleaned)
        browser = _trusted_windows_demo_browser()
        if browser:
            os.environ["SHIPREADY_CHROMIUM_EXECUTABLE"] = browser
    else:
        from dotenv import load_dotenv
        if DOTENV.is_file():
            load_dotenv(DOTENV, encoding="utf-8-sig", override=False)
    import uvicorn
    host_label="localhost" if mode=="demo" else "127.0.0.1"
    origin=f"http://{host_label}:{port}"
    os.environ["SHIPREADY_V6_MODE"]=mode
    os.environ["SHIPREADY_V6_ORIGIN"]=origin
    config=uvicorn.Config("shipready.api:app",host="127.0.0.1",port=int(port),proxy_headers=False)
    server=uvicorn.Server(config)
    if WINDOWS:
        signal.signal(signal.SIGBREAK,lambda _signum,frame:server.handle_exit(signal.SIGINT,frame))
    if open_browser:
        import threading,time,webbrowser
        def open_when_ready():
            for _ in range(200):
                if server.started:
                    try:webbrowser.open(origin,new=1)
                    except Exception:log("浏览器未自动打开，请使用上面显示的本机入口。")
                    return
                if server.should_exit:return
                time.sleep(.1)
        threading.Thread(target=open_when_ready,daemon=True).start()
    server.run()
    return 0 if server.started else 1


def _runtime(action: str, *args: str) -> list[str]:
    return [str(RUNTIME_PYTHON), "-I", str(ROOT / "scripts" / "launch.py"), action, *args]


def _safe_install_env() -> dict[str, str]:
    # pip, npm and the browser installer do not need a model credential.
    return {key: value for key, value in os.environ.items() if not key.upper().startswith("PYTHON") and key.upper() not in {"OPENAI_API_KEY","SHIPREADY_API_KEY","SHIPREADY_MODEL_API_KEY","SHIPREADY_API_PROVIDER_KEY"} and not (key.upper().startswith("SHIPREADY_") and (key.upper().endswith("_KEY") or key.upper().endswith("_TOKEN")))}


def _trusted_windows_demo_browser() -> str | None:
    """Only a fixed browser vendor path under machine Program Files; no caller path."""
    if not WINDOWS:
        return None
    try:
        import ctypes
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Windows\CurrentVersion", 0,
                winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)) as key:
            roots = []
            for name in ("ProgramFilesDir", "ProgramFilesDir (x86)"):
                try: roots.append(Path(winreg.QueryValueEx(key, name)[0]))
                except (OSError, TypeError): pass
        for root in roots:
            if not root.is_absolute() or str(root).startswith("\\\\") or ctypes.windll.kernel32.GetDriveTypeW(root.anchor) != 3:
                continue
            for relative in (Path("Google/Chrome/Application/chrome.exe"),
                             Path("Microsoft/Edge/Application/msedge.exe")):
                candidate = root / relative
                if candidate.is_file() and not any(_linked(p) for p in (candidate, *candidate.parents)):
                    return str(candidate)
    except (OSError, ValueError, AttributeError):
        pass
    return None

def _demo_env() -> dict[str, str]:
    # Narrow OS-only environment. In particular no personal data path, auth
    # configuration, model credentials, proxy, dotenv or interpreter overrides.
    allowed = {"SYSTEMROOT","WINDIR","SYSTEMDRIVE","COMSPEC","PATHEXT","PATH","TEMP","TMP",
               "USERPROFILE","LOCALAPPDATA","APPDATA","HOMEDRIVE","HOMEPATH","PROGRAMFILES",
               "PROGRAMFILES(X86)","PROGRAMDATA","HOME","USER","LOGNAME","LANG","LC_ALL","DISPLAY",
               "WAYLAND_DISPLAY","XDG_RUNTIME_DIR","DBUS_SESSION_BUS_ADDRESS","XAUTHORITY"}
    env = {k:v for k,v in os.environ.items() if k.upper() in allowed}
    env.update(SHIPREADY_LIVE_ENABLED="0", SHIPREADY_ENABLE_SOL="0",
               SHIPREADY_SOL_AGENT_ENABLED="0", SHIPREADY_QWEN_ENABLED="0",
               SHIPREADY_API_ENABLED="0", SHIPREADY_V6_MODE="demo")
    return env


def _linked(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return path.is_symlink() or bool(getattr(info, "st_file_attributes",0) & getattr(stat,"FILE_ATTRIBUTE_REPARSE_POINT",0x400))


def _demo_data_guard() -> None:
    demo = ROOT / "var" / "shipready-demo"
    personal = ROOT / "var" / "shipready"
    if os.environ.get("SHIPREADY_DATA_DIR"):
        selected = Path(os.environ["SHIPREADY_DATA_DIR"])
        if selected.resolve() == demo.resolve():
            raise StartupError("Demo store conflicts with the configured personal data directory.")
    if _linked(demo.parent) or _linked(demo) or demo.resolve() == personal.resolve():
        raise StartupError("Demo data must be in its own local directory; linked directories are not supported.")
    if demo.exists():
        for folder,dirs,files in os.walk(demo,followlinks=False):
            for name in dirs + files:
                path=Path(folder)/name
                if _linked(path) or (path.is_file() and path.stat().st_nlink > 1):
                    raise StartupError("Demo data contains a linked entry; use a fresh isolated candidate.")


_IDENTITY = ("import json,sys,ssl,sqlite3,venv,ensurepip;"
             "print(json.dumps(dict(version=list(sys.version_info[:2]),"
             "prefix=sys.prefix,base=sys.base_prefix,executable=sys.executable)))")


def _runtime_valid(env=None) -> bool:
    # Reject a borrowed, relocated, broken or system-site-packages environment.
    # The POSIX venv binary may be its standard interpreter symlink; Windows
    # candidate-owned Scripts/python.exe must be an ordinary file.
    try:
        if _linked(VENV) or _linked(RUNTIME_PYTHON.parent) or (WINDOWS and _linked(RUNTIME_PYTHON)):
            return False
        cfg = VENV / "pyvenv.cfg"
        if _linked(cfg) or not RUNTIME_PYTHON.is_file() or not cfg.is_file():
            return False
        settings = {}
        for line in cfg.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k,v=line.split("=",1);settings[k.strip().lower()]=v.strip()
        if settings.get("include-system-site-packages","").lower()!="false":
            return False
        # CPython 3.12 venv records the creation command and absolute target.
        # A copied/moved venv is not accepted merely because its interpreter
        # can adapt sys.prefix to a different location.
        creation=settings.get("command","")
        target=str(VENV.absolute())
        if not os.path.normcase(creation).endswith(" "+os.path.normcase(target)):
            return False
        home = Path(settings.get("home",""))
        if not home.is_absolute() or not home.is_dir():
            return False
        check = subprocess.run([str(RUNTIME_PYTHON),"-I","-c",_IDENTITY],
            cwd=ROOT,env=_safe_install_env() if env is None else env,capture_output=True,text=True,
            timeout=15,check=False)
        if check.returncode:return False
        identity=json.loads(check.stdout)
        return (identity.get("version")==[3,12] and Path(identity["prefix"]).absolute()==VENV.absolute()
                and Path(identity["base"]).absolute()!=VENV.absolute()
                and Path(identity["executable"]).absolute()==RUNTIME_PYTHON.absolute())
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
        return False


def _require_runtime(env=None) -> None:
    if not _runtime_valid(env):
        raise StartupError("The candidate .venv is missing, moved, linked or cannot run isolated Python 3.12. "
                           "Move only this candidate's .venv aside (do not delete user data), then run Prepare-ShipReady.cmd.")


def _install_stamp() -> dict:
    return {"schema":CACHE_SCHEMA,"lock":_digest(LOCKFILE),
            "candidate":str(ROOT.absolute()),"venv_config":_digest(VENV/"pyvenv.cfg")}


def _check_pins(env=None) -> bool:
    return subprocess.run(_runtime("--internal-check-pins"),cwd=ROOT,env=_safe_install_env() if env is None else env,
                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=60,check=False).returncode==0


def _run(command: list[str], phase: str, *, cwd: Path = ROOT, env: dict[str, str] | None = None) -> None:
    try:
        completed = subprocess.run(command, cwd=cwd, env=_safe_install_env() if env is None else env, check=False)
    except OSError as exc:
        raise StartupError(f"{phase} could not start ({exc.strerror or exc}).") from None
    if completed.returncode:
        raise StartupError(f"{phase} failed (exit {completed.returncode}); see the output above.")


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _contents_digest(paths: list[Path]) -> str:
    inventory = {path.relative_to(ROOT).as_posix(): _digest(path) for path in paths}
    return hashlib.sha256(json.dumps(inventory, sort_keys=True).encode("utf-8")).hexdigest()


def _cache(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _record(path: Path, value: dict) -> None:
    # A failed check must never be interpreted as a successful cached preparation.
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as staging:
        pending = Path(staging.name)
        try:
            json.dump(value, staging, sort_keys=True)
        except BaseException:
            staging.close()
            pending.unlink(missing_ok=True)
            raise
    try:
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


@contextlib.contextmanager
def _setup_lock() -> Iterator[None]:
    if _linked(CACHE_DIR) or _linked(CACHE_DIR / "launch.lock"):
        raise StartupError("Linked launcher cache is not supported.")
    CACHE_DIR.mkdir(exist_ok=True)
    with (CACHE_DIR / "launch.lock").open("a+b") as owner:
        if WINDOWS:
            import msvcrt

            # Lock a fixed byte, including when opening an empty previous lock file.
            owner.seek(0)
            try:
                msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise StartupError("Another ShipReady window is preparing this copy. Wait for it to finish.") from None
            try:
                yield
            finally:
                owner.seek(0)
                msvcrt.locking(owner.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(owner.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise StartupError("Another ShipReady window is preparing this copy. Wait for it to finish.") from None
            yield


def _python_ready(force: bool) -> None:
    if sys.version_info[:2] != (3, 12):
        raise StartupError("Python 3.12 is required; set SHIPREADY_PYTHON to its executable if needed.")
    if _linked(VENV) or (VENV.exists() and not VENV.is_dir()):
        raise StartupError("The existing .venv is not a local directory; use a separate candidate directory.")
    if not RUNTIME_PYTHON.is_file():
        if VENV.exists() and any(VENV.iterdir()):
            raise StartupError("The existing .venv is incomplete; move it aside before retrying.")
        log("Creating the local Python environment.")
        _run([sys.executable, "-I", "-m", "venv", str(VENV)], "Python environment creation")
    _require_runtime()
    if _linked(INSTALL_CACHE):
        raise StartupError("Linked launcher preparation stamp is not supported.")
    stamp = _install_stamp()
    pins = _runtime("--internal-check-pins")
    if not force and _cache(INSTALL_CACHE) == stamp and _check_pins():
        log("Python dependencies ready (cached).")
        return
    INSTALL_CACHE.unlink(missing_ok=True)
    log("Installing Python dependencies from requirements.lock.")
    command = [str(RUNTIME_PYTHON), "-I", "-m", "pip", "install", "--disable-pip-version-check", "-r", str(LOCKFILE)]
    if force:
        command.append("--force-reinstall")
    _run(command, "Python dependency installation")
    _run(pins, "Locked Python dependency verification")
    _record(INSTALL_CACHE, stamp)


def _prepare_browser(config: dict[str, str]) -> None:
    env = _safe_install_env()
    env.update(config)
    explicit = config.get("SHIPREADY_CHROMIUM_EXECUTABLE")
    if explicit and (not Path(explicit).is_absolute() or not Path(explicit).is_file()):
        raise StartupError("SHIPREADY_CHROMIUM_EXECUTABLE must refer to an existing absolute executable path.")
    probe = _runtime("--internal-browser-probe")
    outcome = subprocess.run(probe, env=env, check=False).returncode
    if outcome == 0:
        log("Chromium ready (configured executable)." if explicit else "Chromium ready (cached).")
        return
    if outcome != 3 or explicit:
        raise StartupError("Chromium could not start. Check the browser path or its operating-system dependencies.")
    log("Installing Playwright Chromium.")
    _run([str(RUNTIME_PYTHON), "-I", "-m", "playwright", "install", "chromium"], "Chromium installation", env=env)
    _run(probe, "Chromium startup verification", env=env)
    log("Chromium ready.")


def _tree(directory: Path) -> list[Path]:
    return sorted(path for path in directory.rglob("*") if path.is_file())


def _frontend_inputs() -> tuple[list[Path],dict]:
    lock_inputs = [FRONTEND / filename for filename in ("package.json", "package-lock.json")]
    build_inputs = lock_inputs + [FRONTEND / filename for filename in ("index.html", "tsconfig.json", "vite.config.ts")]
    for directory in (FRONTEND / "src", FRONTEND / "public", ROOT / "examples" / "offline-project"):
        build_inputs.extend(_tree(directory))
    return lock_inputs, {"schema": CACHE_SCHEMA, "inputs": _contents_digest(build_inputs)}


def _frontend_ready(expected: dict | None = None) -> bool:
    if not (DIST/"index.html").is_file() or _linked(DIST) or _linked(BUILD_CACHE):
        return False
    try:
        _, expected = _frontend_inputs() if expected is None else ([],expected)
        prior = _cache(BUILD_CACHE)
        return (prior.get("schema")==expected["schema"] and prior.get("inputs")==expected["inputs"]
                and prior.get("outputs")==_contents_digest(_tree(DIST)))
    except (OSError,ValueError):
        return False


def _prepare_frontend(force: bool) -> None:
    lock_inputs,expected = _frontend_inputs()
    index = DIST / "index.html"
    if _linked(DIST) or _linked(BUILD_CACHE):
        raise StartupError("Linked frontend build or cache is not supported.")
    if not force and _frontend_ready(expected):
        log("Workbench build ready (cached).")
        return
    npm = shutil.which("npm.cmd" if WINDOWS else "npm")
    node = shutil.which("node")
    if npm is None or node is None:
        raise StartupError("Node.js 22.12 or newer and npm are required to build the workbench.")
    node_version = subprocess.check_output([node, "-p", "process.versions.node"], text=True).strip()
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", node_version)
    if not match or tuple(map(int, match.groups())) < (22, 12, 0):
        raise StartupError("Node.js 22.12 or newer is required to build the workbench.")
    npm_cache = FRONTEND / "node_modules" / ".shipready-npm.json"
    node_stamp = {"schema": CACHE_SCHEMA, "lock": _contents_digest(lock_inputs), "node": node_version}
    node_modules_ready = (FRONTEND / "node_modules" / "vite" / "bin" / "vite.js").is_file() and (
        FRONTEND / "node_modules" / "vue-tsc" / "bin" / "vue-tsc.js"
    ).is_file()
    if force or not node_modules_ready or _cache(npm_cache) != node_stamp:
        npm_cache.unlink(missing_ok=True)
        log("Installing workbench dependencies from package-lock.json.")
        _run([npm, "ci", "--no-audit", "--no-fund"], "Workbench dependency installation", cwd=FRONTEND)
        _record(npm_cache, node_stamp)
    BUILD_CACHE.unlink(missing_ok=True)
    log("Building the workbench.")
    _run([npm, "run", "build"], "Workbench build", cwd=FRONTEND)
    if not index.is_file():
        raise StartupError("The workbench build did not produce frontend/dist/index.html.")
    _record(BUILD_CACHE, {**expected, "outputs": _contents_digest(_tree(DIST))})
    log("Workbench build ready.")


def _port(value: str) -> str:
    if re.fullmatch(r"[1-9][0-9]{0,4}", value) is None or int(value) > 65535:
        raise StartupError("Invalid port; use an integer from 1 to 65535.")
    return value


def _wait_on_windows(command: list[str], env: dict[str,str] | None = None) -> int:
    old_break_handler = signal.getsignal(signal.SIGBREAK)

    def interrupted(_signum: int | None, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGBREAK, interrupted)
    try:
        with subprocess.Popen(command, cwd=ROOT,env=env) as server:
            try:
                return server.wait()
            except KeyboardInterrupt:
                # The console signal reaches this child too. Only stop OUR child if it doesn't exit.
                try:
                    return server.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    server.terminate()
                    return server.wait(timeout=8)
    finally:
        signal.signal(signal.SIGBREAK, old_break_handler)


def main() -> int:
    os.chdir(ROOT)
    if sys.argv[1:] == ["--internal-check-pins"]:
        return 0 if _pins_are_ready() else 1
    if sys.argv[1:] == ["--internal-config"]:
        print(json.dumps(_local_config()))
        return 0
    if sys.argv[1:] == ["--internal-browser-probe"]:
        return _browser_probe()
    if len(sys.argv) in (3,5) and sys.argv[1] == "--internal-serve":
        try:
            return _serve(_port(sys.argv[2]),sys.argv[3] if len(sys.argv)==5 else "personal",sys.argv[4]!="no-open" if len(sys.argv)==5 else True)
        except KeyboardInterrupt:
            return 130

    parser = argparse.ArgumentParser(description="Prepare and start the loopback-only ShipReady workbench.")
    parser.add_argument("--setup-only", action="store_true", help="Prepare and verify dependencies without starting a server.")
    parser.add_argument("--rebuild", action="store_true", help="Refresh locked Python/Node dependencies and rebuild the workbench.")
    parser.add_argument("--port", help="Loopback port (default: personal 7860, isolated demo 7861).")
    parser.add_argument("--demo",action="store_true",help="Start the isolated offline demonstration (requires prepared package).")
    parser.add_argument("--no-open",action="store_true",help="Do not open the default browser automatically.")
    args = parser.parse_args()

    try:
        if args.port is not None:
            _port(args.port)
        if args.demo and (args.setup_only or args.rebuild):
            raise StartupError("Offline demo cannot prepare or rebuild. Run Prepare-ShipReady.cmd separately.")
        with _setup_lock():
            if args.demo:
                # No installation, probe, dotenv read or personal data access.
                _demo_data_guard()
                _require_runtime(env=_demo_env())
                if (_linked(INSTALL_CACHE) or _cache(INSTALL_CACHE)!=_install_stamp()
                    or not _check_pins(env=_demo_env()) or not _frontend_ready()):
                    raise StartupError("Offline demo requires verified preparation. Run Prepare-ShipReady.cmd while online, then reopen demo.")
                port=_port(args.port or "7861")
            else:
                _python_ready(args.rebuild)
                config=json.loads(subprocess.check_output(_runtime("--internal-config"),text=True,env=_safe_install_env()))
                port=_port(args.port or config.get("SHIPREADY_PORT","7860"))
                _prepare_browser(config)
                _prepare_frontend(args.rebuild)
        if args.setup_only:
            log("Setup complete. No server was started.")
            return 0
        host_label="localhost" if args.demo else "127.0.0.1"
        log(f"Starting ShipReady at http://{host_label}:{port} ({'演示' if args.demo else '个人'}; Ctrl+C to stop).")
        command = _runtime("--internal-serve",port,"demo" if args.demo else "personal","no-open" if args.no_open else "open")
        if WINDOWS:
            return _wait_on_windows(command,env=_demo_env() if args.demo else None)
        if args.demo:
            os.execve(command[0],command,_demo_env())
        else:
            os.execv(command[0], command)
        return 0
    except KeyboardInterrupt:
        log("Stopped.")
        return 130
    except (StartupError, OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"[shipready] Startup stopped: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
