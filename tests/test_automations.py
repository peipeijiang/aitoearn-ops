"""The scripts and their numbers come from the vendor's own schema payload.

``app/presets/rpa_scripts.json`` is that payload verbatim, so these tests pin two
different things: (a) the values the vendor ships today, and (b) that our
validator enforces the ranges the schema declares instead of ranges we invented.
"""
from __future__ import annotations

import json
import random

import pytest

from app import automations, rpa_schema
from app.automations import UnsupportedScript, WarmingScript, build_plan


def test_schema_file_holds_the_three_vendor_scripts() -> None:
    assert rpa_schema.script_ids() == (
        "tiktok-web-warmup",
        "facebook-web-home-warmup",
        "facebook-web-reels-warmup",
    )


def test_tiktok_defaults_are_the_vendor_defaults() -> None:
    d = rpa_schema.defaults("tiktok-web-warmup")
    assert d["feed"] == "for-you"
    assert d["maxDurationSeconds"] == 180
    assert d["maxVideos"] == 20
    assert d["maxLikes"] == 5
    assert d["watchDurationSeconds"] == {"min": 8, "max": 20}
    assert d["targetLikeProbabilityPercent"] == 35
    assert d["nonTargetLikeProbabilityPercent"] == 5
    assert d["transitionTimeoutSeconds"] == 20
    assert d["maxConsecutiveLoadFailures"] == 2
    assert d["targetRules"] == []
    assert d["excludedKeywords"] == []


def test_facebook_defaults_differ_where_the_vendor_differs() -> None:
    home = rpa_schema.defaults("facebook-web-home-warmup")
    assert home["maxItems"] == 20  # not maxVideos
    assert home["maxLikes"] == 3
    assert home["targetLikeProbabilityPercent"] == 30
    assert home["nonTargetLikeProbabilityPercent"] == 3
    assert home["dwellDurationSeconds"] == {"min": 8, "max": 20}
    assert home["likeContentTypes"] == ["reel", "video"]


def test_ranges_come_from_the_schema_not_from_us() -> None:
    schema = rpa_schema.input_schema("tiktok-web-warmup")["properties"]
    assert schema["maxDurationSeconds"]["minimum"] == 10
    assert schema["maxDurationSeconds"]["maximum"] == 21600
    assert schema["transitionTimeoutSeconds"]["minimum"] == 5
    assert schema["maxConsecutiveLoadFailures"]["maximum"] == 5
    assert schema["maxVideos"]["maximum"] == 100
    assert schema["targetRules"]["maxItems"] == 30


@pytest.mark.parametrize(
    "payload, match",
    [
        ({"feed": "for_you"}, "not in"),
        ({"maxDurationSeconds": 5}, "below minimum"),
        ({"maxDurationSeconds": 6}, "below minimum"),
        ({"maxVideos": 101}, "above maximum"),
        ({"maxLikes": -1}, "below minimum"),
        ({"transitionTimeoutSeconds": 4}, "below minimum"),
        ({"transitionTimeoutSeconds": 61}, "above maximum"),
        ({"maxConsecutiveLoadFailures": 0}, "below minimum"),
        ({"maxConsecutiveLoadFailures": 6}, "above maximum"),
        ({"excludedKeywords": ["x"] * 31}, "at most 30 items"),
        ({"targetRules": [{"keywords": ["a"]}]}, "missing required field"),
        ({"targetRules": [{"name": "n", "matchMode": "some"}]}, "not in"),
        ({"maxDuration": 180}, "unknown fields"),
        ({"maxVideos": True}, "expected an integer"),
    ],
)
def test_invalid_payloads_are_rejected_with_the_reason(payload, match) -> None:
    with pytest.raises(rpa_schema.SchemaError, match=match):
        rpa_schema.validate("tiktok-web-warmup", payload)


def test_valid_payload_keeps_the_operators_values_and_fills_the_rest() -> None:
    cfg = rpa_schema.validate(
        "tiktok-web-warmup",
        {"maxLikes": 0, "excludedKeywords": ["赌"], "targetRules": [{"name": "宠物", "keywords": ["cat"]}]},
    )
    assert cfg["maxLikes"] == 0
    assert cfg["excludedKeywords"] == ["赌"]
    assert cfg["targetRules"][0]["matchMode"] == "any"
    assert cfg["maxVideos"] == 20  # default filled in


