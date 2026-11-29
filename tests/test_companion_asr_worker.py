# -*- coding: utf-8 -*-
"""asr_worker / asr_client 协议层测试（不加载真实模型、不 import torch）。

覆盖：
1. worker 的 _handle 对 ping / 未知命令 / 非法 JSON 的响应；
2. worker serve() 通过管道逐行收发（用内存流模拟 stdin/stdout）；
3. client 的 worker_command() 两种态（源码 / 冻结）命令行正确；
4. client 在一个「假工作进程」（本进程 fork 出来的小脚本）上跑 ping/load 往返。
"""
from __future__ import annotations

import io
import json
import os
import sys

import pytest

from pet.companion import asr_worker, asr_client


def test_handle_ping():
    r = asr_worker._handle(json.dumps({"cmd": "ping"}))
    assert r["ok"] is True and r["cmd"] == "ping" and isinstance(r["pid"], int)


def test_handle_unknown_command():
    r = asr_worker._handle(json.dumps({"cmd": "nope"}))
    assert r["ok"] is False and "未知命令" in r["error"]


def test_handle_bad_json():
    r = asr_worker._handle("not json")
    assert r["ok"] is False and "JSON" in r["error"]


def test_handle_transcribe_not_loaded():
    # 未 load 时 transcribe 应报 not_loaded（不触碰 torch）
    r = asr_worker._handle(json.dumps({"cmd": "transcribe", "audio_b64": "", "sr": 16000}))
    assert r["ok"] is False and r.get("kind") == "not_loaded"


def test_serve_roundtrip_in_memory(tmp_path):
    """用两个内存管道喂 serve()：发 ping、发 quit，检查 stdout 行。"""
    reqs = (json.dumps({"cmd": "ping"}) + "\n" + json.dumps({"cmd": "quit"}) + "\n").encode("utf-8")
    in_stream = io.BytesIO(reqs)
    out_path = tmp_path / "out.txt"
    fd = os.open(str(out_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    try:
        rc = asr_worker.serve(in_stream, fd)
    finally:
        os.close(fd)
    assert rc == 0
    lines = [l for l in out_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    # 只应有一条 ping 响应（quit 不产生响应就退出）
    assert len(lines) == 1
    resp = json.loads(lines[0])
    assert resp["ok"] is True and resp["cmd"] == "ping"


def test_worker_command_source(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    cmd = asr_client.worker_command()
    assert cmd[-2:] == ["-m", asr_client.WORKER_MODULE] or cmd[-1] == asr_client.WORKER_MODULE


def test_worker_command_frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    cmd = asr_client.worker_command()
    assert cmd[-1] == asr_client.ASR_WORKER_FLAG


def test_client_ping_against_real_worker():
    """真的拉起 asr_worker 子进程（不 load 模型），验证 ping 往返 + stop。"""
    c = asr_client.AsrClient()
    try:
        r = c.ping()
        assert r.get("ok") is True
        assert isinstance(r.get("pid"), int)
    finally:
        c.stop()
    assert c.alive() is False
