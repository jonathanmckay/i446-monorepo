#!/usr/bin/env python3
"""Regression (2026-12-26 19:14, 6jGjVHmgpQWPFxMc): "web POST /api/where -> 500".

Two phone beacons landed in the same second. lib/where.record wrote its report
through one shared temp name (imago-c.tmp), so the first request's os.replace
moved the file away and the second's raised

    FileNotFoundError: '.../where/imago-c.tmp' -> '.../where/imago-c.json'

which the route let through as a 500. The interleaving is replayed here in one
thread: the first os.replace is held until a second beacon has run start to
finish. Nothing leaves tmp_path."""
import importlib.util
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "lib"))
import where  # noqa: E402

_SPEC = importlib.util.spec_from_file_location("dtd_where_race", Path(__file__).parent / "dtd.py")
dtd = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(dtd)


def _beacon(client, tz):
    # Through the Funnel the gate has already named the device (FunnelGate).
    return client.post("/api/where", json={"tz": tz},
                       environ_base={"REMOTE_ADDR": "127.0.0.1", "dtd.funnel_device": "imago-c"})


def test_overlapping_beacons_both_answer_200(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "where", where)
    monkeypatch.setattr(where, "WHERE_DIR", tmp_path / "where")
    client = dtd.app.test_client()
    real_replace = os.replace
    inner = []

    def replace_after_a_second_beacon(src, dst):
        if not inner:  # first writer is paused between write and replace
            inner.append(None)
            inner[0] = _beacon(client, "Asia/Tokyo")
        return real_replace(src, dst)
    monkeypatch.setattr(where.os, "replace", replace_after_a_second_beacon)

    outer = _beacon(client, "America/Los_Angeles")

    assert inner and inner[0].status_code == 200
    assert outer.status_code == 200, outer.get_data(as_text=True)
    assert outer.get_json() == {"ok": True, "device": "imago-c"}
    rep = json.loads((tmp_path / "where" / "imago-c.json").read_text())
    assert rep["tz"] in ("America/Los_Angeles", "Asia/Tokyo")
    assert sorted(p.name for p in (tmp_path / "where").iterdir()) == ["imago-c.json"], \
        "no temp file left behind for Syncthing to carry"
