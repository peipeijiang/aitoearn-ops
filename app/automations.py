"""Warming scripts as the vendor defines them, plus the bridge to our plan.

Everything numeric lives in ``app/presets/rpa_scripts.json`` — the verbatim
response of the vendor's own ``/api/v1/cloud-spaces/rpa/scripts``.  This module
adds no constants of its own beyond the mapping into ``WarmingPlan``; if a range
or default needs to change, it changes in that JSON.

What the vendor's scripts actually do, read from the schema's own descriptions
and from the panel:

1. open a feed (TikTok: For You or Following; Facebook: Home or Reels),
2. consume up to ``maxVideos``/``maxItems`` items, dwelling a random
   ``watchDurationSeconds``/``dwellDurationSeconds`` range on each,
3. decide a like per item by probability: ``targetLikeProbabilityPercent`` if
   the item matches a target rule, else ``nonTargetLikeProbabilityPercent``,
   never past ``maxLikes`` confirmed likes, never on an excluded keyword,
4. give up after ``maxConsecutiveLoadFailures`` items that fail to render,
   each waited on for at most ``transitionTimeoutSeconds``,
5. stop at ``maxDurationSeconds`` regardless.

There is no follow, comment, message or publish step anywhere in the schema.
Warming, as shipped, is *consumption with human pacing* — that is the whole
mechanism, and it is why the honest framing is "make the session look like
reading", not "simulate a fan".
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any, Literal

from app import rpa_schema

Platform = Literal["tiktok", "facebook"]

# Which platforms our runner can drive today.  Both are wired; Facebook needs a
# profile that is already signed in — a fresh profile lands on the login wall and
# the workspace reports that instead of pretending to warm.
RUNNABLE_PLATFORMS: tuple[Platform, ...] = ("tiktok", "facebook")


class UnsupportedScript(ValueError):
    """The runner has no implementation for this script's platform yet."""


def script_ids() -> tuple[str, ...]:
    return rpa_schema.script_ids()


def defaults(script_id: str) -> dict[str, Any]:
    return rpa_schema.defaults(script_id)


def platform_of(script_id: str) -> Platform:
    return "tiktok" if script_id.startswith("tiktok") else "facebook"


def runnable(script_id: str) -> bool:
    return platform_of(script_id) in RUNNABLE_PLATFORMS


@dataclass(frozen=True)
class WarmingScript:
    """A validated run configuration for one script."""

    script_id: str
    config: dict[str, Any]

    @classmethod
    def build(cls, script_id: str, payload: dict[str, Any] | None = None) -> "WarmingScript":
        return cls(script_id=script_id, config=rpa_schema.validate(script_id, payload))

    # -- facts the runner needs ------------------------------------------
    @property
    def max_duration_seconds(self) -> int:
        return int(self.config["maxDurationSeconds"])

    @property
    def max_items(self) -> int:
        return int(self.config.get("maxVideos", self.config.get("maxItems", 0)))

    @property
    def max_likes(self) -> int:
        return int(self.config.get("maxLikes", 0))

    @property
    def likes_disabled(self) -> bool:
        return self.max_likes == 0

    def dwell_seconds(self) -> tuple[int, int]:
        """Watch (TikTok) or dwell (Facebook) bounds, whichever the schema uses."""
        block = self.config.get("watchDurationSeconds") or self.config.get("dwellDurationSeconds") or {}
        return int(block.get("min", 8)), int(block.get("max", 20))

    def like_probability(self, targeted: bool) -> float:
        key = "targetLikeProbabilityPercent" if targeted else "nonTargetLikeProbabilityPercent"
        return int(self.config.get(key, 0)) / 100

    def likes_media_type(self, media: str) -> bool:
        """Facebook Home only: the media types the operator allows likes on."""
        allowed = self.config.get("likeContentTypes")
        return True if not allowed else media in allowed

    def decide_like(self, *, targeted: bool, media: str | None = None, rng: random.Random | None = None) -> bool:
        """One like decision.  Excluded keywords are filtered before this call."""
        if self.likes_disabled:
            return False
        if media is not None and not self.likes_media_type(media):
            return False
        roll = (rng or random).random()
        return roll < self.like_probability(targeted=targeted)

    # -- bridge into the warming domain ----------------------------------
    def weights(self) -> dict[str, float]:
        weights = {"browse_feed": 40.0, "watch": 35.0}
        if not self.likes_disabled:
            weights["like"] = 25.0
        return weights

    def plan_overrides(self) -> dict[str, Any]:
        """Session length follows the script's own cap, not a guess of ours."""
        return {
            "session_min_seconds": self.max_duration_seconds,
            "session_max_seconds": self.max_duration_seconds,
            "weights": self.weights(),
        }

    def runner_params(self) -> dict[str, Any]:
        low, high = self.dwell_seconds()
        return {
            "max_items": self.max_items,
            "max_likes": self.max_likes,
            "dwell_min_ms": low * 1000,
            "dwell_max_ms": high * 1000,
            "transition_timeout_seconds": int(self.config.get("transitionTimeoutSeconds", 20)),
            "max_consecutive_failures": int(self.config.get("maxConsecutiveLoadFailures", 2)),
            "feed": self.config.get("feed"),
            "target_rules": self.config.get("targetRules", []),
            "excluded_keywords": self.config.get("excludedKeywords", []),
        }


def require_runnable(script_id: str) -> None:
    if not runnable(script_id):
        raise UnsupportedScript(
            f"{script_id} drives {platform_of(script_id)}; this runner implements {sorted(RUNNABLE_PLATFORMS)} only"
        )


def build_plan(script_id: str, account_id: str, *, sessions_per_day: int = 2, **overrides: Any):
    """A ``WarmingPlan`` whose session length comes from the script's own cap."""
    from app.warming import WarmingPlan

    require_runnable(script_id)
    script = WarmingScript.build(script_id)
    fields = {**script.plan_overrides(), **overrides}
    return WarmingPlan(account_id=account_id, sessions_per_day=sessions_per_day, **fields)
