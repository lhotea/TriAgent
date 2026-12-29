from __future__ import annotations

import datetime as dt
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from .config import ASSETS_DIR, Settings
from .image import (
    REEL_H,
    REEL_W,
    pick_background,
    render_card,
    render_reel_beats,
    render_slides,
)
from .imagery import resolve_background
from .monetization import assemble_caption
from .history import commit_pending, load_used, write_pending
from .news import fetch_recent_widening, prioritize
from .publisher import InstagramPublisher
from .review import render_review_page
from .video import build_slideshow, pick_music
from .summarizer import DailyBrief, Summarizer

log = logging.getLogger(__name__)

# Drop your own licensed photos here; empty means the gradient is used.
BACKGROUNDS_DIR = ASSETS_DIR / "backgrounds"
# Drop licensed audio here; empty means a silent Reel.
MUSIC_DIR = ASSETS_DIR / "music"
# Ledger of stories already posted, and the not-yet-published candidates.
HISTORY_PATH = ASSETS_DIR / "posted.json"
PENDING_PATH = ASSETS_DIR / "pending.json"


@dataclass
class RunResult:
    brief: DailyBrief | None
    caption: str
    image_url: str
    media_id: str | None  # None in dry-run / build-only mode
    # The build's asset tag (see new_tag), so a same-process publish uses the
    # names the build wrote rather than asking the clock again.
    tag: str | None = None


def _today() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


# 2026-10-23-153012 — a date and a time, so the format is checkable.
_TAG_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}$")


def new_tag() -> str:
    """A name for this build's published files, unique to the second.

    A date alone is not enough. Two live publishes on one UTC date — a manual
    run beside a scheduled one, a re-run after a failed publish — would put
    different slides at the *same* URLs, and wait_for_image only asks whether the
    URL answers 200, which the previous run's file does. Pages can keep serving
    the old bytes for minutes after a push (that is the very CDN lag dated
    filenames were introduced to defeat, commit 6bd4fc3), so Instagram could
    ingest yesterday's-run slides under today's caption.

    The tag is chosen once, at build, and stored (see tag_path): the publish step
    is a separate process, and asking the clock again there would give a
    different name if the run held past midnight UTC.
    """
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d-%H%M%S")


def tag_path(settings: Settings) -> Path:
    return settings.image_path.with_name("post-tag.txt")


def read_tag(settings: Settings) -> str | None:
    """The tag the build chose, or None if there isn't a valid one.

    Validated rather than trusted: it ends up in filenames and URLs. None falls
    back to date-only names, which matches how an older build named its files —
    and if it doesn't match, publish's file checks fail loudly.
    """
    path = tag_path(settings)
    try:
        if not path.exists():
            return None
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value if _TAG_RE.match(value) else None


def dated_name(stem: str, suffix: str, when: str | None = None) -> str:
    """Return e.g. 'daily-2026-08-09.png', or 'daily-2026-08-09-153012.png' for a tag.

    Publishing under a stable filename is a real correctness bug, not just
    untidiness: the URL handed to Meta never changes, so the CDN in front of
    GitHub Pages can answer with yesterday's bytes and Instagram will post the
    wrong picture. A distinct URL per post removes any chance of that, and
    leaves a dated archive as a side effect. `when` is a tag from new_tag();
    without one it is today's date.
    """
    return f"{stem}-{when or _today()}{suffix}"


def _asset_url(settings: Settings, filename: str) -> str:
    if not settings.public_image_base_url:
        # Build mode can run without this — it's only informational until publish.
        return f"<unset>/{filename}"
    return f"{settings.public_image_base_url}/{filename}"


def _image_url(settings: Settings, tag: str | None = None) -> str:
    return _asset_url(settings, dated_name("daily", ".png", tag))


def _stories_for_page(brief, items) -> list:
    """Story links for the review page, in the model's ranked order.

    Previously the page listed the most *recent* items, but the model ranks by
    engagement, not recency — so the lead story (the one the headline is about)
    could be absent from its own list. Asking the model for each headline's
    source url fixes that directly.

    Model-supplied urls are validated against the items actually fetched. A url
    that wasn't in the input is dropped rather than published, since a
    fabricated link is worse than a missing one. Anything dropped is backfilled
    from the fetched items so the page is never short.
    """
    by_url = {i.url: i for i in items}
    stories, seen = [], set()

    for h in getattr(brief, "headlines", []):
        url = (getattr(h, "source_url", "") or "").strip()
        if url in by_url and url not in seen:
            seen.add(url)
            item = by_url[url]
            # Prefer the model's rewritten title; keep the real publication.
            stories.append(
                type("Story", (), {"title": h.title, "url": url, "source": item.source})()
            )
        elif url:
            log.warning("dropping headline with unrecognised source_url: %s", url)

    for item in items:
        if len(stories) >= 6:
            break
        if item.url not in seen:
            seen.add(item.url)
            stories.append(item)

    return stories[:6]


