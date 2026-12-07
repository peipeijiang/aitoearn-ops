"""Account warming domain model.

Warming keeps an already authorized platform account looking human: a few short
sessions a day that browse the feed, watch videos, occasionally like, and
otherwise idle.  This module holds the shapes and the pure decisions only.  It
imports no browser, no network and no database, so the cadence and action rules
stay testable without a session.

Shapes:

* ``WarmingPlan``  cadence for one account, one row per account.
* ``RunStatus``    a run moves queued -> running -> one terminal state.
* ``ACTION_SPECS`` registry of action kinds and their parameter bounds.  A new
                   action is a new entry, never another branch in a runner.
* ``decide_due``   the only place that answers "should this account run now".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo

Platform = Literal["tiktok"]

ACCOUNT_STATES = ("active", "paused", "retired")
SESSION_STATES = ("unknown", "logged_in", "logged_out")

RUN_STATUSES = ("queued", "running", "succeeded", "failed", "skipped", "needs_login")
TERMINAL_RUN_STATUSES = ("succeeded", "failed", "skipped", "needs_login")
RUN_TRIGGERS = ("scheduler", "manual")

# Allowed edges of the run state machine.  Anything absent is rejected by the
# store, so an illegal state cannot be written by a later caller.
RUN_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "queued": ("running", "skipped"),
    "running": ("succeeded", "failed", "needs_login"),
    "succeeded": (),
    "failed": (),
    "skipped": (),
    "needs_login": (),
}

ACTION_OUTCOMES = ("done", "failed", "skipped")

# Vendor guidance caps one exit address at three accounts; a fourth account on
# the same address is the fastest way to get every account on it flagged.
MAX_ACCOUNTS_PER_PROXY = 3


@dataclass(frozen=True)
class ActionSpec:
    """Bounds for one action kind.  ``bounds`` maps a parameter to (low, high).

    ``defaults`` are applied before validation so every kind is runnable out of
    the box; a parameter in ``required`` has no safe default and must be
    supplied by the caller (a search query cannot be invented).
    """

    kind: str
    bounds: dict[str, tuple[float, float]] = field(default_factory=dict)
    text_params: tuple[str, ...] = ()
    required: tuple[str, ...] = ()
    defaults: dict[str, Any] = field(default_factory=dict)
    default_weight: float = 0.0

    def validate(self, params: dict[str, Any]) -> dict[str, Any]:
        supplied = {**self.defaults, **params}
        unknown = set(supplied) - set(self.bounds) - set(self.text_params)
        if unknown:
            raise ValueError(f"{self.kind}: unknown parameters {sorted(unknown)}")
        cleaned: dict[str, Any] = {}
        for name in self.required:
            if name not in supplied:
                raise ValueError(f"{self.kind}: missing parameter {name!r}")
        for name, low_high in self.bounds.items():
            if name not in supplied:
                continue
            value = supplied[name]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{self.kind}: {name!r} must be a number")
            low, high = low_high
            if not low <= value <= high:
                raise ValueError(f"{self.kind}: {name!r} must be within {low}..{high}")
            cleaned[name] = value
        for name in self.text_params:
            if name not in supplied:
                continue
            value = supplied[name]
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{self.kind}: {name!r} must be a non-empty string")
            cleaned[name] = value.strip()
        return cleaned


ACTION_SPECS: dict[str, ActionSpec] = {
    spec.kind: spec
    for spec in (
        # Scroll the For You feed, dwelling on each video.
        ActionSpec(
            kind="browse_feed",
            bounds={"scrolls": (1, 20), "dwell_min_ms": (800, 30000), "dwell_max_ms": (800, 60000)},
            defaults={"scrolls": 6, "dwell_min_ms": 1200, "dwell_max_ms": 6000},
            default_weight=40,
        ),
        # Stay on the current video for a while, as if watching it through.
        ActionSpec(
            kind="watch",
            bounds={"seconds": (3, 180)},
            defaults={"seconds": 15},
            default_weight=35,
        ),
        # Like the current video, or skip it; the runner rolls the dice.
        # The vendor guidance is 1-2 likes per 10 videos, i.e. 10-20%.
        ActionSpec(
            kind="like",
            bounds={"chance": (0.0, 1.0)},
            defaults={"chance": 0.15},
            default_weight=15,
        ),
        # Search a keyword and dwell in the results, for accounts with interests.
        ActionSpec(
            kind="search",
            bounds={"dwell_ms": (1000, 60000)},
            text_params=("query",),
            required=("query",),
            default_weight=5,
        ),
        # Idle with the tab open; the cheapest way to add wall-clock time.
        ActionSpec(
            kind="pause",
            bounds={"seconds": (5, 300)},
            defaults={"seconds": 25},
            default_weight=5,
        ),
    )
}


def validate_action(kind: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = ACTION_SPECS.get(kind)
    if spec is None:
        raise ValueError(f"unknown action kind {kind!r}")
    return spec.validate(params or {})


def default_weights() -> dict[str, float]:
    return {kind: spec.default_weight for kind, spec in ACTION_SPECS.items() if spec.default_weight}


def normalize_weights(raw: dict[str, Any] | None) -> dict[str, float]:
    """Keep only known kinds and rescale to sum 1.0; empty means defaults."""
    if not raw:
        raw = default_weights()
    weights: dict[str, float] = {}
    for kind, value in raw.items():
        if kind not in ACTION_SPECS:
            raise ValueError(f"unknown action kind {kind!r}")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError(f"weight for {kind!r} must be a non-negative number")
        if value:
            weights[kind] = float(value)
    if not weights:
        raise ValueError("at least one action weight must be positive")
    total = sum(weights.values())
    return {kind: round(value / total, 6) for kind, value in weights.items()}


def _parse_hhmm(value: str) -> time:
    try:
        hour, minute = value.split(":", 1)
        return time(int(hour), int(minute))
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"expected HH:MM, got {value!r}") from exc


@dataclass(frozen=True)
class WarmingPlan:
    account_id: str
    sessions_per_day: int = 2
    session_min_seconds: int = 300
    session_max_seconds: int = 600
    window_start: str = "09:00"
    window_end: str = "23:00"
    cooldown_minutes: int = 180
    timezone: str = "America/Mexico_City"
    weights: dict[str, float] = field(default_factory=default_weights)

    def __post_init__(self) -> None:
        if not 1 <= self.sessions_per_day <= 12:
            raise ValueError("sessions_per_day must be within 1..12")
        if not 30 <= self.session_min_seconds <= self.session_max_seconds <= 3600:
            raise ValueError("session seconds must satisfy 30 <= min <= max <= 3600")
        if not 10 <= self.cooldown_minutes <= 1440:
            raise ValueError("cooldown_minutes must be within 10..1440")
        start, end = _parse_hhmm(self.window_start), _parse_hhmm(self.window_end)
        if start >= end:
            raise ValueError("window_start must be before window_end")
        try:
            ZoneInfo(self.timezone)
        except Exception as exc:  # ZoneInfoNotFoundError is a KeyError, not a ValueError
            raise ValueError(f"unknown timezone {self.timezone!r}") from exc
        object.__setattr__(self, "weights", normalize_weights(self.weights))

    def window(self) -> tuple[time, time]:
        return _parse_hhmm(self.window_start), _parse_hhmm(self.window_end)

    def inside_window(self, moment: datetime) -> bool:
        local = moment.astimezone(ZoneInfo(self.timezone)).time()
        start, end = self.window()
        return start <= local < end

    def session_seconds(self, rng: Any) -> int:
        return int(rng.uniform(self.session_min_seconds, self.session_max_seconds))


# Reasons a decision can return.  ``due`` is the only one that starts a run.
DUE_REASONS = (
    "due",
    "paused",
    "retired",
    "outside_window",
    "daily_cap",
    "cooldown",
    "in_flight",
)


@dataclass(frozen=True)
class DueDecision:
    due: bool
    reason: str

    def __post_init__(self) -> None:
        if self.reason not in DUE_REASONS:
            raise ValueError(f"unknown due reason {self.reason!r}")
        if self.due != (self.reason == "due"):
            raise ValueError("due must be true exactly when reason is 'due'")


def decide_due(
    *,
    account_state: str,
    plan: WarmingPlan,
    now: datetime,
    runs_finished_today: int,
    last_finished_at: datetime | None,
    in_flight: bool,
) -> DueDecision:
    """Answer whether one account should start a session now.

    Pure on purpose: the scheduler only gathers facts and applies the verdict,
    so cadence rules are testable without a clock, a browser or a database.
    """
    if account_state == "retired":
        return DueDecision(False, "retired")
    if account_state == "paused":
        return DueDecision(False, "paused")
    if in_flight:
        return DueDecision(False, "in_flight")
    if not plan.inside_window(now):
        return DueDecision(False, "outside_window")
    if runs_finished_today >= plan.sessions_per_day:
        return DueDecision(False, "daily_cap")
    if last_finished_at is not None:
        elapsed = (now.astimezone(timezone.utc) - last_finished_at.astimezone(timezone.utc)).total_seconds()
        if elapsed < plan.cooldown_minutes * 60:
            return DueDecision(False, "cooldown")
    return DueDecision(True, "due")


def choose_action(weights: dict[str, float], rng: Any, params_by_kind: dict[str, dict[str, Any]] | None = None) -> tuple[str, dict[str, Any]]:
    """Pick the next action kind by weight and validate its parameters.

    A kind only competes when its required parameters were supplied, so an
    action that needs a search query is never chosen for an account with no
    query configured; it is skipped rather than failing mid-session.
    """
    supplied = params_by_kind or {}
    candidates = {
        kind: weight
        for kind, weight in weights.items()
        if kind in ACTION_SPECS and set(ACTION_SPECS[kind].required) <= set(supplied.get(kind, {}))
    }
    if not candidates:
        raise ValueError("no action is satisfiable with the supplied parameters")
    kinds = list(candidates)
    kind = rng.choices(kinds, weights=[candidates[k] for k in kinds], k=1)[0]
    return kind, validate_action(kind, supplied.get(kind, {}))
