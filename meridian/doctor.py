"""Diagnostic du mode réel Meridian.

``doctor`` ne trade pas. Par défaut il travaille hors ligne : fichier,
permissions, clés présentes, plafonds, état live et intentions en attente.
Avec ``--online``, il teste aussi la clé en lecture seule et les ordres
ouverts. Un échec bloque le run live.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import subprocess
from datetime import datetime, timezone

from .config import ROOT, load_config
from .env import env, env_bool, env_float, load_env, mask_secret
from .live_trade import (
    LiveState,
    exchange_settings,
    make_exchange,
    pending_intents,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check(name: str, status: str, detail: str) -> dict:
    return {"name": name, "status": status, "detail": detail}


def _default_env_path() -> str:
    configured = os.environ.get("MERIDIAN_ENV_FILE")
    if configured:
        return os.path.abspath(os.path.expanduser(configured))
    live = os.path.join(ROOT, ".env.live")
    if os.path.exists(live):
        return live
    return os.path.join(ROOT, ".env")


def _is_gitignored(path: str) -> bool | None:
    if not shutil.which("git"):
        return None
    root = os.path.abspath(ROOT)
    target = os.path.abspath(path)
    if os.path.commonpath([root, target]) != root:
        # Un fichier hors du dépôt ne peut pas être commité dans ce dépôt.
        return True
    try:
        result = subprocess.run(
            ["git", "check-ignore", "-q", path],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except Exception:
        return None
    return result.returncode == 0


def _file_mode(path: str) -> int | None:
    try:
        return stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        return None


def run(args) -> int:
    env_path = os.path.abspath(
        os.path.expanduser(getattr(args, "env_file", None) or _default_env_path())
    )
    # Les helpers (exchange_settings, make_exchange) rechargent l'environnement :
    # on fixe le chemin pour qu'ils lisent bien ce fichier, pas le .env par défaut.
    os.environ["MERIDIAN_ENV_FILE"] = env_path
    load_env(env_path)
    checks: list[dict] = []

    if os.path.exists(env_path):
        checks.append(_check("fichier .env", "OK", env_path))
        mode = _file_mode(env_path)
        if mode is None:
            checks.append(_check("permissions", "WARN", "impossible de lire le mode"))
        elif mode & 0o077:
            checks.append(
                _check(
                    "permissions",
                    "FAIL",
                    f"mode {mode:o} : le fichier est lisible par le groupe/autres, "
                    "attendu 600",
                )
            )
        else:
            checks.append(_check("permissions", "OK", f"mode {mode:o}"))
        ignored = _is_gitignored(env_path)
        if ignored is False:
            checks.append(
                _check("gitignore", "FAIL", "le fichier .env n'est pas ignoré par git")
            )
        elif ignored is None:
            checks.append(_check("gitignore", "WARN", "vérification git indisponible"))
        else:
            checks.append(_check("gitignore", "OK", "fichier ignoré par git"))
    else:
        checks.append(
            _check(
                "fichier .env",
                "FAIL",
                f"{env_path} absent ; lance `python -m meridian connect`",
            )
        )

    if importlib.util.find_spec("ccxt") is None:
        checks.append(
            _check(
                "ccxt",
                "FAIL",
                "ccxt absent ; python3 -m pip install -e '.[live]'",
            )
        )
    else:
        checks.append(_check("ccxt", "OK", "module disponible"))

    exchange_id = env("MERIDIAN_EXCHANGE_ID", "binance").strip().lower()
    if not exchange_id:
        checks.append(_check("exchange", "FAIL", "MERIDIAN_EXCHANGE_ID vide"))
    else:
        checks.append(_check("exchange", "OK", exchange_id))

    api_key = env("MERIDIAN_EXCHANGE_API_KEY")
    api_secret = env("MERIDIAN_EXCHANGE_API_SECRET")
    if api_key and api_secret:
        checks.append(
            _check(
                "clés API",
                "OK",
                f"présentes · clé {mask_secret(api_key)}",
            )
        )
    else:
        checks.append(_check("clés API", "FAIL", "clé ou secret absent"))

    sandbox = env_bool("MERIDIAN_EXCHANGE_SANDBOX", True)
    checks.append(
        _check(
            "environnement",
            "OK",
            "TESTNET" if sandbox else "MAINNET",
        )
    )
    if env("MERIDIAN_LIVE_CONFIRM").upper() == "YES":
        checks.append(
            _check(
                "verrou humain",
                "WARN",
                "MERIDIAN_LIVE_CONFIRM=YES : le mode réel est armé",
            )
        )
    else:
        checks.append(_check("verrou humain", "OK", "MERIDIAN_LIVE_CONFIRM=NO"))

    try:
        max_order = env_float("MERIDIAN_MAX_ORDER_USD", 25.0)
        max_turnover = env_float("MERIDIAN_MAX_DAILY_TURNOVER_USD", 100.0)
    except ValueError as exc:
        checks.append(_check("plafonds", "FAIL", str(exc)))
    else:
        if max_order <= 0 or max_turnover <= 0:
            checks.append(_check("plafonds", "FAIL", "les plafonds doivent être > 0"))
        elif max_order > max_turnover:
            checks.append(
                _check(
                    "plafonds",
                    "FAIL",
                    "plafond par ordre supérieur au plafond de turnover",
                )
            )
        else:
            checks.append(
                _check(
                    "plafonds",
                    "OK",
                    f"ordre {max_order:.0f} $ · jour {max_turnover:.0f} $",
                )
            )

    state = LiveState.load()
    if state is None:
        checks.append(_check("état live", "WARN", "aucun run réel enregistré"))
    else:
        if state.exchange_id and state.exchange_id != exchange_id:
            checks.append(
                _check(
                    "état live",
                    "FAIL",
                    f"état {state.exchange_id} ≠ exchange {exchange_id}",
                )
            )
        elif state.sandbox != sandbox:
            checks.append(
                _check(
                    "état live",
                    "FAIL",
                    "état créé sur un autre environnement (testnet/mainnet)",
                )
            )
        else:
            checks.append(
                _check(
                    "état live",
                    "OK",
                    f"bougie {state.last_bar or '—'} · equity {state.last_equity:,.2f} $".replace(
                        ",", " "
                    ),
                )
            )

    pending = pending_intents()
    if pending:
        ids = ", ".join(
            str(record.get("client_order_id") or "?") for record in pending
        )
        checks.append(
            _check(
                "intentions",
                "FAIL",
                f"{len(pending)} intention(s) non résolue(s) : {ids}",
            )
        )
    else:
        checks.append(_check("intentions", "OK", "aucune intention en attente"))

    if env("MERIDIAN_TELEGRAM_BOT_TOKEN") and env("MERIDIAN_TELEGRAM_CHAT_ID"):
        checks.append(_check("alertes", "OK", "Telegram configuré"))
    else:
        checks.append(
            _check(
                "alertes",
                "WARN",
                "Telegram non configuré ; les erreurs live seront silencieuses",
            )
        )

    if getattr(args, "online", False):
        try:
            exchange = make_exchange(exchange_settings())
            try:
                probe = exchange.probe()
                checks.append(
                    _check(
                        "connexion",
                        "OK",
                        f"{probe['quote_total']:,.2f} {probe['quote']} total".replace(
                            ",", " "
                        ),
                    )
                )
                cfg = load_config()
                open_orders = exchange.fetch_open_orders(
                    list(cfg.get("universe", []))
                )
                ours = [
                    order
                    for order in open_orders
                    if str(
                        order.get("clientOrderId")
                        or order.get("client_order_id")
                        or order.get("orderLinkId")
                        or order.get("clOrdId")
                        or ""
                    ).startswith("MRD-")
                ]
                if ours:
                    checks.append(
                        _check(
                            "ordres ouverts",
                            "FAIL",
                            f"{len(ours)} ordre(s) Meridian encore ouverts",
                        )
                    )
                else:
                    checks.append(_check("ordres ouverts", "OK", "aucun ordre Meridian"))
            finally:
                exchange.close()
        except Exception as exc:
            checks.append(_check("connexion", "FAIL", str(exc)))

    status = "FAIL" if any(c["status"] == "FAIL" for c in checks) else (
        "WARN" if any(c["status"] == "WARN" for c in checks) else "OK"
    )
    payload = {
        "generated_at": _now(),
        "env_path": env_path,
        "status": status,
        "checks": checks,
    }
    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    else:
        print(format_report(payload))
    return 2 if status == "FAIL" else 0


def format_report(payload: dict) -> str:
    icons = {"OK": "OK  ", "WARN": "WARN", "FAIL": "FAIL"}
    lines = [
        "MERIDIAN — diagnostic du mode réel",
        "=" * 58,
        f"Fichier : {payload['env_path']}",
        f"Statut  : {payload['status']}",
        "",
    ]
    for check in payload["checks"]:
        lines.append(
            f"[{icons.get(check['status'], check['status'])}] "
            f"{check['name']:<18} {check['detail']}"
        )
    if payload["status"] == "FAIL":
        lines.extend(
            [
                "",
                "Corrige les FAIL avant tout ordre réel.",
                "Aucun ordre n'a été envoyé par cette commande.",
            ]
        )
    else:
        lines.extend(
            [
                "",
                "Aucun ordre n'a été envoyé par cette commande.",
            ]
        )
    return "\n".join(lines)
