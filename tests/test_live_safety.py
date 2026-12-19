"""Garde-fous live : idempotence, journal, rerun et réparation d'état."""
from __future__ import annotations

import pytest

import meridian.live_trade as live_trade
import meridian.reconcile as reconcile
from meridian.exchange import AccountSnapshot, Balance, ExchangeError
from meridian.live_trade import (
    LiveState,
    LiveTradingError,
    SignalSnapshot,
    make_client_order_id,
    pending_intents,
    preflight_execution,
    run_trade,
)


def make_account(*, cash: float = 100_000.0, prices=None) -> AccountSnapshot:
    prices = prices or {}
    return AccountSnapshot(
        exchange_id="binance",
        sandbox=True,
        quote="USDT",
        balances={"USDT": Balance("USDT", cash, cash)},
        prices={"USDT": 1.0, **prices},
        equity=cash,
    )


def signal(cfg, bar: str = "2026-11-20") -> SignalSnapshot:
    targets = {asset: 0.0 for asset in cfg["universe"]}
    targets["BTCUSDT"] = 0.20
    return SignalSnapshot(
        last_bar=bar,
        regime="TREND_UP",
        targets=targets,
        reasons={"BTCUSDT": "test"},
        stale_days=0,
        source="cache",
        quality={},
    )


class FakeExchange:
    def __init__(self, account: AccountSnapshot, found_order=None):
        self.account = account
        self.found_order = found_order
        self.orders = []
        self.open_orders = []
        self.closed = False

    def fetch_account(self, assets):
        return self.account

    def create_order(
        self,
        asset,
        side,
        qty,
        order_type="market",
        price=None,
        params=None,
        client_order_id=None,
    ):
        self.orders.append(
            {
                "asset": asset,
                "side": side,
                "qty": qty,
                "client_order_id": client_order_id,
            }
        )
        return {"id": f"fake-{len(self.orders)}"}

    def min_notional(self, asset, price):
        return 0.0

    def fetch_open_orders(self, assets):
        return self.open_orders

    def fetch_order_by_client_id(self, asset, client_order_id):
        if self.found_order is not None:
            return self.found_order
        raise ExchangeError("introuvable")

    def close(self):
        self.closed = True


