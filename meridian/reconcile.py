"""Réconciliation manuelle du journal live.

Le mode réel peut s'arrêter entre l'envoi d'un ordre et l'écriture de
``state.json``. Ce module ne devine jamais : il montre les intentions en
attente, peut interroger l'exchange en lecture seule, et exige une
confirmation explicite pour accepter ou abandonner une intention.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone

from .env import load_env
from .exchange import ExchangeError
from .live_trade import (
    LIVE_JOURNAL_PATH,
    LIVE_STATE_PATH,
    LiveState,
    LiveTradingError,
    _client_id,
    _today,
    exchange_settings,
    journal_event,
    make_exchange,
    pending_intents,
    read_journal,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def repair_state(path: str | None = None) -> dict:
    """Répare uniquement les marqueurs de bougie et de turnover.

    Ne touche ni aux soldes ni aux positions : après un incident, l'opérateur
    doit vérifier le compte sur l'exchange. L'objectif est d'empêcher un
    rerun de la même bougie.
    """
    records = read_journal()
    bars: list[str] = []
    for record in records:
        bar = str(record.get("bar") or record.get("last_bar") or "")
        if bar and record.get("type") in ("sent", "recovered", "done", None):
            bars.append(bar)
    if not bars:
        raise LiveTradingError(
            "aucune exécution confirmée dans le journal : rien à réparer"
        )

    state_path = path or LIVE_STATE_PATH
    state = LiveState.load(state_path)
    created = False
    if state is None:
        # Premier run interrompu avant la première sauvegarde : on crée un
        # état minimal pour bloquer le rerun de la bougie. Les soldes ne sont
        # pas inventés ; l'opérateur doit vérifier le compte sur l'exchange.
        settings = exchange_settings()
        state = LiveState(
            created_at=_now(),
            exchange_id=settings["exchange_id"],
            sandbox=settings["sandbox"],
            quote=settings["quote"],
        )
        created = True

    # Ne jamais faire reculer last_bar, même si le journal a été tronqué.
    latest = max(bars + ([state.last_bar] if state.last_bar else []))

    today = _today()
    turnover = 0.0
    for record in records:
        if record.get("type") != "sent":
            continue
        at = str(record.get("at") or "")
        if at[:10] != today:
            continue
        order = record.get("order") or {}
        try:
            turnover += float(order.get("notional", 0.0))
        except (TypeError, ValueError):
            continue
    if state.turnover_date == today:
        # Un journal tronqué ne doit pas remettre le compteur à zéro.
        turnover = max(turnover, state.turnover_usd)

    recovered_orders = []
    for record in records:
        if record.get("bar") != latest:
            continue
        if record.get("type") not in ("sent", "recovered"):
            continue
        order = record.get("order")
        if isinstance(order, dict):
            recovered_orders.append(order)

    state.last_bar = latest
    state.last_run = _now()
    state.turnover_date = today
    state.turnover_usd = turnover
    if recovered_orders:
        state.orders = recovered_orders
    state.save(state_path)
    journal_event("repair", bar=latest, turnover_usd=turnover, source="manual")
    return {
        "repaired": True,
        "state_created": created,
        "last_bar": latest,
        "turnover_date": today,
        "turnover_usd": turnover,
        "state_path": state_path,
    }


def _find_pending(client_order_id: str) -> dict:
    for record in pending_intents():
        if _client_id(record) == client_order_id:
            return record
    raise LiveTradingError(f"intention inconnue ou déjà résolue : {client_order_id}")


def _resolve(client_order_id: str, kind: str, source: str) -> dict:
    record = _find_pending(client_order_id)
    journal_event(
        kind,
        client_order_id=client_order_id,
        bar=record.get("bar", ""),
        source=source,
        order=record.get("order") or {},
    )
    return record


def format_report(payload: dict) -> str:
    lines = [
        "MERIDIAN — réconciliation live",
        "=" * 52,
        f"Journal               : {payload.get('journal_path', '')}",
        f"Intentions en attente : {len(payload.get('pending', []))}",
    ]
    if payload.get("pending"):
        lines.append("")
        for record in payload["pending"]:
            order = record.get("order") or {}
            lines.append(
                f"  {_client_id(record)} · {order.get('asset', '?')} "
                f"{order.get('side', '?')} · {order.get('notional', 0):,.2f} $ "
                f"· bougie {record.get('bar', '?')}".replace(",", " ")
            )
    if payload.get("resolved"):
        lines.append("")
        lines.append("Résolutions :")
        for item in payload["resolved"]:
            lines.append(f"  {item.get('client_order_id')} -> {item.get('status')}")
    if payload.get("repaired"):
        lines.append("")
        if payload.get("state_created"):
            lines.append("État live créé (premier run interrompu).")
        lines.append(f"État réparé : dernière bougie {payload['last_bar']}")
        lines.append("Vérifie le compte et les ordres sur l'exchange avant de relancer.")
    if payload.get("pending"):
        lines.extend(
            [
                "",
                "Commandes utiles :",
                "  python -m meridian reconcile --online",
                "  python -m meridian reconcile --accept <clientOrderId> --yes",
                "  python -m meridian reconcile --fail <clientOrderId> --yes",
                "  python -m meridian reconcile --repair-state",
            ]
        )
    return "\n".join(lines)


def run(args) -> int:
    """Point d'entrée CLI. Retourne 0, 1 ou 2 selon l'état."""
    load_env()
    payload: dict = {
        "generated_at": _now(),
        "journal_path": LIVE_JOURNAL_PATH,
        "pending": [],
        "resolved": [],
        "repaired": False,
    }
    try:
        if getattr(args, "repair_state", False):
            repaired = repair_state()
            payload.update(repaired)
            payload["pending"] = pending_intents()
        elif getattr(args, "accept", None) or getattr(args, "fail", None):
            if not getattr(args, "yes", False):
                raise LiveTradingError(
                    "ajoute --yes pour confirmer une résolution manuelle"
                )
            cid = getattr(args, "accept", None) or getattr(args, "fail", None)
            kind = "recovered" if getattr(args, "accept", None) else "failed"
            _resolve(cid, kind, source="manual")
            payload["resolved"].append({"client_order_id": cid, "status": kind})
            payload["pending"] = pending_intents()
        elif getattr(args, "online", False):
            settings = exchange_settings()
            exchange = make_exchange(settings)
            try:
                for record in pending_intents():
                    order = record.get("order") or {}
                    cid = _client_id(record)
                    asset = str(order.get("asset") or "")
                    if not asset:
                        continue
                    try:
                        found = exchange.fetch_order_by_client_id(asset, cid)
                    except ExchangeError as exc:
                        payload["resolved"].append(
                            {
                                "client_order_id": cid,
                                "status": "introuvable",
                                "error": str(exc),
                            }
                        )
                        continue
                    if found:
                        journal_event(
                            "recovered",
                            client_order_id=cid,
                            order_id=str(found.get("id", "")),
                            bar=record.get("bar", ""),
                            source="reconcile-online",
                            order=order,
                        )
                        payload["resolved"].append(
                            {
                                "client_order_id": cid,
                                "status": "recovered",
                                "order_id": str(found.get("id", "")),
                            }
                        )
            finally:
                exchange.close()
            payload["pending"] = pending_intents()
        else:
            payload["pending"] = pending_intents()
    except (LiveTradingError, ExchangeError) as exc:
        print(f"ERREUR réconciliation : {exc}", file=sys.stderr)
        return 2

    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    else:
        print(format_report(payload))
    return 2 if payload.get("pending") else 0