def _require_configured_account(publisher: InstagramPublisher, brand_handle: str) -> None:
    """Refuse to post unless the token belongs to the account in BRAND_HANDLE.

    The token decides where a post lands; the handle is only text on it. Moving
    the channel to its own account changes them separately, and any gap between
    the two steps would put the channel's posts on the owner's personal profile.
    """
    expected = brand_handle.strip().lstrip("@").lower()
    if not expected:
        return
    actual = str(publisher.whoami().get("username") or "").lower()
    if actual != expected:
        raise RuntimeError(
            f"IG_ACCESS_TOKEN belongs to @{actual or 'unknown'} but BRAND_HANDLE is "
            f"@{expected}; not posting. Update whichever one is out of date."
        )


def _cover_name(tag: str | None) -> str:
    return f"{dated_name('daily', '', tag)}-cover.png"


def _do_publish(
    settings: Settings, image_url: str, caption: str, tag: str | None = None
) -> str:
    """Shared helper: create publisher, wait for the asset, publish."""
    assert settings.ig_user_id and settings.ig_access_token  # checked by caller
    publisher = InstagramPublisher(
        ig_user_id=settings.ig_user_id, access_token=settings.ig_access_token
    )
    _require_configured_account(publisher, settings.brand_handle)

    if settings.post_format == "carousel":
        urls = [
            _asset_url(settings, f"{dated_name('daily', '', tag)}-{n}.png")
            for n in range(1, settings.carousel_slides + 1)
        ]
        for url in urls:
            log.info("waiting for slide URL: %s", url)
            publisher.wait_for_image(url)
        return publisher.publish_carousel(image_urls=urls, caption=caption)

    if settings.post_format == "reel":
        video_url = _asset_url(settings, dated_name("daily", ".mp4", tag))
        log.info("waiting for video URL to be reachable: %s", video_url)
        publisher.wait_for_image(video_url)
        # The 9:16 opening frame: the 4:5 card would be cropped in the Reels tab.
        cover_url = _asset_url(settings, _cover_name(tag))
        publisher.wait_for_image(cover_url)
        return publisher.publish_reel(
            video_url=video_url, caption=caption, cover_url=cover_url
        )

    log.info("waiting for image URL to be reachable: %s", image_url)
    publisher.wait_for_image(image_url)
    return publisher.publish(image_url=image_url, caption=caption)


