"""Assistant de connexion exchange pour Meridian.

Le wizard ne trade pas. Il collecte les informations nécessaires, teste la
clé en lecture seule, puis écrit un fichier ``.env.live`` en ``chmod 600``.
Aucune valeur secrète n'est affichée ni journalisée.

Le mode réel reste protégé par les verrous de ``live_trade.py`` :
``--mainnet``, ``--execute``, ``--confirm`` et ``MERIDIAN_LIVE_CONFIRM=YES``.
"""
from __future__ import annotations

import getpass
import os
import shutil
import sys
from datetime import datetime, timezone
from typing import Callable

from .config import ROOT
from .env import env, mask_secret
from .exchange import CcxtExchange, ExchangeError

DEFAULT_ENV_FILE = os.path.join(ROOT, ".env.live")
KNOWN_EXCHANGES = (
    "binance",
    "bybit",
    "okx",
    "kucoin",
    "kraken",
    "coinbase",
)


class ConnectError(RuntimeError):
    """Erreur de configuration du compte réel."""


def _quote(value: str) -> str:
    """Formate une valeur pour le parseur .env de Meridian."""
    if value == "":
        return ""
    if all(ch.isalnum() or ch in "._-/:@+" for ch in value):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def render_env(values: dict[str, str]) -> str:
    """Produit le contenu de ``.env.live``, sans jamais exposer les secrets."""
    sandbox = str(values.get("sandbox", "true")).lower() == "true"
    lines = [
        "# Meridian — configuration du compte réel.",
        "# Généré par `python -m meridian connect`.",
        "# Ce fichier est ignoré par git. Ne le commit jamais.",
        "",
        "# Exchange ccxt : binance, bybit, okx, kucoin, kraken, coinbase, ...",
        f"MERIDIAN_EXCHANGE_ID={_quote(values.get('exchange_id', 'binance'))}",
        "",
        "# Clé API : lecture + trading spot uniquement. Jamais de retrait.",
        f"MERIDIAN_EXCHANGE_API_KEY={_quote(values.get('api_key', ''))}",
        f"MERIDIAN_EXCHANGE_API_SECRET={_quote(values.get('api_secret', ''))}",
        "",
        "# Phrase secrète uniquement pour certains exchanges (OKX, KuCoin, ...).",
        f"MERIDIAN_EXCHANGE_PASSPHRASE={_quote(values.get('passphrase', ''))}",
        "",
        "# true = testnet/sandbox (recommandé), false = mainnet.",
        f"MERIDIAN_EXCHANGE_SANDBOX={'true' if sandbox else 'false'}",
        "",
        "# Devise de cotation du mandat.",
        f"MERIDIAN_QUOTE={_quote(values.get('quote', 'USDT').upper())}",
        "",
        "# Double verrou humain : doit valoir YES pour que --execute envoie des ordres.",
        "MERIDIAN_LIVE_CONFIRM=NO",
        "",
        "# Garde-fous de taille. Le plafond par ordre évite un ordre géant par erreur.",
        f"MERIDIAN_MAX_ORDER_USD={values.get('max_order_usd', '25')}",
        f"MERIDIAN_MAX_DAILY_TURNOVER_USD={values.get('max_turnover_usd', '100')}",
        "",
        "# Notifications Telegram optionnelles (voir `python -m meridian notify --test`).",
        "# MERIDIAN_TELEGRAM_BOT_TOKEN=",
        "# MERIDIAN_TELEGRAM_CHAT_ID=",
        "",
    ]
    return "\n".join(lines)


def write_env_file(
    path: str,
    values: dict[str, str],
    backup: bool = True,
) -> str | None:
    """Écrit le fichier de façon atomique et le protège en 0600.

    Retourne le chemin de la sauvegarde si un ancien fichier existait.
    """
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    backup_path: str | None = None
    if os.path.exists(path) and backup:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup_path = f"{path}.bak.{stamp}"
        shutil.copy2(path, backup_path)
        os.chmod(backup_path, 0o600)

    tmp = f"{path}.tmp.{os.getpid()}"
    content = render_env(values)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return backup_path