def test_zero_likes_removes_the_action_instead_of_zero_weighting_it() -> None:
    browse_only = WarmingScript.build("tiktok-web-warmup", {"maxLikes": 0})
    assert browse_only.likes_disabled
    assert "like" not in browse_only.weights()
    assert WarmingScript.build("tiktok-web-warmup").weights()["like"] == pytest.approx(25.0)


def test_like_decision_is_a_probability_not_a_quota() -> None:
    script = WarmingScript.build("tiktok-web-warmup")
    rng = random.Random(0)
    hits = sum(script.decide_like(targeted=True, rng=rng) for _ in range(20000))
    assert 0.33 < hits / 20000 < 0.37  # 35 %
    rng = random.Random(0)
    hits = sum(script.decide_like(targeted=False, rng=rng) for _ in range(20000))
    assert 0.04 < hits / 20000 < 0.06  # 5 %


def test_disabled_likes_never_fire_whatever_the_probability() -> None:
    script = WarmingScript.build("tiktok-web-warmup", {"maxLikes": 0, "targetLikeProbabilityPercent": 100})
    assert script.decide_like(targeted=True) is False


def test_facebook_media_types_gate_likes() -> None:
    script = WarmingScript.build("facebook-web-home-warmup", {"targetLikeProbabilityPercent": 100})
    assert script.decide_like(targeted=True, media="reel") is True
    assert script.decide_like(targeted=True, media="text") is False


def test_facebook_is_runnable_and_plans_like_tiktok() -> None:
    # Facebook gained a driver: the surface is chosen by platform, and the plan
    # language is the same.  A logged-out profile fails at open with
    # LoginRequired instead of silently warming a login form.
    assert automations.runnable("tiktok-web-warmup")
    assert automations.runnable("facebook-web-home-warmup")
    assert automations.runnable("facebook-web-reels-warmup")
    plan = build_plan("facebook-web-home-warmup", "warm-fb")
    assert plan.session_min_seconds == 180
    # an id the vendor does not ship is a schema error, not a platform we lack
    with pytest.raises(automations.rpa_schema.SchemaError):
        build_plan("instagram-web-feed", "warm-x")


def test_plan_takes_the_run_length_from_the_script() -> None:
    plan = build_plan("tiktok-web-warmup", "warm-1", sessions_per_day=3)
    assert plan.session_min_seconds == plan.session_max_seconds == 180
    assert plan.sessions_per_day == 3
    assert plan.weights["like"] > 0


def test_overrides_win_over_the_script() -> None:
    plan = build_plan("tiktok-web-warmup", "warm-1", session_max_seconds=300, cooldown_minutes=240)
    assert (plan.session_min_seconds, plan.session_max_seconds) == (180, 300)
    assert plan.cooldown_minutes == 240


def test_runner_params_carry_dwell_rules_and_targeting() -> None:
    params = WarmingScript.build("tiktok-web-warmup").runner_params()
    assert (params["dwell_min_ms"], params["dwell_max_ms"]) == (8000, 20000)
    assert params["max_consecutive_failures"] == 2
    assert params["feed"] == "for-you"
    assert params["excluded_keywords"] == []


def test_schema_file_is_the_vendor_payload_not_a_hand_edit() -> None:
    """A hand-edit shows up as a shape change: every property needs a description."""
    raw = json.loads(rpa_schema.DATA.read_text(encoding="utf-8"))
    for record in raw:
        assert record["version"] >= 1
        props = record["inputSchema"]["properties"]
        assert props, record["key"]
        for name, prop in props.items():
            assert "description" in prop, f"{record['key']}.{name} lost its description"


def test_presets_file_is_packaged_with_the_app():
    """The presets must live outside any .dockerignore'd directory.

    ``data`` is ignored by the image build, so a preset parked under
    ``app/data`` works locally and 500s in the container.
    """
    from app import rpa_schema

    assert rpa_schema.DATA.is_file(), f"missing presets at {rpa_schema.DATA}"
    assert "data" not in rpa_schema.DATA.parts, "presets must not sit under data/"
