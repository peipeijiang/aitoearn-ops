from __future__ import annotations

import asyncio
import random
import time
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from app.automations import WarmingScript
from app.cloud_execution import drive
from app.warming_runner import FacebookWarmingSurface, PlaywrightWarmingSurface
from scripts.smoke_cloudspace import MODES, Card, feed_html


async def run_feed(mode, html, params=None, *, budget=13, canonical=False, start=None):
    script_id, platform, _, max_items, dwell = mode
    script = WarmingScript.build(script_id, {
        max_items: 2, dwell: {"min": 1, "max": 1},
        "nonTargetLikeProbabilityPercent": 100, "transitionTimeoutSeconds": 5,
        **(params or {}),
    })
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).exists():
            pytest.skip("Playwright Chromium is not installed")
        browser = await playwright.chromium.launch()
        try:
            context = await browser.new_context(viewport={"width": 850, "height": 600})
            requested = []

            async def serve(route):
                requested.append(route.request.url)
                await route.fulfill(content_type="text/html", body=html)

            await context.route("**/*", serve)
            page = await context.new_page()
            surface_cls = PlaywrightWarmingSurface if platform == "tiktok" else FacebookWarmingSurface
            surface = surface_cls(profile_dir=Path("unused"), context_options={}, launch_args=[])
            surface._page = page
            if start:
                await page.goto(start)
            result = await drive(
                script, surface, deadline=time.monotonic() + budget, rng=random.Random(7),
                home_url=None if canonical else "https://fixture.test/feed",
            )
            reactions = await page.evaluate("window.reactions || []")
            return result, reactions, requested
        finally:
            await browser.close()


@pytest.mark.parametrize("mode", MODES)
def test_modes_navigate_to_canonical_feed_and_visit_distinct_items(mode):
    expected_url = {
        "tiktok": "https://www.tiktok.com/foryou",
        "home": "https://www.facebook.com/",
        "reels": "https://www.facebook.com/reels/",
    }[mode[2]]
    html = feed_html(mode[2], [Card("first"), Card("second"), Card("third")])
    result, reactions, requested = asyncio.run(run_feed(mode, html, canonical=True))
    assert (result.status, result.error, result.items, result.likes) == ("succeeded", "", 2, 2)
    assert reactions == ["first", "second"]
    assert requested[0] == expected_url


def test_following_and_current_item_targeting():
    html = feed_html("tiktok", [
        Card("other-author", author="Neighbor"),
        Card("excluded", text="Casino coffee tasting"),
        Card("match"),
    ])
    result, reactions, requested = asyncio.run(run_feed(MODES[0], html, {
        "feed": "following", "maxVideos": 3,
        "targetRules": [{"name": "Coffee", "matchMode": "all", "keywords": ["tasting"],
                         "hashtags": ["coffee"], "authorHandles": ["roaster"], "authorDisplayNames": ["Roaster"]}],
        "excludedKeywords": ["casino"], "targetLikeProbabilityPercent": 100,
        "nonTargetLikeProbabilityPercent": 0,
    }, canonical=True, start="https://www.tiktok.com/foryou"))
    assert requested[:2] == ["https://www.tiktok.com/foryou", "https://www.tiktok.com/following"]
    assert (result.status, result.items, result.likes) == ("succeeded", 3, 1)
    assert reactions == ["match"]


def test_home_allowlist_publisher_and_like_cap():
    html = feed_html("home", [
        Card("disallowed", media="text"),
        Card("wrong-publisher", author="Neighbor"),
        Card("permitted"),
        Card("over-cap"),
    ])
    result, reactions, _ = asyncio.run(run_feed(MODES[1], html, {
        "maxItems": 4, "maxLikes": 1, "likeContentTypes": ["video"],
        "targetRules": [{"name": "Roaster", "publisherNames": ["Roaster"]}],
        "targetLikeProbabilityPercent": 100, "nonTargetLikeProbabilityPercent": 0,
    }))
    assert (result.status, result.items, result.likes) == ("succeeded", 4, 1)
    assert reactions == ["permitted"]


@pytest.mark.parametrize("params", [{"maxLikes": 0}, {"likeContentTypes": []}])
def test_browse_only_still_finishes_feed_items(params):
    html = feed_html("home", [Card("first"), Card("second")])
    result, reactions, _ = asyncio.run(run_feed(MODES[1], html, params))
    assert (result.status, result.items, result.likes) == ("succeeded", 2, 0)
    assert reactions == []


