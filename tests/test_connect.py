"""Assistant de connexion : écriture sûre, validation et absence de fuite."""
from __future__ import annotations

import argparse
import os
import stat

import pytest

from meridian.connect import (
    ConnectError,
    collect_values,
    render_env,
    run_connect,
    validate_values,
    write_env_file,
)
from meridian.env import parse_env


def values(**overrides):
    base = {
        "exchange_id": "binance",
        "api_key": "abc123",
        "api_secret": "secret with spaces#and-hash",
        "passphrase": "",
        "sandbox": "true",
        "quote": "USDT",
        "max_order_usd": "25",
        "max_turnover_usd": "100",
    }
    base.update(overrides)
    return base


def test_render_env_roundtrips_and_never_arms(tmp_path):
    text = render_env(values())
    parsed = parse_env(text)
    assert parsed["MERIDIAN_EXCHANGE_API_KEY"] == "abc123"
    assert parsed["MERIDIAN_EXCHANGE_API_SECRET"] == "secret with spaces#and-hash"
    assert parsed["MERIDIAN_LIVE_CONFIRM"] == "NO"
    assert parsed["MERIDIAN_EXCHANGE_SANDBOX"] == "true"
    assert "secret with spaces#and-hash" in text


def test_write_env_file_is_0600_and_backs_up(tmp_path):
    path = tmp_path / ".env.live"
    path.write_text("OLD=1\n", encoding="utf-8")
    backup = write_env_file(str(path), values())
    assert backup is not None and os.path.exists(backup)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(backup).st_mode) == 0o600
    assert "MERIDIAN_EXCHANGE_ID=binance" in path.read_text(encoding="utf-8")


def test_validate_values_rejects_missing_keys_and_bad_caps():
    errors = validate_values(values(api_key="", api_secret=""))
    assert any("clé API" in error for error in errors)
    errors = validate_values(values(max_order_usd="200", max_turnover_usd="100"))
    assert any("dépasser" in error for error in errors)


def test_collect_values_non_interactive_reads_env(monkeypatch):
    monkeypatch.setenv("MERIDIAN_CONNECT_API_KEY", "k")
    monkeypatch.setenv("MERIDIAN_CONNECT_API_SECRET", "s")
    args = argparse.Namespace(
        non_interactive=True,
        exchange="binance",
        mainnet=False,
        quote=None,
        max_order_usd=None,
        max_turnover_usd=None,
    )
    got = collect_values(args)
    assert got["api_key"] == "k"
    assert got["api_secret"] == "s"
    assert got["sandbox"] == "true"


def test_run_connect_skip_test_writes_file(tmp_path, monkeypatch):
    monkeypatch.setenv("MERIDIAN_CONNECT_API_KEY", "k")
    monkeypatch.setenv("MERIDIAN_CONNECT_API_SECRET", "s")
    path = tmp_path / ".env.live"
    args = argparse.Namespace(
        env_file=str(path),
        force=True,
        non_interactive=True,
        exchange="binance",
        mainnet=False,
        quote=None,
        max_order_usd=None,
        max_turnover_usd=None,
        skip_test=True,
    )
    assert run_connect(args) == 0
    assert path.exists()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    parsed = parse_env(path.read_text(encoding="utf-8"))
    assert parsed["MERIDIAN_LIVE_CONFIRM"] == "NO"


def test_run_connect_refuses_without_keys(tmp_path, monkeypatch):
    monkeypatch.delenv("MERIDIAN_CONNECT_API_KEY", raising=False)
    monkeypatch.delenv("MERIDIAN_CONNECT_API_SECRET", raising=False)
    args = argparse.Namespace(
        env_file=str(tmp_path / ".env.live"),
        force=True,
        non_interactive=True,
        exchange="binance",
        mainnet=False,
        quote=None,
        max_order_usd=None,
        max_turnover_usd=None,
        skip_test=True,
    )
    assert run_connect(args) == 2
    assert not (tmp_path / ".env.live").exists()


def test_mainnet_requires_typed_confirmation():
    args = argparse.Namespace(
        non_interactive=False,
        exchange="binance",
        mainnet=True,
        quote=None,
        max_order_usd=None,
        max_turnover_usd=None,
    )
    answers = iter(["NON"])
    with pytest.raises(ConnectError, match="confirmation mainnet"):
        collect_values(args, input_fn=lambda _: next(answers), secret_fn=lambda _: "s")
