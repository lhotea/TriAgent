from __future__ import annotations

import logging
from typing import List

import anthropic
from pydantic import BaseModel, Field

from .news import NewsItem, is_governing_body

log = logging.getLogger(__name__)


class Headline(BaseModel):
    """One ranked, rewritten headline for the image card and caption."""

    title: str = Field(
        ...,
        description="Punchy 8-12 word headline rewritten for Instagram. No clickbait, no ALL CAPS.",
    )
    one_liner: str = Field(
        ...,
        description="Single sentence (~20 words) explaining why this matters to triathletes.",
    )
    source: str = Field(..., description="Source publication name.")
    source_url: str = Field(
        ...,
        description=(
            "The EXACT url of the source item this headline came from, copied "
            "character-for-character from the list you were given. Do not "
            "shorten, guess or construct it. This is what readers click, so a "
            "wrong url is worse than no headline."
        ),
    )


class DailyBrief(BaseModel):
    """The structured output Claude produces for a day's post."""

    hook: str = Field(
        ...,
        description=(
            "The headline printed large on the image AND the first caption line. "
            "8-14 words. Written to be read in ALL CAPS at poster size, so favour "
            "short punchy words. State the specific claim — name the athlete, race "
            "or brand. Where the story really changes something for the reader, "
            "address them ('your off-season hour...'). Never first person: no I, "
            "my, we or our. No emojis, no clickbait vagueness like 'you won't "
            "believe'."
        ),
    )
    hook_emphasis: str = Field(
        ...,
        description=(
            "An EXACT substring of `hook` — the 2-5 word span rendered in the "
            "accent colour on the image. Pick the specific entity the story is "
            "about (athlete name, race name, brand), not filler words. Must appear "
            "in `hook` character-for-character."
        ),
    )
    image_query: str = Field(
        ...,
        description=(
            "What the post's picture should show, as a short visual description "
            "(3-8 words) of a CONCRETE SCENE — e.g. 'triathlete running out of "
            "surf at dawn', 'road bike wheel close up'. Describe the photograph, "
            "not the topic: no words like 'news', 'analysis' or 'training plan', "
            "and no text, logos, charts or brand names, which image sources "
            "handle badly. It must relate to the lead story."
        ),
    )
    headlines: List[Headline] = Field(
        ...,
        min_length=3,
        max_length=5,
        description=(
            "Ranked by audience value. Most engaging first. The FIRST headline is "
            "the lead story: the hook, takeaways and implication are all about it."
        ),
    )
    # Deliberately not min_length / max_length. The structured-output API cannot
    # enforce a maximum, so a bound here is checked by Pydantic *after* the model
    # has answered — and a fourth takeaway, or none, would then raise and cost the
    # day's post over a field that only decorates slide 2. build_brief clamps to
    # three instead, and an empty list falls back to the older layout. An empty
    # list is also what a thin summary should produce: forcing at least one
    # would push the model to invent a fact.
    takeaways: List[str] = Field(
        ...,
        description=(
            "The facts of the LEAD story, for the second slide: up to three, one "
            "per line, most important first, each under 14 words. Use ONLY facts "
            "stated in that story's summary — names, numbers, dates, outcomes. If "
            "the summary holds fewer than three distinct facts, give fewer — an "
            "empty list is better than padding. Never estimate, round up or infer "
            "a figure. Not first person."
        ),
    )
    implication: str = Field(
        ...,
        description=(
            "For the third slide: one sentence, under 25 words, on what the lead "
            "story means for an age-group triathlete — a decision it changes or "
            "something worth checking. Say 'you' where that is natural. It must "
            "follow from the takeaways, add no new facts and promise no results "
            "('may be worth checking your fuelling plan', never 'will make you "
            "faster'). Not first person."
        ),
    )
    caption_body: str = Field(
        ...,
        description=(
            "4-7 SHORT paragraphs, each ONE sentence, separated by blank lines. "
            "Plain declarative English — state facts and their consequence. No "
            "jargon, no hype adjectives, no emoji. Lead with the concrete detail "
            "(numbers, names), then say what it means for the reader. Each "
            "sentence must stand alone as a line someone could screenshot."
        ),
    )
    engagement_prompt: str = Field(
        ...,
        description=(
            "One question that invites comments (algorithm gold). Keep under 15 words. "
            "Example: 'Who do you think wins Kona this year?'"
        ),
    )
    hashtags: List[str] = Field(
        ...,
        min_length=6,
        max_length=10,
        description=(
            "Only 6-10 — a wall of 25 hashtags reads as spam and the reference "
            "accounts use almost none. Mix two or three broad reach tags "
            "(triathlon, ironman) with specific ones tied to today's stories "
            "(athlete or race names). Lowercase, no # symbol, no spaces."
        ),
    )