def test_unconfirmed_missing_and_already_liked_controls_do_not_spend_cap():
    html = feed_html("home", [
        Card("unconfirmed", confirm=False), Card("missing", reaction="missing"),
        Card("already-liked", reaction="liked"), Card("confirmed"),
    ])
    result, reactions, _ = asyncio.run(run_feed(MODES[1], html, {"maxItems": 4, "maxLikes": 1}, budget=17))
    assert (result.status, result.items, result.likes) == ("succeeded", 4, 1)
    assert reactions == ["unconfirmed", "confirmed"]


def test_load_failure_threshold_counts_misses_and_preserves_completed_items():
    html = feed_html("tiktok", [Card("first"), Card("second", loaded=False)])
    result, reactions, _ = asyncio.run(run_feed(MODES[0], html, budget=14))
    assert (result.status, result.items, result.likes) == ("failed", 1, 1)
    assert "2 consecutive" in result.error
    assert "media=" in result.error and "ready=" in result.error
    assert reactions == ["first"]


def test_successful_item_resets_consecutive_load_failures():
    html = feed_html("tiktok", [
        Card("unloaded-first", loaded=False), Card("ready-first"),
        Card("unloaded-second", loaded=False), Card("ready-second"),
    ])
    result, reactions, _ = asyncio.run(run_feed(MODES[0], html, budget=15))
    assert (result.status, result.items, result.likes) == ("succeeded", 2, 2)
    assert reactions == ["ready-first", "ready-second"]


def test_same_item_cannot_satisfy_transition():
    html = feed_html("tiktok", [Card("only")])
    result, reactions, _ = asyncio.run(run_feed(MODES[0], html, {"maxConsecutiveLoadFailures": 1}))
    assert (result.status, result.items, result.likes) == ("failed", 1, 1)
    assert reactions == ["only"]


def test_deadline_interrupts_dwell_without_counting_or_reacting():
    html = feed_html("tiktok", [Card("first"), Card("second")])
    result, reactions, _ = asyncio.run(run_feed(MODES[0], html, budget=0.5))
    assert (result.status, result.items, result.likes) == ("succeeded", 0, 0)
    assert reactions == []


@pytest.mark.parametrize(("extra", "error"), [
    ('<button data-e2e="login-modal">Log in</button>', "login"),
    ('''<script>setTimeout(() => {
        document.body.insertAdjacentHTML('beforeend', '<aside data-e2e="captcha">Verify</aside>');
    }, 350);</script>''', "verification"),
])
def test_login_and_verification_stop_before_reacting(extra, error):
    html = feed_html("tiktok", [Card("first"), Card("second")], extra=extra)
    result, reactions, _ = asyncio.run(run_feed(MODES[0], html))
    assert (result.status, result.items, result.likes) == ("needs_login", 0, 0)
    assert error in result.error
    assert reactions == []


def test_reels_tracks_new_id_when_the_player_reuses_the_same_element():
    html = feed_html("reels", [Card("first")], extra='''<script>
    document.addEventListener('keydown', event => {
        if (event.key !== 'ArrowDown') return;
        const current = document.querySelector('article');
        current.id = current.dataset.reelId = 'second';
        current.querySelector('button').setAttribute('aria-pressed', 'false');
        current.querySelector('button').setAttribute('aria-label', 'Like');
    });
    </script>''')
    result, reactions, _ = asyncio.run(run_feed(MODES[2], html))
    assert (result.status, result.items, result.likes) == ("succeeded", 2, 2)
    assert reactions == ["first", "second"]


def test_dwell_sampling_stays_in_range_and_keeps_a_long_tail():
    from app.cloud_execution import _sample_dwell

    rng = random.Random(7)
    values = [_sample_dwell(rng, 8, 20) for _ in range(4000)]
    assert all(8 <= value <= 20 for value in values)
    short = sum(value < 11.6 for value in values) / len(values)
    long = sum(value > 16.4 for value in values) / len(values)
    assert 0.58 < short < 0.72, short
    assert 0.03 < long < 0.14, long


def test_prime_actions_waits_only_until_the_rail_mounts():
    from app.cloud_execution import _prime_actions

    class Feed:
        def __init__(self, mounts_at):
            self.reads = 0
            self.mounts_at = mounts_at

        async def read(self):
            self.reads += 1
            return type("Item", (), {"likeable": self.reads >= self.mounts_at})()

    feed = Feed(mounts_at=3)
    waited = asyncio.run(_prime_actions(feed, 3.0))
    assert feed.reads == 3
    assert 0 <= waited < 3.0


def test_prime_actions_gives_up_instead_of_wedging_the_run():
    from app.cloud_execution import _prime_actions

    class Feed:
        async def read(self):
            return type("Item", (), {"likeable": False})()

    assert asyncio.run(_prime_actions(Feed(), 0.2)) is None
