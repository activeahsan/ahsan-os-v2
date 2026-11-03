"""Only synthetic sleeping processes; no service or provider calls."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.skipif(os.name!='nt',reason='Windows console suppression')
def test_postgres_control_runs_without_a_console(tmp_path,monkeypatch):
    import importlib.util
    from types import SimpleNamespace
    path=Path(__file__).resolve().parents[2]/'deploy/windows/host.py'
    spec=importlib.util.spec_from_file_location('desktop_windowless_host',path)
    host=importlib.util.module_from_spec(spec);spec.loader.exec_module(host)
    calls=[]
    def run(args,**kwargs):calls.append(kwargs);return SimpleNamespace(returncode=0)
    monkeypatch.setattr(host.subprocess,'run',run)
    manifest={'postgres_data':str(tmp_path/'postgres-data'),'postgres_bin':str(tmp_path/'bin'),'postgres_port':12345}
    for operation in ('status','start','stop'):assert host.pg_control(manifest,tmp_path,operation)==0
    assert len(calls)==3
    assert all(c['creationflags']==subprocess.CREATE_NO_WINDOW for c in calls)


@pytest.mark.skipif(os.name!='nt',reason='Windows job lifetime contract')
def test_controller_crash_terminates_its_children():
    scripts=Path(__file__).resolve().parents[2]/'deploy/windows'
    code=('import sys,subprocess,time;sys.path.insert(0,'+repr(str(scripts))+');'
          'from process_lifetime import bind_controller;bind_controller();'
          'p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(120)"],'
          'stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);'
          'print(p.pid,flush=True);time.sleep(120)')
    parent=subprocess.Popen([sys.executable,'-c',code],stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=None
    try:
        pid=int(parent.stdout.readline().strip())
        handle=kernel.OpenProcess(0x100000,False,pid) # SYNCHRONIZE only
        assert handle
        parent.terminate();parent.wait(timeout=10)
        assert kernel.WaitForSingleObject(handle,5000)==0
    finally:
        if parent.poll() is None:parent.kill();parent.wait(timeout=10)
        if handle:kernel.CloseHandle(handle)
        parent.stdout.close()