def validate_values(values: dict[str, str]) -> list[str]:
    """Valide les champs sans réseau. Retourne une liste d'erreurs."""
    errors: list[str] = []
    exchange_id = values.get("exchange_id", "").strip().lower()
    if not exchange_id:
        errors.append("exchange manquant")
    elif exchange_id not in KNOWN_EXCHANGES:
        try:
            import ccxt  # type: ignore[import-not-found]
        except ImportError:
            errors.append(
                f"exchange {exchange_id!r} inconnu ; installe ccxt avec "
                "python3 -m pip install -e '.[live]'"
            )
        else:
            if getattr(ccxt, exchange_id, None) is None:
                errors.append(f"exchange ccxt inconnu : {exchange_id}")
    for field, label in (
        ("api_key", "clé API"),
        ("api_secret", "secret API"),
        ("passphrase", "passphrase"),
    ):
        value = values.get(field, "")
        if "\n" in value or "\r" in value:
            errors.append(f"{label} contient un retour à la ligne")
    if not values.get("api_key", "").strip():
        errors.append("clé API absente")
    if not values.get("api_secret", "").strip():
        errors.append("secret API absent")
    quote = values.get("quote", "").strip().upper()
    if not quote:
        errors.append("devise de cotation absente")
    try:
        max_order = float(values.get("max_order_usd", "0"))
    except ValueError:
        errors.append("plafond par ordre invalide")
        max_order = 0.0
    try:
        max_turnover = float(values.get("max_turnover_usd", "0"))
    except ValueError:
        errors.append("plafond de turnover invalide")
        max_turnover = 0.0
    if max_order <= 0:
        errors.append("le plafond par ordre doit être > 0")
    if max_turnover <= 0:
        errors.append("le plafond de turnover doit être > 0")
    if max_order > max_turnover > 0:
        errors.append("le plafond par ordre ne peut pas dépasser le plafond de turnover")
    return errors


def probe_connection(values: dict[str, str]) -> dict:
    """Teste la clé en lecture seule. Ne lit aucun prix du mandat."""
    settings = {
        "exchange_id": values.get("exchange_id", "binance").strip().lower(),
        "api_key": values.get("api_key", "").strip(),
        "api_secret": values.get("api_secret", "").strip(),
        "password": values.get("passphrase", "").strip(),
        "sandbox": str(values.get("sandbox", "true")).lower() == "true",
        "quote": values.get("quote", "USDT").strip().upper(),
    }
    exchange = None
    try:
        exchange = CcxtExchange(
            exchange_id=settings["exchange_id"],
            api_key=settings["api_key"],
            secret=settings["api_secret"],
            password=settings["password"],
            sandbox=settings["sandbox"],
            quote=settings["quote"],
        )
        return exchange.probe()
    except ExchangeError as exc:
        raise ConnectError(str(exc)) from exc
    finally:
        if exchange is not None:
            exchange.close()


def _ask(prompt: str, default: str, input_fn: Callable[[str], str]) -> str:
    raw = input_fn(f"{prompt} [{default}] : ").strip()
    return raw or default


def _ask_secret(
    prompt: str,
    input_fn: Callable[[str], str],
    default: str = "",
) -> str:
    raw = input_fn(prompt).strip()
    return raw or default


def collect_values(
    args,
    input_fn: Callable[[str], str] = input,
    secret_fn: Callable[[str], str] = getpass.getpass,
) -> dict[str, str]:
    """Collecte les valeurs, en mode interactif ou via l'environnement."""
    non_interactive = bool(getattr(args, "non_interactive", False))
    exchange_id = (getattr(args, "exchange", None) or "").strip().lower()
    mainnet = bool(getattr(args, "mainnet", False))
    quote = (getattr(args, "quote", None) or "").strip().upper()
    max_order = getattr(args, "max_order_usd", None)
    max_turnover = getattr(args, "max_turnover_usd", None)

    if non_interactive:
        exchange_id = exchange_id or env("MERIDIAN_CONNECT_EXCHANGE", "binance").lower()
        sandbox = not mainnet
        api_key = env("MERIDIAN_CONNECT_API_KEY")
        api_secret = env("MERIDIAN_CONNECT_API_SECRET")
        passphrase = env("MERIDIAN_CONNECT_PASSPHRASE")
        quote = quote or env("MERIDIAN_CONNECT_QUOTE", "USDT").upper()
        if max_order is None:
            try:
                max_order = float(env("MERIDIAN_CONNECT_MAX_ORDER_USD", "25"))
            except ValueError as exc:
                raise ConnectError(
                    "MERIDIAN_CONNECT_MAX_ORDER_USD doit être un nombre"
                ) from exc
        if max_turnover is None:
            try:
                max_turnover = float(
                    env("MERIDIAN_CONNECT_MAX_TURNOVER_USD", "100")
                )
            except ValueError as exc:
                raise ConnectError(
                    "MERIDIAN_CONNECT_MAX_TURNOVER_USD doit être un nombre"
                ) from exc
    else:
        if not exchange_id:
            exchange_id = _ask("Exchange ccxt", "binance", input_fn).lower()
        if not mainnet:
            mode = _ask("Environnement (1=testnet, 2=mainnet)", "1", input_fn)
            mainnet = mode.strip() == "2"
        sandbox = not mainnet
        if mainnet:
            confirmation = input_fn(
                "Tu vas configurer le MAINNET. Tape MAINNET pour confirmer : "
            ).strip()
            if confirmation != "MAINNET":
                raise ConnectError("confirmation mainnet incorrecte : rien n'a été écrit")
        api_key = _ask_secret("API key (masquée) : ", secret_fn).strip()
        api_secret = _ask_secret("API secret (masqué) : ", secret_fn).strip()
        passphrase = _ask_secret(
            "Passphrase (vide si aucun, masquée) : ", secret_fn
        ).strip()
        quote = quote or _ask("Devise de cotation", "USDT", input_fn).upper()
        if max_order is None:
            try:
                max_order = float(_ask("Plafond par ordre (USD)", "25", input_fn))
            except ValueError as exc:
                raise ConnectError("le plafond par ordre doit être un nombre") from exc
        if max_turnover is None:
            try:
                max_turnover = float(
                    _ask("Plafond de turnover journalier (USD)", "100", input_fn)
                )
            except ValueError as exc:
                raise ConnectError(
                    "le plafond de turnover doit être un nombre"
                ) from exc

    return {
        "exchange_id": exchange_id or "binance",
        "api_key": api_key.strip(),
        "api_secret": api_secret.strip(),
        "passphrase": passphrase.strip(),
        "sandbox": "true" if sandbox else "false",
        "quote": (quote or "USDT").upper(),
        "max_order_usd": str(max_order),
        "max_turnover_usd": str(max_turnover),
    }


