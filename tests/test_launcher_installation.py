"""Launcher bootstrap and demo isolation; no actual dependency downloads."""
from __future__ import annotations
from pathlib import Path
import contextlib
import json
import os
import subprocess
import sys

import pytest
from scripts import launch


def layout(tmp_path,monkeypatch):
    root=tmp_path/"候选 工作台"
    root.mkdir()
    venv=root/".venv"
    py=venv/("Scripts/python.exe" if os.name=="nt" else "bin/python")
    for name,value in {"ROOT":root,"VENV":venv,"RUNTIME_PYTHON":py,"INSTALL_CACHE":venv/".shipready-python.json",
        "CACHE_DIR":root/".shipready_deps","BUILD_CACHE":root/".shipready_deps/workbench-build.json",
        "FRONTEND":root/"frontend","DIST":root/"frontend/dist","LOCKFILE":root/"requirements.lock",
        "DOTENV":root/".env"}.items():monkeypatch.setattr(launch,name,value)
    launch.LOCKFILE.write_text("pinned",encoding="ascii")
    return root


def test_real_local_runtime_identity(tmp_path,monkeypatch):
    root=layout(tmp_path,monkeypatch)
    # Actually create a new standard-library 3.12 venv without pip/download.
    assert sys.version_info[:2]==(3,12)
    subprocess.run([sys._base_executable,"-I","-m","venv","--without-pip",str(launch.VENV)],check=True)
    assert launch._runtime_valid()
    cfg=launch.VENV/"pyvenv.cfg"
    original=cfg.read_bytes()
    cfg.write_bytes(original.replace(b"include-system-site-packages = false",b"include-system-site-packages = true"))
    assert not launch._runtime_valid()
    cfg.write_bytes(original.replace(str(launch.VENV).encode("utf-8"),str(tmp_path/"foreign").encode("utf-8")))
    assert not launch._runtime_valid()
    cfg.write_bytes(original)
    monkeypatch.setattr(launch,"RUNTIME_PYTHON",Path(sys.executable))
    assert not launch._runtime_valid()


def test_demo_never_prepares_or_reads_personal_configuration(tmp_path,monkeypatch):
    root=layout(tmp_path,monkeypatch)
    home=tmp_path/"personal";home.mkdir();sentinel=home/"history";sentinel.write_bytes(b"personal")
    launch.DOTENV.write_text("SHIPREADY_DATA_DIR="+str(home)+"\nSHIPREADY_API_KEY=synthetic-private\n",encoding="utf-8")
    for name,val in {"SHIPREADY_DATA_DIR":str(home),"SHIPREADY_ENABLE_SOL":"1","SHIPREADY_API_PROVIDER_KEY":"discard",
        "OPENAI_API_KEY":"discard","CODEX_HOME":"discard","PYTHONPATH":"discard","HTTPS_PROXY":"discard",
        "SHIPREADY_V6_MODE":"legacy","SHIPREADY_CHROMIUM_EXECUTABLE":"discard"}.items():
        monkeypatch.setenv(name,val)
    monkeypatch.setattr(launch,"_setup_lock",contextlib.nullcontext)
    calls=[]
    def fail(*args,**kw):pytest.fail("demo tried to prepare or inspect personal config")
    for name in ("_python_ready","_prepare_frontend","_prepare_browser","_local_config","_run"):
        monkeypatch.setattr(launch,name,fail)
    def valid(env=None):
        assert env and env["SHIPREADY_ENABLE_SOL"]=="0"
        assert not any(k in env for k in ("SHIPREADY_DATA_DIR","OPENAI_API_KEY","CODEX_HOME","PYTHONPATH","HTTPS_PROXY","SHIPREADY_CHROMIUM_EXECUTABLE","SHIPREADY_API_PROVIDER_KEY"))
        return True
    monkeypatch.setattr(launch,"_runtime_valid",valid)
    monkeypatch.setattr(launch,"_check_pins",valid)
    monkeypatch.setattr(launch,"_frontend_ready",lambda:True)
    stamp={"schema":launch.CACHE_SCHEMA,"lock":launch._digest(launch.LOCKFILE),"candidate":str(root),"venv_config":"fixture"}
    monkeypatch.setattr(launch,"_install_stamp",lambda:stamp)
    monkeypatch.setattr(launch,"_cache",lambda path:stamp)
    monkeypatch.setattr(launch,"WINDOWS",True)
    def wait(command,env):
        valid(env)
        assert env["SHIPREADY_V6_MODE"]=="demo"
        assert command[-4:]==["--internal-serve","7861","demo","no-open"]
        assert command[0]==str(launch.RUNTIME_PYTHON) and command[1]=="-I"
        calls.append(command);return 0
    monkeypatch.setattr(launch,"_wait_on_windows",wait)
    monkeypatch.setattr(sys,"argv",["launch.py","--demo","--no-open"])
    assert launch.main()==0 and len(calls)==1 and sentinel.read_bytes()==b"personal"
    # Invalid stamp/flags never reach serve nor the one-time setup functions.
    monkeypatch.setattr(launch,"_cache",lambda path:{})
    assert launch.main()==1 and len(calls)==1
    monkeypatch.setattr(sys,"argv",["launch.py","--demo","--setup-only"])
    assert launch.main()==1 and len(calls)==1


def test_demo_rejects_conflicting_or_linked_data(tmp_path,monkeypatch):
    root=layout(tmp_path,monkeypatch)
    demo=root/"var/shipready-demo";demo.mkdir(parents=True)
    monkeypatch.setenv("SHIPREADY_DATA_DIR",str(demo))
    with pytest.raises(launch.StartupError,match="conflicts"):
        launch._demo_data_guard()
    monkeypatch.delenv("SHIPREADY_DATA_DIR")
    original=root/"personal";original.write_bytes(b"do not change")
    os.link(original,demo/"linked")
    with pytest.raises(launch.StartupError,match="linked"):
        launch._demo_data_guard()
    assert original.read_bytes()==b"do not change"


def test_demo_rejects_missing_or_modified_frontend(tmp_path,monkeypatch):
    root=layout(tmp_path,monkeypatch)
    for name in ("package.json","package-lock.json","index.html","tsconfig.json","vite.config.ts","src/main.ts","dist/index.html","dist/assets/app.js"):
        file=launch.FRONTEND/name;file.parent.mkdir(parents=True,exist_ok=True);file.write_bytes(name.encode())
    assert not launch._frontend_ready()
    _,expected=launch._frontend_inputs()
    launch.CACHE_DIR.mkdir()
    launch._record(launch.BUILD_CACHE,{**expected,"outputs":launch._contents_digest(launch._tree(launch.DIST))})
    assert launch._frontend_ready()
    (launch.DIST/"assets/app.js").write_bytes(b"modified")
    assert not launch._frontend_ready()


def test_missing_venv_actionable_without_install(tmp_path,monkeypatch):
    layout(tmp_path,monkeypatch)
    monkeypatch.setattr(launch,"_run",lambda *a,**kw:pytest.fail("preparation must be explicit in demo"))
    with pytest.raises(launch.StartupError,match="Prepare-ShipReady.cmd"):
        launch._require_runtime()

def test_dangling_reparse_attribute_not_hidden_by_exists(tmp_path,monkeypatch):
    from types import SimpleNamespace
    p=tmp_path/"missing-junction"
    monkeypatch.setattr(Path,"lstat",lambda self:SimpleNamespace(st_file_attributes=0x400))
    monkeypatch.setattr(Path,"is_symlink",lambda self:False)
    assert launch._linked(p)
