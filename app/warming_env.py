"""One account = one exit address = one fingerprint = one environment.

Warming only works if the browser looks like a person sitting where the proxy
says they sit.  Three things therefore travel together and are resolved here,
never in the loop:

* the **proxy** the account is bound to (and its credentials);
* the **exit identity** read through that proxy — country, timezone, IP;
* the **fingerprint** built from that identity, so ``navigator.language``,
  ``Intl`` timezone and the UA agree with the network location.

Network truth wins over configured time.  If an operator sets a Mexico City
window but the account's proxy exits in Frankfurt, the browser and the schedule
both follow Frankfurt; the disagreement is recorded rather than hidden,
because a mismatched timezone is a stronger signal than any missing plugin.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

from app.browser_profile import BrowserProfile, build_profile
from app.egress import EgressIdentity, detect_egress, proxy_url
from app.proxy_bridge import parse_proxy_config
from app.warming import WarmingPlan
from app.warming_store import set_egress


@dataclass(frozen=True)
class WarmingEnvironment:
    proxy: dict[str, str] | None
    egress: EgressIdentity | None
    profile: BrowserProfile
    effective_timezone: str
    mismatch: str | None


def resolve_proxy(account: Mapping[str, Any]) -> dict[str, str] | None:
    """Normalize the stored proxy into a Playwright proxy dict.

    Raises ``ValueError`` for an unusable proxy: a broken exit is a configuration
    error the operator must see, not something to silently bypass.
    """
    raw = account.get("proxy")
    if not raw:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError("proxy must be an object with server/username/password")
    server = str(raw.get("server") or "").strip()
    if not server:
        return None
    config = parse_proxy_config(
        server,
        str(raw.get("username") or ""),
        str(raw.get("password") or ""),
        str(raw.get("domain_pattern") or raw.get("bypass") or ""),
    )
    if config is None:
        return None
    # Playwright accepts only these keys; anything else is a hard error there.
    playwright_proxy: dict[str, str] = {
        "server": f"{config['scheme']}://{config['host']}:{config['port']}"
    }
    if config.get("username"):
        playwright_proxy["username"] = config["username"]
    if config.get("password"):
        playwright_proxy["password"] = config["password"]
    if config.get("domain_pattern"):
        playwright_proxy["bypass"] = config["domain_pattern"]
    return playwright_proxy


def effective_plan(account: Mapping[str, Any]) -> WarmingPlan:
    """The plan, with its window interpreted in the account's observed timezone."""
    plan: WarmingPlan = account["plan"]
    observed = (account.get("egress") or {}).get("timezone") or ""
    if observed and observed != plan.timezone:
        return dataclasses.replace(plan, timezone=observed)
    return plan


def observed_mismatch(account: Mapping[str, Any]) -> str | None:
    plan: WarmingPlan = account["plan"]
    observed = (account.get("egress") or {}).get("timezone") or ""
    if observed and observed != plan.timezone:
        return f"plan timezone {plan.timezone} but exit IP is in {observed}"
    return None


async def build_environment(
    *,
    store_path: Path,
    account: Mapping[str, Any],
    chromium_version: str,
    environ: Mapping[str, str] | None = None,
    fetch: Callable[[str], Awaitable[str]] | None = None,
    detect: Callable[..., Awaitable[EgressIdentity | None]] = detect_egress,
) -> WarmingEnvironment:
    """Resolve proxy, exit identity and fingerprint for one session."""
    proxy = resolve_proxy(account)
    egress: EgressIdentity | None = None
    if proxy is not None:
        try:
            egress = await detect(proxy, fetch=fetch)
        except Exception:  # noqa: BLE001 - detection is best effort, never fatal
            egress = None
    if egress is not None:
        set_egress(
            store_path,
            account["id"],
            {
                "country_code": egress.country_code,
                "timezone": egress.timezone_id,
                "ip": egress.ip,
                "source": egress.source,
                "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
        )

    plan: WarmingPlan = account["plan"]
    effective_timezone = egress.timezone_id if egress is not None else plan.timezone
    profile = build_profile(chromium_version, environ, egress)
    if egress is None:
        # No exit identity yet: the plan's own timezone is the best truth we
        # have, and the fingerprint must not contradict the schedule.
        profile = dataclasses.replace(profile, timezone_id=plan.timezone)
    mismatch = (
        f"plan timezone {plan.timezone} but exit IP is in {effective_timezone}"
        if egress is not None and effective_timezone != plan.timezone
        else None
    )
    return WarmingEnvironment(
        proxy=proxy,
        egress=egress,
        profile=profile,
        effective_timezone=effective_timezone,
        mismatch=mismatch,
    )


def describe_environment(env: WarmingEnvironment) -> dict[str, Any]:
    """JSON-safe summary for API responses and run details (never credentials)."""
    return {
        "proxy": proxy_url(env.proxy) if env.proxy else None,
        "exit_country": env.egress.country_code if env.egress else None,
        "exit_ip": env.egress.ip if env.egress else None,
        "effective_timezone": env.effective_timezone,
        "locale": env.profile.locale,
        "mismatch": env.mismatch,
    }
