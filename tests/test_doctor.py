"""Diagnostic live : fichiers, permissions, clés et intentions."""
from __future__ import annotations

import argparse
import json
import os
import stat

import meridian.doctor as doctor
import meridian.live_trade as live_trade


def args(env_file, online=False):
    return argparse.Namespace(env_file=str(env_file), online=online, json=True)


def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(live_trade, "LIVE_STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(live_trade, "LIVE_JOURNAL_PATH", str(tmp_path / "journal.jsonl"))


def test_doctor_missing_env_is_fail(monkeypatch, tmp_path, capsys):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(doctor, "load_env", lambda *a, **k: {})
    code = doctor.run(args(tmp_path / "absent.env"))
    payload = json.loads(capsys.readouterr().out)
    assert code == 2
    assert payload["status"] == "FAIL"
    assert any(c["name"] == "fichier .env" and c["status"] == "FAIL" for c in payload["checks"])


def test_doctor_detects_insecure_permissions(monkeypatch, tmp_path, capsys):
    _isolate(monkeypatch, tmp_path)
    path = tmp_path / ".env.live"
    path.write_text(
        "MERIDIAN_EXCHANGE_ID=binance\n"
        "MERIDIAN_EXCHANGE_API_KEY=key\n"
        "MERIDIAN_EXCHANGE_API_SECRET=secret\n",
        encoding="utf-8",
    )
    os.chmod(path, 0o644)
    monkeypatch.setattr(doctor, "load_env", lambda *a, **k: {})
    monkeypatch.setattr(doctor, "_is_gitignored", lambda path: True)
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setenv("MERIDIAN_EXCHANGE_API_KEY", "key")
    monkeypatch.setenv("MERIDIAN_EXCHANGE_API_SECRET", "secret")
    code = doctor.run(args(path))
    payload = json.loads(capsys.readouterr().out)
    assert code == 2
    assert any(
        c["name"] == "permissions" and c["status"] == "FAIL"
        for c in payload["checks"]
    )


def test_doctor_valid_env_has_no_fail(monkeypatch, tmp_path, capsys):
    _isolate(monkeypatch, tmp_path)
    path = tmp_path / ".env.live"
    path.write_text(
        "MERIDIAN_EXCHANGE_ID=binance\n"
        "MERIDIAN_EXCHANGE_API_KEY=key\n"
        "MERIDIAN_EXCHANGE_API_SECRET=secret\n"
        "MERIDIAN_EXCHANGE_SANDBOX=true\n"
        "MERIDIAN_MAX_ORDER_USD=25\n"
        "MERIDIAN_MAX_DAILY_TURNOVER_USD=100\n",
        encoding="utf-8",
    )
    os.chmod(path, 0o600)
    monkeypatch.setattr(doctor, "load_env", lambda *a, **k: {})
    monkeypatch.setattr(doctor, "_is_gitignored", lambda path: True)
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setenv("MERIDIAN_EXCHANGE_ID", "binance")
    monkeypatch.setenv("MERIDIAN_EXCHANGE_API_KEY", "key")
    monkeypatch.setenv("MERIDIAN_EXCHANGE_API_SECRET", "secret")
    monkeypatch.setenv("MERIDIAN_EXCHANGE_SANDBOX", "true")
    monkeypatch.setenv("MERIDIAN_MAX_ORDER_USD", "25")
    monkeypatch.setenv("MERIDIAN_MAX_DAILY_TURNOVER_USD", "100")
    monkeypatch.delenv("MERIDIAN_LIVE_CONFIRM", raising=False)
    code = doctor.run(args(path))
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["status"] in {"OK", "WARN"}
    assert not any(c["status"] == "FAIL" for c in payload["checks"])
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
