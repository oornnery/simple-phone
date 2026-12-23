"""Personal profiles are plain JSON or TOML. Credentials are referenced by env name."""

import json
import tomllib
from dataclasses import fields, replace
from pathlib import Path

from .config import Config

ENDPOINT_FIELDS = {
    "stun_servers",
    "capture_device",
    "playback_device",
    "ec_tail",
    "max_calls",
    "log_level",
    "stats_interval",
    "compact_headers",
    "user_agent",
    "qos",
    "ptime",
    "vad",
    "jb_init_ms",
    "jb_max_ms",
    "rx_drop_pct",
    "tx_drop_pct",
    "sip_t1_ms",
    "sip_t2_ms",
    "sip_t4_ms",
    "sip_timeout_ms",
}


def load_profile(path):
    text = Path(path).read_text(encoding="utf-8")
    if Path(path).suffix.lower() == ".toml":
        profile = tomllib.loads(text)
    else:
        profile = json.loads(text)
    allowed = {f.name for f in fields(Config)} | {"password_env"}
    if not isinstance(profile, dict) or set(profile) - allowed:
        raise ValueError("Profile contains unknown settings")
    if "password_env" in profile and not isinstance(profile["password_env"], str):
        raise ValueError("password_env must be an environment variable name")
    return profile


def load_account(path, base: Config, accounts: list[Config]) -> tuple[Config, str]:
    """Another SIP identity on the same endpoint, with its own RTP range/media."""
    values = load_profile(path)
    password_env = values.pop("password_env", "SIP_PASSWORD")
    values.setdefault("account_id", Path(path).stem)
    return derive_account(base, values, accounts), password_env


def derive_account(base: Config, values: dict, accounts: list[Config]) -> Config:
    """`values` over `base`, as another identity with its own RTP range, above
    the ones of the `accounts` already open."""
    # A different identity must not silently reuse the main account's login
    # or routing. Media/device defaults can still be inherited.
    above = [(a.rtp_port + a.rtp_range + 101) // 2 * 2 for a in accounts]
    values = {
        "rtp_port": max(above, default=base.rtp_port),
        # its own SIP port: incoming calls are routed by the port they reach
        "local_port": base.local_port + len(accounts) if base.local_port else 0,
        "auth_user": None,
        **values,
    }
    if base.server and values.get("server", base.server) != base.server:
        values = {"domain": None, "proxy": None, "port": 5060, **values}
    # The endpoint validates the rest when it opens the account.
    return replace(base, **values)