def _env(monkeypatch, cfg, tmp_path, fake, sig):
    monkeypatch.setenv("MERIDIAN_EXCHANGE_API_KEY", "key")
    monkeypatch.setenv("MERIDIAN_EXCHANGE_API_SECRET", "secret")
    monkeypatch.setenv("MERIDIAN_EXCHANGE_SANDBOX", "true")
    monkeypatch.setenv("MERIDIAN_LIVE_CONFIRM", "YES")
    monkeypatch.setattr(live_trade, "make_exchange", lambda settings: fake)
    monkeypatch.setattr(live_trade, "latest_signal", lambda cfg, refresh=True: sig)
    monkeypatch.setattr(live_trade, "LIVE_DIR", str(tmp_path))
    monkeypatch.setattr(live_trade, "LIVE_STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(live_trade, "LIVE_PLAN_PATH", str(tmp_path / "plan.json"))
    monkeypatch.setattr(live_trade, "LIVE_JOURNAL_PATH", str(tmp_path / "journal.jsonl"))
    monkeypatch.setattr(reconcile, "LIVE_STATE_PATH", str(tmp_path / "state.json"))
    return tmp_path / "journal.jsonl"


def test_client_order_id_is_stable_and_exchange_safe():
    first = make_client_order_id("2026-11-20", "BTCUSDT", "BUY")
    second = make_client_order_id("2026-11-20", "BTCUSDT", "BUY")
    other = make_client_order_id("2026-11-21", "BTCUSDT", "BUY")
    assert first == second
    assert first != other
    assert first.startswith("MRD-")
    assert len(first) <= 36
    assert all(ch.isalnum() or ch in "-_" for ch in first)


def test_pending_intents_resolved_by_sent_or_failed(monkeypatch, tmp_path):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(live_trade, "LIVE_JOURNAL_PATH", str(path))
    live_trade.journal_event(
        "intent",
        client_order_id="MRD-1",
        bar="2026-11-20",
        order={"asset": "BTCUSDT", "notional": 10.0},
    )
    assert len(pending_intents()) == 1
    live_trade.journal_event("sent", client_order_id="MRD-1", order_id="42")
    assert pending_intents() == []

    live_trade.journal_event(
        "intent",
        client_order_id="MRD-2",
        bar="2026-11-20",
        order={"asset": "ETHUSDT", "notional": 10.0},
    )
    live_trade.journal_event("failed", client_order_id="MRD-2", error="refus")
    assert pending_intents() == []


def test_preflight_blocks_unresolved_intent(monkeypatch, tmp_path, cfg):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(live_trade, "LIVE_JOURNAL_PATH", str(path))
    live_trade.journal_event(
        "intent",
        client_order_id="MRD-X",
        bar="2026-11-20",
        order={"asset": "BTCUSDT", "notional": 10.0},
    )
    fake = FakeExchange(make_account())
    with pytest.raises(LiveTradingError, match="intentions non résolues"):
        preflight_execution(fake, LiveState(), signal(cfg), cfg["universe"])


def test_preflight_blocks_already_executed_bar(monkeypatch, tmp_path, cfg):
    monkeypatch.setattr(live_trade, "LIVE_JOURNAL_PATH", str(tmp_path / "journal.jsonl"))
    fake = FakeExchange(make_account())
    state = LiveState(last_bar="2026-11-20", last_run="2026-11-20T00:35:00+00:00")
    with pytest.raises(LiveTradingError, match="déjà été exécutée"):
        preflight_execution(fake, state, signal(cfg), cfg["universe"])


def test_preflight_recovers_order_and_blocks_unrepaired_state(
    monkeypatch, tmp_path, cfg
):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(live_trade, "LIVE_JOURNAL_PATH", str(path))
    live_trade.journal_event(
        "intent",
        client_order_id="MRD-Y",
        bar="2026-11-20",
        order={"asset": "BTCUSDT", "notional": 10.0},
    )
    fake = FakeExchange(make_account(), found_order={"id": "order-42"})
    state = LiveState(last_bar="2026-11-19")
    with pytest.raises(LiveTradingError, match="reconcile --repair-state"):
        preflight_execution(fake, state, signal(cfg), cfg["universe"])


def test_run_trade_journals_intent_and_client_id(monkeypatch, tmp_path, cfg):
    fake = FakeExchange(make_account(prices={"BTCUSDT": 100.0}))
    journal = _env(monkeypatch, cfg, tmp_path, fake, signal(cfg))
    payload = run_trade(
        cfg,
        execute=True,
        confirm=True,
        refresh=False,
        max_order_usd=50_000.0,
        max_turnover_usd=50_000.0,
        json_output=True,
    )
    assert payload["orders_sent"] == 1
    assert fake.orders[0]["client_order_id"].startswith("MRD-")
    records = live_trade.read_journal(str(journal))
    kinds = [record.get("type") for record in records]
    assert "intent" in kinds
    assert "sent" in kinds
    assert "done" in kinds
    assert pending_intents() == []
    state = LiveState.load(str(tmp_path / "state.json"))
    assert state is not None and state.last_bar == "2026-11-20"


def test_run_trade_refuses_same_bar_twice(monkeypatch, tmp_path, cfg):
    fake = FakeExchange(make_account(prices={"BTCUSDT": 100.0}))
    _env(monkeypatch, cfg, tmp_path, fake, signal(cfg))
    run_trade(
        cfg,
        execute=True,
        confirm=True,
        refresh=False,
        max_order_usd=50_000.0,
        max_turnover_usd=50_000.0,
        json_output=True,
    )
    with pytest.raises(LiveTradingError, match="déjà été exécutée"):
        run_trade(
            cfg,
            execute=True,
            confirm=True,
            refresh=False,
            max_order_usd=50_000.0,
            max_turnover_usd=50_000.0,
            json_output=True,
        )


def test_repair_state_creates_missing_state(monkeypatch, tmp_path):
    journal = tmp_path / "journal.jsonl"
    state_path = tmp_path / "state.json"
    monkeypatch.setattr(live_trade, "LIVE_JOURNAL_PATH", str(journal))
    monkeypatch.setattr(reconcile, "LIVE_STATE_PATH", str(state_path))
    monkeypatch.setenv("MERIDIAN_EXCHANGE_ID", "binance")
    monkeypatch.setenv("MERIDIAN_EXCHANGE_SANDBOX", "true")
    monkeypatch.setenv("MERIDIAN_QUOTE", "USDT")
    live_trade.journal_event(
        "sent",
        client_order_id="MRD-FIRST",
        bar="2026-11-20",
        order={"asset": "BTCUSDT", "side": "BUY", "notional": 10.0},
    )
    payload = reconcile.repair_state(str(state_path))
    assert payload["state_created"] is True
    repaired = LiveState.load(str(state_path))
    assert repaired is not None
    assert repaired.last_bar == "2026-11-20"
    assert repaired.exchange_id == "binance"
    assert repaired.orders[0]["asset"] == "BTCUSDT"


def test_repair_state_never_moves_last_bar_backwards(monkeypatch, tmp_path):
    journal = tmp_path / "journal.jsonl"
    state_path = tmp_path / "state.json"
    monkeypatch.setattr(live_trade, "LIVE_JOURNAL_PATH", str(journal))
    monkeypatch.setattr(reconcile, "LIVE_STATE_PATH", str(state_path))
    state = LiveState(last_bar="2026-11-25", turnover_date="2026-11-25", turnover_usd=42.0)
    state.save(str(state_path))
    live_trade.journal_event(
        "sent",
        client_order_id="MRD-OLD",
        bar="2026-11-20",
        order={"asset": "BTCUSDT", "side": "BUY", "notional": 10.0},
    )
    payload = reconcile.repair_state(str(state_path))
    assert payload["last_bar"] == "2026-11-25"
    repaired = LiveState.load(str(state_path))
    assert repaired is not None
    assert repaired.last_bar == "2026-11-25"


def test_repair_state_restores_last_bar_and_orders(monkeypatch, tmp_path):
    journal = tmp_path / "journal.jsonl"
    state_path = tmp_path / "state.json"
    monkeypatch.setattr(live_trade, "LIVE_JOURNAL_PATH", str(journal))
    monkeypatch.setattr(reconcile, "LIVE_STATE_PATH", str(state_path))
    state = LiveState(last_bar="2026-11-19", last_equity=1000.0)
    state.save(str(state_path))
    live_trade.journal_event(
        "sent",
        client_order_id="MRD-Z",
        bar="2026-11-20",
        order={"asset": "BTCUSDT", "side": "BUY", "notional": 10.0},
    )
    payload = reconcile.repair_state(str(state_path))
    assert payload["last_bar"] == "2026-11-20"
    repaired = LiveState.load(str(state_path))
    assert repaired is not None
    assert repaired.last_bar == "2026-11-20"
    assert repaired.orders[0]["asset"] == "BTCUSDT"
