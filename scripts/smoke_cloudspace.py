"""Run all three Cloud Workspace scripts in Chromium against local feed pages.

    .venv/bin/python scripts/smoke_cloudspace.py
"""
from __future__ import annotations

import asyncio
import random
import sys
import tempfile
from dataclasses import dataclass
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import cloudspace


@dataclass(frozen=True)
class Card:
    id: str
    text: str = "Coffee tasting"
    author: str = "Roaster"
    tag: str = "coffee"
    media: str = "video"
    reaction: str = "unliked"
    confirm: bool = True
    loaded: bool = True


def feed_html(kind: str, cards: list[Card], *, extra: str = "") -> str:
    articles = []
    for card in cards:
        if kind == "tiktok":
            attributes = f'data-e2e="recommend-list-item-container" data-video-id="{card.id}"'
            author = f'<a href="/@{card.author.lower()}" data-e2e="browse-username">@{card.author.lower()}</a>'
            author += f'<strong data-e2e="browse-nickname">{escape(card.author)}</strong>'
            caption = 'data-e2e="video-desc"'
            tag_path = "tag"
        else:
            attributes = f'role="article" data-post-id="{card.id}"'
            if card.media == "reel" or kind == "reels":
                attributes += f' data-reel-id="{card.id}"'
            author = f'<h3><a href="/publisher">{escape(card.author)}</a></h3>'
            caption = 'data-ad-preview="message"'
            tag_path = "hashtag"
        media = ""
        if card.media in {"video", "reel"}:
            source = 'data-stream' if card.loaded else ''
            media = f'<video {source} width="280" height="140" autoplay muted playsinline></video>'
        reaction = ""
        if card.reaction != "missing":
            label = "Unlike" if card.reaction == "liked" else "Like"
            pressed = str(card.reaction == "liked").lower()
            confirm = str(card.confirm).lower()
            reaction = (f'<button aria-label="{label}" aria-pressed="{pressed}" data-e2e="like-icon" '
                        f'data-confirm="{confirm}">{label}</button>')
        permalink = (f'<a href="/@{card.author.lower()}/video/{card.id}">open</a>' if kind == "tiktok"
                     else f'<a href="/permalink/{card.id}">open</a>')
        articles.append(f'''
        <article id="{card.id}" {attributes}>
            {author}
            {permalink}
            <p {caption}>{escape(card.text)} <a href="/{tag_path}/{card.tag}">#{escape(card.tag)}</a></p>
            {media}
            {reaction}
        </article>''')
    return '''<!doctype html>
<meta charset="utf-8">
<title>Cloud feed fixture</title>
<style>
    body { margin: 0; background: #191c22; color: #fff; font-family: sans-serif; }
    article { box-sizing: border-box; height: 100vh; padding: 48px; border: 2px solid #56708a; }
    video, button { display: block; margin-top: 12px; }
    a { color: #bde1ff; }
</style>
<main role="feed">''' + "".join(articles) + '''</main>
<script>
    const canvas = document.createElement('canvas');
    canvas.width = 16;
    canvas.height = 16;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#4c60d4';
    ctx.fillRect(0, 0, 16, 16);
    const stream = canvas.captureStream(10);
    setInterval(() => ctx.fillRect(0, 0, 16, 16), 100);
    for (const video of document.querySelectorAll('video[data-stream]')) {
        video.srcObject = stream;
    }
    window.reactions = [];
    document.addEventListener('click', event => {
        const button = event.target.closest('button[data-confirm]');
        if (!button) return;
        window.reactions.push(button.closest('article').id);
        if (button.dataset.confirm === 'true') {
            setTimeout(() => {
                button.setAttribute('aria-pressed', 'true');
                button.setAttribute('aria-label', 'Unlike');
            }, 50);
        }
    });
</script>''' + extra


MODES = (
    ("tiktok-web-warmup", "tiktok", "tiktok", "maxVideos", "watchDurationSeconds"),
    ("facebook-web-home-warmup", "facebook", "home", "maxItems", "dwellDurationSeconds"),
    ("facebook-web-reels-warmup", "facebook", "reels", "maxItems", "dwellDurationSeconds"),
)


async def smoke_mode(root: Path, mode: tuple[str, str, str, str, str]) -> None:
    script_id, platform, kind, max_items, dwell = mode
    expected_url = {
        "tiktok": "https://www.tiktok.com/foryou",
        "home": "https://www.facebook.com/",
        "reels": "https://www.facebook.com/reels/",
    }[kind]
    fixture = feed_html(kind, [Card("first"), Card("second"), Card("third")])
    db = root / "cloud.sqlite3"
    data_dir = root / "data"
    space = cloudspace.create_space(db, name=f"smoke-{kind}", platform=platform)
    space_id = space["id"]
    await cloudspace.start_space(db, data_dir, space_id, manual=False)
    try:
        page = cloudspace.LIVE[space_id].page
        await page.context.set_offline(True)

        async def serve(route):
            if route.request.url == expected_url:
                await route.fulfill(content_type="text/html", body=fixture)
            else:
                await route.abort()

        await page.context.route("**/*", serve)
        execution = cloudspace.create_execution(db, space_id=space_id, script_id=script_id, params={
            max_items: 2, dwell: {"min": 1, "max": 1}, "maxLikes": 1,
            "maxDurationSeconds": 10, "nonTargetLikeProbabilityPercent": 100,
        })
        status = await cloudspace.run_execution(db, execution["id"], data_dir=data_dir, rng=random.Random(7))
        row = cloudspace.get_execution(db, execution["id"])
        assert status == "succeeded" and row["status"] == "succeeded", row
        assert (row["items_done"], row["likes_done"]) == (2, 1), row
        assert page.url == expected_url
        assert await page.evaluate("window.reactions") == ["first"]
        assert await page.locator("#second").evaluate("card => card.getBoundingClientRect().top") == 0
        shot = await cloudspace.screenshot(db, space_id)
        assert shot.startswith(b"\xff\xd8")
        print(f"{script_id} {status}, {row['items_done']} items, {row['likes_done']} confirmed like")
    finally:
        await cloudspace.stop_space(db, space_id)


async def main() -> None:
    with tempfile.TemporaryDirectory(prefix="cloud-space-smoke-") as directory:
        root = Path(directory)
        cloudspace.init_cloud_schema(root / "cloud.sqlite3")
        for mode in MODES:
            await smoke_mode(root, mode)


if __name__ == "__main__":
    asyncio.run(main())