def build(settings: Settings) -> RunResult:
    """Fetch news, build brief, render card, write caption next to card.

    This is the expensive side — Claude + RSS happen here. We persist the
    caption to disk so a later publish step can post exactly what was built,
    without regenerating (which would produce a different caption than the
    one already baked into the rendered image).
    """
    settings.require_build_config()
    assert settings.anthropic_api_key  # checked immediately above

    # Chosen once and stored: publish is a separate process, possibly hours later.
    tag = new_tag()
    tag_path(settings).write_text(tag + "\n", encoding="utf-8")

    # A story is never posted twice. The window overlaps by design, so without
    # this the strongest item simply repeats until it ages out.
    used = load_used(HISTORY_PATH)
    if used:
        log.info("%d story url(s) already posted", len(used))

    items = fetch_recent_widening(
        settings.feeds,
        per_feed_limit=10,
        exclude=set(used),
        # The brief needs three headlines, so anything less cannot produce a post.
        min_items=3,
    )
    if not items:
        raise RuntimeError(
            "no unused triathlon news found in any time window. Either the feeds "
            "are unreachable (run `--mode feedcheck`) or everything recent has "
            "already been posted — add more feeds to widen the pool."
        )

    top_items = prioritize(items)[: max(settings.max_headlines * 2, 12)]

    summarizer = Summarizer(api_key=settings.anthropic_api_key, model=settings.model)
    brief = summarizer.build_brief(top_items, brand_name=settings.brand_name)

    seed = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    # Claude chose the scene; resolve_background renders or finds it, falling
    # back through stock search to the local directory.
    background = resolve_background(
        getattr(brief, "image_query", "") or "",
        settings.image_path.with_name("background.jpg"),
        gen_key=settings.image_gen_api_key,
        stock_key=settings.stock_api_key,
        fallback=pick_background(BACKGROUNDS_DIR, seed),
    )

    render_card(
        brief,
        brand_name=settings.brand_name,
        out_path=settings.image_path,
        background=background,
    )

    if settings.post_format == "carousel":
        render_slides(
            brief,
            brand_name=settings.brand_name,
            out_dir=settings.image_path.parent,
            stem=dated_name("daily", "", tag).rstrip("-") or "daily",
            background=background,
            count=settings.carousel_slides,
        )

    if settings.post_format == "reel":
        # Sequence the same slides into video. Instagram allows audio on video
        # only, so this is the only way a post carries several stories AND
        # music — a carousel of images is always silent.
        beats = render_reel_beats(
            brief,
            brand_name=settings.brand_name,
            out_dir=settings.image_path.parent,
            stem="reel_beat",
            background=background,
        )
        if beats:
            frames = [path for path, _ in beats]
            seconds: float | list[float] = [s for _, s in beats]
        else:
            frames = render_slides(
                brief,
                brand_name=settings.brand_name,
                out_dir=settings.image_path.parent,
                stem="reel_frame",
                background=background,
                count=settings.carousel_slides,
                size=(REEL_W, REEL_H),
            )
            seconds = settings.reel_seconds
        settings.image_path.with_name(_cover_name(tag)).write_bytes(frames[0].read_bytes())
        audio = (
            Path(settings.reel_audio)
            if settings.reel_audio
            else pick_music(MUSIC_DIR, seed)
        )
        build_slideshow(
            frames,
            settings.image_path.with_name("daily.mp4"),
            audio_path=audio,
            seconds_per_slide=seconds,
        )

    caption = assemble_caption(
        brief,
        affiliate_urls=settings.affiliate_urls,
        brand_handle=settings.brand_handle,
    )

    caption_path = settings.image_path.with_name("caption.txt")
    caption_path.write_text(caption, encoding="utf-8")

    # Pending, not committed: publishing can still fail, and burning stories on
    # a run that never posted would quietly shrink the pool for nothing.
    spent = brief.headlines
    if brief.takeaways and (
        settings.post_format == "reel" or settings.carousel_slides <= 3
    ):
        # Every slide is the lead story, so only the lead is spent. Marking the
        # runners-up too used 3-5 stories a post for one shown, which is what ran
        # the pool dry in October and December.
        spent = brief.headlines[:1]
    used_urls = {h.source_url for h in spent if h.source_url}
    write_pending(PENDING_PATH, [i for i in top_items if i.url in used_urls])

    # Dated copies are what actually get published; the undated names stay for
    # artifacts and local inspection.
    dated_png = settings.image_path.with_name(dated_name("daily", ".png", tag))
    dated_png.write_bytes(settings.image_path.read_bytes())
    mp4 = settings.image_path.with_name("daily.mp4")
    if mp4.exists():
        mp4.with_name(dated_name("daily", ".mp4", tag)).write_bytes(mp4.read_bytes())

    # Human-postable fallback, and the link-in-bio destination: card, caption
    # and the day's stories as real links. Ordered by the model's ranking so
    # the lead story — the one the headline is about — is always first.
    render_review_page(
        brand_name=settings.brand_name,
        out_path=settings.image_path.with_name("index.html"),
        stories=_stories_for_page(brief, top_items),
        image_name=dated_png.name,
    )
    log.info("caption written to %s", caption_path)

    return RunResult(
        brief=brief,
        caption=caption,
        image_url=_image_url(settings, tag),
        media_id=None,
        tag=tag,
    )


def publish_from_build(settings: Settings) -> RunResult:
    """Publish the already-built card and caption to Instagram."""
    caption_path = settings.image_path.with_name("caption.txt")
    if not caption_path.exists():
        raise RuntimeError(
            f"no prebuilt caption at {caption_path}; run build step first"
        )
    if not settings.image_path.exists():
        raise RuntimeError(
            f"no rendered card at {settings.image_path}; run build step first"
        )

    # The names the build wrote, not whatever the clock says now: the run may
    # have held for hours, across a UTC date change.
    tag = read_tag(settings)

    if settings.post_format == "reel":
        mp4 = settings.image_path.with_name(dated_name("daily", ".mp4", tag))
        if not mp4.exists():
            raise RuntimeError(f"no rendered reel at {mp4}; run build step first")

    if settings.post_format == "carousel":
        for n in range(1, settings.carousel_slides + 1):
            slide = settings.image_path.with_name(f"{dated_name('daily', '', tag)}-{n}.png")
            if not slide.exists():
                raise RuntimeError(f"no rendered slide at {slide}; run build step first")

    settings.require_publish_config()

    caption = caption_path.read_text(encoding="utf-8")
    image_url = _image_url(settings, tag)

    media_id = _do_publish(settings, image_url, caption, tag)
    # The post is live, so those stories are now spent.
    commit_pending(HISTORY_PATH, PENDING_PATH)
    return RunResult(
        brief=None, caption=caption, image_url=image_url, media_id=media_id, tag=tag
    )


def run(settings: Settings, *, dry_run: bool = False) -> RunResult:
    """Full single-process pipeline (build + publish)."""
    result = build(settings)

    if dry_run:
        log.info("dry-run — skipping Instagram publish")
        log.info("caption:\n%s", result.caption)
        if result.brief:
            log.info("brief:\n%s", json.dumps(result.brief.model_dump(), indent=2))
        return result

    settings.require_publish_config()

    media_id = _do_publish(settings, result.image_url, result.caption, result.tag)
    commit_pending(HISTORY_PATH, PENDING_PATH)
    return RunResult(
        brief=result.brief,
        caption=result.caption,
        image_url=result.image_url,
        media_id=media_id,
        tag=result.tag,
    )