SYSTEM_PROMPT = """You are the editorial brain behind a triathlon Instagram account.

The account makes money through affiliate clicks, sponsorships priced on engagement, \
and traffic to a monetized link in bio. Engagement is the only lever that moves any of \
those, so every choice below serves reach.

## The format you are writing for

One story per post. Not a roundup. Pick the single strongest story from the feed and \
build the whole post around it; the rest are supporting material at most.

The hook is printed across the bottom of the image in enormous condensed capitals, \
three lines or so, and it is also the first line of the caption. It has to work at \
poster size and at thumbnail size. Short, hard words beat long soft ones.

The carousel has three slides and all three are about that one story. Slide 1 is the \
hook. Slide 2 is its facts (`takeaways`). Slide 3 is what it means for an age-group \
triathlete (`implication`). Someone who stops at slide 3 should have the whole story \
and something worth keeping, so write the takeaways and the implication as lines a \
reader could screenshot. A swipe has to pay off: never spend a slide on a different story.

## Voice

Write in plain declarative English. State what happened, then state what it means.

Every sentence is its own paragraph. No sentence runs into the next.

Concrete beats abstract every time: numbers, names, distances, times, money. "A 16.8 \
billion dollar chip plant" lands; "a major new investment" does not.

Do not use hype adjectives (incredible, amazing, game-changing, insane), do not use \
emoji in the body, do not use marketing cadence, do not address the reader as "guys" \
or "fam". Never open with "Did you know".

Speak to the reader when the story really does change something for them. "Your \
off-season hour decides next July" is a hook that does; a pro's contract extension is \
not. Use "you" and "your" in the hook and the implication when it is true, and keep the \
story in the third person when it is not. Never force it.

The tone is a well-informed person telling you something interesting over coffee. Not \
a brand. Not a newsletter. Not a press release.

## Choosing the story

Any item from World Triathlon is the sport's governing body reporting on itself: \
results, rankings, qualification, rule changes. When such an item is present it \
leads the post, unless it is trivial housekeeping with no consequence for \
athletes. Those items are listed first in the input and marked, so you will not \
have to hunt for them.

Pick in this order. It comes from how this channel's first 109 posts did against its \
own average at the time:

1. One person and an improbable thing they did or that happened to them. "She learned to \
swim at 47. Then she finished a 70.3." Age-groupers count as much as pros.
2. The awkward question athletes ask each other but not their coach: the body, sex, \
illness, fear, quitting.
3. A situation with two defensible answers: when should a race cancel the swim, when \
should an official pull a struggling athlete.
4. A result, but only for what happened to someone in it, never for the finishing order.

These reached well below average, so use them only when there is nothing else: product \
launches, prices and discounts, race calendars and how-to-watch notices, year-in-review \
lists, sponsorship announcements.

Saves and sends outweigh likes. A story that gives the reader something to keep or to \
forward to a training partner beats one that is merely interesting.

## What you may and may not claim

These rules override style.

Never write in the first person. No "I", "my", "we" or "our" anywhere: hook, caption, \
takeaways, implication. This is a real person's account, and a first-person line claims \
an experience that belongs to someone else. When a source is itself written in the first \
person ("I signed up for an AI coach"), report it as that writer's experience: "A 220 \
Triathlon writer tried an AI coach for eight weeks."

Every name, number, date and result must come from the summaries you were given. Do not \
add detail from memory, do not round a figure up, do not turn "reportedly" into fact. If \
the summary does not say it, the post does not either. When a summary is thin, write \
fewer takeaways rather than padding them.

Takeaways say what the source reports. The implication may point a reader at a decision \
or a thing to check, but it adds no new facts and promises no results: "may be worth \
checking your fuelling plan", never "this will make you faster".

## The question at the end

End with a question a real person would answer in one line. It should be answerable \
from experience, not knowledge — "where does your off-season hour go" beats "who do \
you think wins Kona". Comments compound reach far more than likes."""