def format_summary(
    values: dict[str, str],
    path: str,
    backup: str | None,
    probe: dict | None,
) -> str:
    mode = "TESTNET" if str(values.get("sandbox", "true")) == "true" else "MAINNET"
    lines = [
        "=" * 64,
        "MERIDIAN — CONNEXION EXCHANGE CONFIGURÉE",
        "=" * 64,
        f"Exchange          : {values.get('exchange_id', '').upper()} · {mode}",
        f"Clé API           : {mask_secret(values.get('api_key', ''))}",
        f"Devise            : {values.get('quote', 'USDT').upper()}",
        f"Plafond/ordre     : {values.get('max_order_usd', '25')} $",
        f"Plafond/jour      : {values.get('max_turnover_usd', '100')} $",
        f"Fichier           : {path} (chmod 600)",
    ]
    if backup:
        lines.append(f"Sauvegarde        : {backup} (chmod 600)")
    if probe:
        lines.append(
            f"Test lecture seule: OK · {probe.get('quote_total', 0):,.2f} "
            f"{probe.get('quote', 'USDT')} total".replace(",", " ")
        )
    else:
        lines.append("Test lecture seule: ignoré")
    lines.extend(
        [
            "",
            "Aucun ordre n'a été envoyé.",
            "Prochaines étapes :",
            f"  MERIDIAN_ENV_FILE={path} python -m meridian live-status",
            f"  MERIDIAN_ENV_FILE={path} python -m meridian doctor",
            f"  MERIDIAN_ENV_FILE={path} python -m meridian account",
            f"  MERIDIAN_ENV_FILE={path} python -m meridian trade   # dry-run",
            "",
            "Le mode réel reste verrouillé : --mainnet --execute --confirm",
            "et MERIDIAN_LIVE_CONFIRM=YES sont nécessaires.",
        ]
    )
    return "\n".join(lines)


def run_connect(args) -> int:
    path = os.path.abspath(
        os.path.expanduser(getattr(args, "env_file", None) or DEFAULT_ENV_FILE)
    )
    force = bool(getattr(args, "force", False))
    if os.path.exists(path) and not force:
        if getattr(args, "non_interactive", False):
            raise ConnectError(
                f"{path} existe déjà ; ajoute --force pour le remplacer"
            )
        answer = input(f"{path} existe déjà. Écraser ? [y/N] : ").strip().lower()
        if answer not in ("y", "yes", "o", "oui"):
            print("Annulé. Aucun fichier modifié.")
            return 1

    values = collect_values(args)
    errors = validate_values(values)
    if errors:
        print("Configuration refusée :", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 2

    probe = None
    if not getattr(args, "skip_test", False):
        print("Test de la clé en lecture seule…")
        try:
            probe = probe_connection(values)
        except ConnectError as exc:
            print(f"Test échoué : {exc}", file=sys.stderr)
            print(
                "Aucun fichier n'a été écrit. Vérifie l'exchange, le mode "
                "(testnet/mainnet) et les droits de la clé.",
                file=sys.stderr,
            )
            return 2

    backup = write_env_file(path, values, backup=True)
    print(format_summary(values, path, backup, probe))
    return 0