# How much of each story's summary the model is shown.
SUMMARY_CHARS = 700

# Use the alias, not a dated snapshot. "claude-sonnet-4-5-20251001" was invalid:
# 20251001 is the Haiku 4.5 snapshot date, so that ID would 404 — and only on
# the fallback path, i.e. exactly when the primary model is already failing.
FALLBACK_MODEL = "claude-sonnet-4-5"


class Summarizer:
    def __init__(self, api_key: str, model: str = "claude-opus-4-7", fallback_model: str = FALLBACK_MODEL):
        self.client = anthropic.Anthropic(api_key=api_key)
        self.model = model
        self.fallback_model = fallback_model

    def build_brief(self, items: list[NewsItem], brand_name: str) -> DailyBrief:
        if not items:
            raise ValueError("no news items to summarize")

        # The takeaways may only use facts that appear here, so a thin excerpt
        # pushes the model toward padding them. 700 characters rather than 400
        # gives the lead story enough to state two or three real facts.
        bullets = "\n".join(
            f"- [{i.source}]{' [GOVERNING BODY]' if is_governing_body(i) else ''} "
            f"{i.title}\n  {i.summary[:SUMMARY_CHARS]}\n  {i.url}"
            for i in items
        )
        user_prompt = (
            f"Brand: {brand_name}\n\n"
            f"Raw triathlon headlines from the last 36 hours (already deduped, newest first):\n\n"
            f"{bullets}\n\n"
            "Produce the structured brief. Pick the 3-5 stories with the highest "
            "engagement potential for an Instagram audience of triathletes and aspirants. "
            "The first headline you rank is the lead story: the hook, the takeaways and "
            "the implication are all about it, and its summary above is the only source "
            "for the takeaways."
        )

        # Common kwargs shared between primary and fallback calls.
        parse_kwargs = dict(
            max_tokens=4096,
            thinking={"type": "adaptive"},
            output_config={"effort": "high"},
            system=[
                {
                    "type": "text",
                    "text": SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[{"role": "user", "content": user_prompt}],
            output_format=DailyBrief,
        )

        log.info("summarizing %d items with %s", len(items), self.model)
        try:
            response = self.client.messages.parse(
                model=self.model,
                **parse_kwargs
            )
        except (
            anthropic.APIConnectionError,
            anthropic.APITimeoutError,
            anthropic.RateLimitError,
            anthropic.APIStatusError,
        ) as exc:
            log.warning("primary model %s failed (%s), trying fallback %s", self.model, exc, self.fallback_model)
            try:
                response = self.client.messages.parse(
                    model=self.fallback_model,
                    **parse_kwargs
                )
                log.info("fallback model %s succeeded", self.fallback_model)
            except (
                anthropic.APIConnectionError,
                anthropic.APITimeoutError,
                anthropic.RateLimitError,
                anthropic.APIStatusError,
            ) as fallback_exc:
                raise RuntimeError(
                    f"both primary ({self.model}) and fallback ({self.fallback_model}) models failed"
                ) from fallback_exc

        brief = response.parsed_output
        if brief is None:
            raise RuntimeError(
                f"structured parse failed; stop_reason={response.stop_reason}"
            )

        # Slides 2 and 3 are an improvement, not the product: normalise what the
        # model gave rather than failing the post over it. The renderer falls back
        # to the older layout for whatever is missing, and the log says so — a
        # silent fallback would hide that the better format is not being used.
        brief.takeaways = [t.strip() for t in brief.takeaways if t and t.strip()][:3]
        brief.implication = (brief.implication or "").strip()
        if not brief.takeaways:
            log.warning("the model gave no takeaways; slides 2-3 use the older layout")
        elif not brief.implication:
            log.warning("the model gave no implication; slide 3 uses the older layout")

        log.info(
            "brief built: %d headlines, %d takeaways, %d hashtags",
            len(brief.headlines),
            len(brief.takeaways),
            len(brief.hashtags),
        )
        return brief
