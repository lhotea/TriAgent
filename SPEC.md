# TriAgent — Design Specification

A daily agent that turns triathlon news into an Instagram post. This document
describes how it works and why it's built this way. For the manual steps needed
to run it, see [SETUP.md](SETUP.md).

---

## 1. Goal and constraints

Publish one Instagram post per day, automatically, optimised for engagement.

Engagement is the target because it's the only lever that moves revenue on this
platform. Instagram does not pay per post. Money comes from affiliate clicks via
the link in bio, from sponsorships priced on engagement, and from Reels bonuses.
Every design decision below serves reach, or serves not breaking.

**Hard constraints discovered in production:**

| Constraint | Consequence |
|---|---|
| Instagram image posts cannot carry audio | Music requires publishing a Reel |
| The Graph API cannot use Instagram's music library | Audio must be baked into the file, and you must own the rights |
| The Graph API fetches media by URL; base64 is rejected | Rendered assets must be publicly hosted before publishing |
| RSS feed URLs rot constantly | Feeds must be overridable without a release, and a dead feed must not kill the run |
| Long-lived tokens expire after 60 days | Refresh must be automated or it will silently break |
| Claude cannot generate images | It chooses the *scene*; a separate provider renders or finds it |
| The card style depends on a condensed typeface | CI installs one; elsewhere it degrades to regular bold |

---

## 2. Pipeline

```
RSS feeds ──► fetch_recent_widening ──► Claude Opus ──► DailyBrief
                                                            │
                    ┌───────────────────────────────────────┤
                    ▼                                       │
          resolve_background (image_query)                  │
           gen ▸ stock ▸ local ▸ none                       │
                    ▼                                       ▼
             render_card (4:5)                      assemble_caption
             render_reel_frame (9:16)                       │
                    │                                       │
                    ▼                                       │
             build_reel (ffmpeg)                            │
                    │                                       │
                    └──────────► gh-pages ◄─────────────────┘
                                    │        (+ review page)
                                    ▼
                            GitHub Pages (public URL)
                                    │
                                    ▼
                     Instagram Graph API (2-step publish)
```

### Stage 1 — News ingestion (`news.py`)

Fetches RSS feeds and returns recent items, newest first, deduplicated by URL.

- **Browser user-agent.** Several publishers return 403 to `python-requests`.
- **Widening window.** Tries 36h, then 96h, then 240h, taking the first that
  yields anything. A quiet news day or a couple of dead feeds degrades to a
  slightly older story rather than a failed run. Normal days stop at the first
  window, so same-day news is unaffected.
- **Governing-body priority.** World Triathlon items are floated to the front
  of the list and marked in the prompt, so the governing body leads whenever it
  has news. Ordering carries the preference — a prompt instruction alone loses
  to a livelier aggregator story sitting higher in the list.
- **Source diversity.** After that, items are round-robined across publishers:
  one from each before any source contributes a second. A plain recency sort
  hands the whole list to whoever posts most often — 220 Triathlon files
  several stories a day where most sources file one, so nine of its items sat
  above everything else and the model, which only ever sees the first dozen,
  had nothing else to choose from. Every feed was reachable; the selection was
  the bug. Recency is preserved within each source, so each publisher still
  leads with its newest story.
- **No repeats, ever.** A ledger of posted URLs (`posted.json` on gh-pages) is
  loaded before fetching and handed down into `fetch_recent` itself. The window
  overlaps by design, so most days the 36h result is largely yesterday's
  stories; widening is precisely the right response to "everything recent has
  been used". Filtering before the model also matters — removing a repeat
  afterwards would discard a brief already built around it.
- **The per-feed cap counts what a feed contributes, not how far down it we
  look.** Slicing the raw entry list before the age and ledger filters made
  widening inert: entry 11 was unreachable at any window, so once a busy feed's
  ten newest stories were all in the ledger that feed was permanently dry and
  the run would fail with "no unused triathlon news found in any time window".
  220 Triathlon supplies most of the real pool, so this was days away rather
  than hypothetical. The cap now applies after filtering, which is what makes
  the widening fallback actually reach deeper.
- **Dates are read in whatever dialect the feed uses.** feedparser's
  `*_parsed` fields are normalised across formats and are tried first. Only
  RFC 822 strings were parsed before, which Atom does not use — it carries ISO
  8601. Every key fell through to the `now()` fallback, so a seven-week-old
  Atom story reported an age of zero hours. That silently disabled the age
  filter and flattened the recency sort for `220triathlon.com/feed/atom`, the
  feed supplying most of the pool, and made widening inert: every item already
  passed every window. The `now()` fallback remains for genuinely undated
  entries, where "assume current" is the only useful guess.
- **A section URL is followed to the feed it advertises.** `triathlon.org/news`
  serves HTML that points at its feed with
  `<link rel="alternate" type="application/rss+xml">` — which is what makes it
  readable without naming a specific feed URL. feedparser parses that tag but
  does not follow it, so the fetch returned zero entries and World Triathlon
  was absent from every post despite being ranked first when present. Exactly
  one hop is followed; a page whose advertised feed is another page is a broken
  source, not an invitation to recurse.
- **Silent feeds are named in the log.** A feed that parses but yields nothing
  is otherwise invisible: production reported "13/14 feeds reachable" while two
  sources supplied every story and the other eleven contributed zero. Naming
  them is what turns a stale `FEEDS` entry into something fixable.
- **Per-feed isolation.** A feed that 404s, times out, or fails DNS is logged
  and skipped. The run continues on whatever is left.
- **Entity decoding.** Feeds deliver typographic punctuation as numeric
  entities ("I&#8217;m"). Decoding happens before tag stripping, so
  double-encoded markup is revealed and removed rather than surviving as
  literal text. Leaving entities encoded leaked into everything downstream —
  the public page, the rendered card, and the model's own prompt.
- **Control-character stripping.** Feed content is untrusted input that is about
  to be placed in a model prompt.

`check_feeds()` backs `--mode feedcheck`, reporting reachability, entry count and
newest-item age per feed, so feed health is diagnosable on demand rather than
discovered through a failed production run.

### Stage 1b — World Triathlon adapter (`worldtriathlon.py`)

`triathlon.org/news` serves an HTML page advertising no feed, so the governing
body never reached a post despite `prioritize()` ranking it first. Its news is
published through a JSON API instead.

**The adapter returns feedparser's shape, not `NewsItem`s.** That is the entire
design. `fetch_recent` already applies the age window, the posted-story ledger,
the per-source contribution cap, source diversity and governing-body priority —
and every one of those has been the site of a real production bug when applied
in the wrong place. A parallel ingestion path would have to re-implement all of
them and would drift. Returning a `FeedParserDict` means an API URL enters at
exactly the same point as an RSS URL and inherits the lot; `news._fetch_feed`
routes on the host and nothing downstream knows the difference.

Entries carry `published_parsed`, not a date string, because `_parse_dt` reads
that first — supplying only a string would route through the RFC 822 fallback
and stamp every article "now", which is precisely the bug that made Atom feeds
ageless.

Two deliberate refusals:

- **An article with no resolvable URL is dropped, not linked by guess.** An
  explicit URL field wins; a slug composes deterministically; a bare numeric id
  does not, and a dead link in the post is worse than one fewer headline.
- **A schema change degrades to zero entries, never an exception.** A
  non-JSON body or an unrecognised envelope behaves like a dead feed, so the
  daily post survives the API changing under it.

A probe confirmed `api.triathlon.org/v1/news` exists as a concept — `401
Unauthorized` with a JSON content type is the API acknowledging it wants a key,
not a wrong URL. **A 401 with no key configured is reported as a state, not a
failure**; exiting non-zero there painted the whole run red and buried the one
action that resolves it. A 401 *with* a key does fail, because that key is
wrong.

That URL still turned out to be wrong, once authenticated: it 404s. World
Triathlon's own documentation (reached via web search, since the docs domain
is as unreachable from this project's development environment as
triathlon.org itself) explains why — **there is no flat "all news" endpoint**.
News is exposed only *scoped*: per event (`/v1/events/{id}/news`) or per
federation, and a federation's own `latest_news` reportedly returns null since
a CMS migration.

**`fetch_api` treats the confirmed `/v1/events` listing as a discovery step**
rather than hardcoding one event_id. It asks what's happening in a rolling
14-day-back/45-day-ahead window, then fetches each of up to `MAX_EVENTS_PER_RUN`
events' own news and merges the results — capped so one run stays a handful of
requests rather than one per event on the calendar. This is also what keeps
the source from going stale the way a single hand-picked event_id would: no
part of it needs manual rotation as the season moves. Any URL that is *not*
the bare `/v1/events` path (a specific event's `/news`, or a future flat
endpoint World Triathlon might add) is fetched and mapped directly instead —
the discovery step is a fallback for the one case that has no simpler answer.

Two failure boundaries matter here specifically because a discovery flow makes
two kinds of request, not one: an auth failure on the events list itself
propagates immediately, since no key will do better on the retry; but a
non-auth failure fetching one event's news (a bad event_id, a timeout) is
logged and skipped, leaving the other discovered events' articles intact — the
per-event equivalent of per-feed isolation for RSS sources.

The field names are confirmed from an actual response, not the docs. The
first deploy of the discovery flow found five real events and ten real
articles on the sample event, but mapped title/url/date to null — the live
`/v1/events/{id}/news` endpoint prefixes its fields (`news_title`,
`news_slug`, `news_entry_date`, `news_excerpt`), a different convention than
the generic "Content API" docs example this was first built from. `TITLE_KEYS`
etc. now try the prefixed names first. One field was deliberately left
unmapped: the same response carries both `news_url` and a distinct
`news_api_url`, and nothing available could yet say which one is a browsable
page — a wrong guess produces a dead link, worse than composing one from
`news_slug`, which is already confirmed correct. `describe()` now prints raw
values for exactly this kind of ambiguous field, so an evidence-backed answer
comes from the next run instead of another guess.

`--mode apicheck` still exists for the day the mapping changes again: for the
discovery endpoint it reports which events were found and maps a sample
article from the first one's news. It runs in the feedcheck workflow. An empty
discovery window (nothing on the calendar nearby) is reported distinctly from
a mapping failure, since printing "add the right key to LIST_KEYS" at someone
whose actual problem is an off-season gap would send them chasing a bug that
isn't there.

---

### Stage 2 — Editorial (`summarizer.py`)

One call to Claude Opus 4.7 with adaptive thinking, structured output enforced
by a Pydantic model (`DailyBrief`).

The system prompt is cached (`cache_control: ephemeral`) and the volatile
headline list goes in the user turn, so repeated same-day runs hit the cache.

The prompt ranks stories by engagement potential rather than newsworthiness —
identification and debate over neutral reporting — and produces:

| Field | Purpose |
|---|---|
| `hook` | The headline set large on the card *and* the first caption line |
| `hook_emphasis` | Substring of `hook` rendered in accent colour — the story's subject |
| `image_query` | The scene the picture should show, as a concrete 3–8 word description |
| `headlines[]` | 3–5 rewritten for Instagram, ranked, juiciest first, each with its `source_url`. The first is the lead story |
| `takeaways[]` | 1–3 facts of the lead story for slide 2, only from its summary — fewer rather than padded |
| `implication` | One sentence for slide 3: what the lead story means for an age-group triathlete |
| `caption_body` | 4–7 paragraphs, one sentence each |
| `engagement_prompt` | A question answerable from experience, not knowledge |
| `hashtags[]` | 6–10 only. A wall of 25 reads as spam. |

The prompt bans hype adjectives, marketing cadence and emoji in the body, and
demands concrete detail — numbers, names, times, money — because that is what
distinguishes the reference accounts from generic brand output.

**What the account may claim** is its own prompt section and overrides style,
because this is a real person's account. No first person anywhere: on 23 Aug the
bot turned a 220 Triathlon writer's "I signed up for an AI training coach..." into
"I hired an AI coach for 8 weeks. Here's what broke." and published it under the
owner's name, so a first-person source is now reported as that writer's
experience. Every name, number, date and result must come from the summaries the
model is shown (700 characters each — takeaways may only use what is shown, and a
thin excerpt invites padding); the implication may point at a decision but adds
no facts and promises no results. The reader is addressed ("your off-season
hour...") only where the story really changes something for them — in this
account's data such hooks drew a reaction in 4 of 10 posts against 6 of 48, which
is suggestive, not conclusive.

Falls back to Sonnet 4.5 if Opus is unavailable.

### Stage 2b — Picture (`imagery.py`)

Claude names the scene; it cannot draw it. `resolve_background` takes
`image_query` and tries, in order: an OpenAI-compatible generation endpoint
(`IMAGE_GEN_API_KEY`), licensed stock search (`PEXELS_API_KEY`), the local
`assets/backgrounds/` directory, then nothing.

A house style suffix (cinematic, low-key, high contrast, no text) is appended to
generation prompts so output suits white type over a dark card, and portrait
sizes are requested to match the photo band.

Nothing in this module raises. A missing key, an outage or a query with no
matches costs the post its picture, not the post.

Stock is worth preferring even where generation is available: the reference
accounts use real photography, and generated images still betray themselves on
human anatomy — which is most of triathlon.

### Stage 3 — Rendering (`image.py`, `video.py`)

The card follows the reference account's system: pure black; the photo is a
full-bleed band across the top ~58%, faded rather than hard-edged into the black
below; a hairline rule with a centred brand mark divides image from text; the
headline then fills the lower half in condensed capitals at the largest size
that fits, with roughly single leading so lines nearly touch. The story's
subject is set in teal against white.

Because the accent span can begin mid-line, the headline is drawn word by word
with per-word colour rather than line by line. Font size is searched *downward*
from 118pt — this look depends on the type being as large as it can be, so the
right size is always the largest that still fits the line budget.

With no photo the layout collapses (a 58% black band above the headline just
reads as empty), so the card switches to a headline-led composition using the
full canvas.

Posts are **Reels** by default (`render_reel_beats`): the hook alone, one beat per
fact, then what it means with an ask to send it on. Followers saw almost all of the
carousels' views while Reels reached strangers, and a new account has no followers to
show a carousel to. Text keeps clear of the bottom 440px and right 150px, which
Instagram covers with its own controls.

Before posting, the token's username must equal `BRAND_HANDLE`: the token decides
where a post lands, and the channel moved off its owner's personal profile.

`POST_FORMAT=carousel` gives **3 slides**, all about the one lead story.
Slide 1 is the lead — photo band plus the two-tone hook. Slide 2 states its facts
(`takeaways`, numbered, with the publication credited). Slide 3 says what it
means for the reader (`implication`) and its footer asks for a save or a send to a
training partner. Keeping the photo to the first slide is deliberate; repeating
one image behind every slide reads as padding.

This replaced a layout where slides 2 and 3 were two *other* stories. The hook
makes a promise, and a swipe that returned a memorial piece and "17 no-bake
Christmas treats" broke it: nothing was worth swiping for or keeping, and 58
carousels earned no saves. The older layout remains as the fallback for a brief
without takeaways, and for any slide beyond the lead story's own three
(supporting stories, in rank order).

The brand mark is the real logo from `assets/images/logo.png`. That file is
RGBA but fully opaque — the mark sits on a dark plate — so pasting it straight
onto the black card would show a rectangle. Luminance supplies the alpha
instead (the histogram separates cleanly: ~95% of pixels are plate at ≤41, the
mark sits above 100), and the crop takes only the dominant shape so the
artwork's decorative corner sparkle doesn't push the mark off-centre. The card's
accent colour is sampled from the logo's own mint.

- `render_slides` → N × 1080×1350 PNG (the carousel)
- `render_card` → 1080×1350 PNG (slide 1, also used for single-image posts)
- `render_reel_frame` → 1080×1920 PNG, composed at Reel dimensions rather than
  letterboxed, and keeping the top/bottom 15% clear of Instagram's UI overlay
- `build_slideshow` → ffmpeg sequences the slides at 1080×1920 with a gentle
  per-slide zoom, H.264+AAC, `+faststart`

Music lives in `assets/music/`, one track chosen per day from the date so
retries don't swap it. Empty directory means a silent Reel. This is the only
route to a post with both several stories and sound: Instagram permits audio on
video alone, so the carousel's slides are sequenced into a Reel rather than
posted as separate images.

Local photos in `assets/backgrounds/` act as the last fallback before "no
picture", selected deterministically by date. Whatever the source, images used
behind body text are darkened, blurred and scrimmed — they are a backdrop, not
the subject. Local photos are user-supplied deliberately: putting a publisher's
press image into a monetized post is a rights problem, and that isn't a decision
this code should make on someone's behalf.

### Stage 4 — Caption assembly (`monetization.py`)

Hook → body → engagement prompt → CTA → optional affiliate line → one closing
line asking the reader to save the post, send it to a training partner and follow
→ hashtags, with blank lines throughout. The body arrives already split into
one-sentence paragraphs, matching the reference's airy rhythm. The closing ask is
a single line because saves and sends are what Instagram weighs most, and a
fourth separate prompt after the question and the link would dilute it.

The CTA never promises what isn't configured: no "gear picks" without affiliate
URLs, no empty `()` without a brand handle. Captions are capped at Instagram's
2200 characters, trimming hashtags first.

### Stage 5 — Hosting (`review.py` + workflow)

The Graph API fetches media by URL, so assets are pushed to a `gh-pages` branch
and served by GitHub Pages.

The same branch carries a **review page** — the card, links to the actual source
articles, and the caption behind a collapsed section. This exists for two
reasons: the post's CTA sends people somewhere for "full stories", so that
destination must actually contain them; and if API publishing is ever
unavailable, the day's work is still usable by hand.

Assets are published under **dated filenames** (`daily-2026-08-09.png`). A
stable filename is a correctness bug rather than an untidiness: the URL handed
to Meta never changes, so the CDN in front of Pages can answer with the previous
day's bytes and Instagram posts the wrong picture. Distinct URLs remove the
possibility, and leave a dated archive behind.

Story links on the review page follow the model's ranking, not recency. That
distinction is load-bearing: the page used to list the most recent items, while
the model picks the lead story by engagement — so the story the headline was
about could be missing from its own list. Each headline now carries the
`source_url` it came from, validated against the fetched items.

The review page is the **link-in-bio destination**, so it is public and shows
only the card and the day's stories. It previously also displayed the caption,
which made sense while it doubled as an operator page for posting by hand; a
reader arriving from the post has no use for that post's raw caption. The
caption is still written to `caption.txt` and uploaded with the artifacts. Instagram strips URLs
from captions, so the bio link is the only clickable path off a post — it has to
be set manually on the profile, which the API cannot do.

### Stage 6 — Publishing (`publisher.py`)

Two-step container flow: `POST /media` → poll `status_code` → `POST /media_publish`.
Carousels take three stages: a child container per image (`is_carousel_item`),
a parent collecting them (`media_type=CAROUSEL`), then publish. The caption goes
on the parent only.

- **Image**: ~60s polling. **Reel**: ~300s, because Meta must download and
  transcode the file.
- `wait_for_image` polls the public URL before handing it to Meta, and reports
  the last HTTP status on timeout. A 404 and a slow CDN need opposite fixes.
- Two auth paths via `IG_API_MODE`:
  - `instagram_login` (default) → `graph.instagram.com`, no Facebook Page
  - `facebook_login` → `graph.facebook.com`, requires a linked Page

### Stage 7 — Token refresh (`refresh-token.yml`)

Weekly `GET /refresh_access_token` resets the 60-day expiry, then writes the new
value back via `gh secret set`. Masked with `::add-mask::` on capture. Weekly is
deliberate overkill — the token would need to miss ~8 runs to lapse.

---

## 3. Execution modes

Build and publish are separate so the two-step workflow (render → host → post)
doesn't regenerate content between steps. Running the full pipeline twice would
produce a different caption than the one already baked into the rendered image.

| Mode | Does |
|---|---|
| `build` | Fetch, summarise, render, write caption + review page. No posting. |
| `publish` | Read prebuilt assets from disk and post. Skips cleanly if unconfigured. |
| `full` | Both in one process (`--dry-run` to skip posting) |
| `whoami` | Print account id + username. Verifies the token. |
| `feedcheck` | Per-feed reachability report |
| `refresh` | Refresh the token; new token on stdout, status on stderr |

---

## 4. Failure design

Every external dependency here has failed at least once in production. The
design assumes that continues.

| Failure | Behaviour |
|---|---|
| One feed dead | Logged, skipped, run continues |
| All feeds dead | Widening window, then a clear error naming `feedcheck` |
| Claude unavailable | Falls back to Sonnet |
| Instagram not configured | Publish skips with exit 0 — an unconfigured account should not produce a daily failure email |
| Instagram configured but failing | Fails loudly |
| Image URL unreachable | Polls, then reports the actual HTTP status |
| ffmpeg missing | Clear error naming `POST_FORMAT=image` as the way out |
| Audio file missing | Warns, encodes a silent Reel |

The distinction between "not configured yet" and "configured but broken" is
deliberate. A run that fails daily for a known reason trains you to ignore
failure emails, which then hides the real one.

---

## 4b. Verified in production

Run #123 (2026-08-09), end to end, 82 seconds:

```
fetched 11 items; 13/14 feeds reachable (window 36h)
summarizing 11 items with claude-opus-4-7
brief built: 5 headlines, 8 hashtags
stock photo for 'woman deadlifting barbell in gym' by Willie Reese
rendered card to assets/daily.png (headline 102pt)
```

The headline landing at 102pt against a 118pt ceiling confirms both the
condensed face and the downward size search behaved as designed.

Run #121 published successfully to Instagram (`media_id=18082672631692674`).

---

### Stage 8 — Measurement (`insights.py`)

A daily post produces one data point a day, so without recorded numbers every
change to the hook, format or question stays a hunch for months. `--mode
insights` pulls per-post metrics and upserts them into a CSV published to
gh-pages.

Column choices follow from what actually drives distribution:

- **saves and shares** weigh far more than likes, and separate a post people
  keep from one they scroll past
- **engagement rate** (interactions ÷ reach) is the comparable number; raw
  counts mostly track how many followers existed that week
- **follows** attributes new followers to the post that earned them
- **hook** is the first caption line, so a row reads as "this sentence produced
  these numbers"
- **published_hour_utc / weekday** exist because a fixed posting time cannot be
  evaluated from its own data: every post shares the hour, so nothing separates
  a good slot from a bad one. Recording it means a future rotation across
  candidate hours has history to compare against

Rows are upserted by `media_id`, not appended: insights keep moving for days
after publishing, so re-polling has to correct a row rather than duplicate it.
The workflow pulls the published CSV before collecting, since the merge can
only upsert over rows it can see.

Metric availability varies by media type, account and creation date — Meta
retired `impressions` and `plays` for newer posts — and one unsupported metric
fails the whole call, so the request degrades to a core set. Nothing here
raises: losing a day of numbers must not affect posting.

#### Stage 8b — Audience (`account.py`)

Per-post numbers say which posts did well; they cannot say whether the audience
is growing, which is what the posts are for. Over the 90 days to 20 Oct the
Instagram dashboard showed +0 net followers (6 follows, 6 unfollows) across 58
automated posts and 151 followers — and nothing in the repo could have shown it.
`--mode insights` therefore also writes `account.csv`, one row a day.

- **Raw snapshots, derived changes.** The 7- and 30-day change is computed when
  read, so a skipped day costs a gap rather than a wrong delta in the file.
- **Trailing 7 days for the flow metrics.** A day's reach here is a few dozen
  people; a window also sidesteps whichever day boundary the API uses.
- **Blank, never zero.** Meta answers an uncomputable metric with an empty array.
- **The non-follower share of reach and views** is the growth number: feed posts
  were seen almost only by existing followers, Reels reached strangers.
- **Follower count is dependable; the Insights metrics are best-effort.** The
  count is a plain profile field. Metric and breakdown names could not be checked
  against Meta's reference from the development environment (the host is
  unreachable there), so both spellings of the breakdown are tried, one metric
  per request, and the run summary names whichever were refused.
- It runs after the per-post collection and cannot fail the run or cost it.

### Stage 8c — Schedule (`schedule.py`, `daily-post.yml`)

GitHub starts scheduled runs late: over 47 posts the median start was 3.0h after
the cron time (p90 4.8h, worst 8.3h), so half the posts went out after 22:00
Zurich time, outside every window in which followers are active, and every post
shared the same late slot so the data could never say whether the hour mattered.

So the cron is a *start* signal. The run starts early, builds, and holds until
`PUBLISH_AT` before publishing; a `gate` job skips non-posting days (`POST_DAYS`).
The arithmetic lives in Python rather than shell because the Python/YAML seam has
failed three times already and daylight-saving subtraction is where a shell bug
would hide longest — both clock-change days are tested.

Holding for hours creates hazards that did not exist when build-to-publish took
minutes, each handled deliberately:

- **gh-pages has two writers** (`daily-post` and `collect-insights`). Every write
  by `daily-post` now happens after the wait, and the ledger push re-syncs and
  retries. Without that the push is rejected *after the post is live*, leaving the
  story unrecorded and free to be posted again — verified against a local bare
  repository with the original script.
- **Two live runs must not overlap**, or both would pick the same stories. A
  concurrency group queues them; dry runs get their own group.
- **A bad variable must fail early.** `POST_DAYS`, `POST_TZ` and `PUBLISH_AT` are
  validated at the gate, hours before a post is due.
- The wait is capped (5h) so the run always has time to publish inside GitHub's
  6-hour job limit; every other step keeps its own short timeout, so a hung
  checkout or install cannot hold the concurrency group for hours.
- **A run delayed past local midnight is skipped** (`started_before_cron`): a run
  that begins earlier in the local day than its own cron's time is the previous
  day's, and would read as the next weekday, publish at dawn, and be followed by
  that day's own run. The gate checks it at the start and the wait step checks it
  again, because a run can cross midnight while building. The comparison is
  against the triggering cron (`github.event.schedule`), not the slot: a rule based
  on how far away the slot is skipped *every* run for anyone whose cron-to-slot
  span exceeded its limit (America/Chicago at the default slot, for one). A cron
  the code cannot read lets the run through; a check that cannot be made must not
  become a missed post.
- **Published names are unique per build.** Date-only names meant two publishes on
  one date shared URLs, and `wait_for_image` only asks whether the URL answers 200,
  which the earlier run's file does while Pages still serves the old bytes. The
  build now chooses a tag (date and time) once, stores it in `post-tag.txt`, and
  publish reads it back — which also stops a run that holds past 00:00 UTC from
  looking for the next day's names.

#### gh-pages writes (`.github/scripts/ghpages.sh`)

Independent review found one root cause behind several hazards. Every step that
touched gh-pages ran `git fetch origin gh-pages || true` and then asked whether
the remote ref existed, which cannot tell "the branch does not exist yet" from
"GitHub could not be reached". A network blip was read as a first run: the ledger
was treated as empty (stories repeat), CSV history was rebuilt from nothing and
published over the real one (59 rows became 1), or a worktree was based on a ref
cached hours earlier and the push was rejected so the post never went out.

All of those steps now share one helper. `git ls-remote --exit-code` separates the
three cases (exists / does not exist / unreachable), and only "does not exist" may
mean a first run. Writes go through `gh_pages_commit_and_push`, which re-syncs to
the remote's latest state on every attempt and re-applies the step's own files, so
a rejected push retries instead of failing after the post is live. Beyond that:

- The ledger is recorded by **merging into** the published one (`merge_ledger`),
  never by copying the run's file over it; a corrupt published ledger is refused,
  not overwritten.
- The CSVs only ever gain rows, so a candidate with fewer lines than the published
  file is refused — that means history was lost on the way.
- If recording fails the post is already live, so the error says so and lists the
  stories; the instinctive "re-run failed jobs" would publish again.
- The helper checks every command's exit status explicitly. Bash disables `set -e`
  inside a function called as an `if` condition, which would otherwise swallow a
  refusal and report "nothing to change".

A second review found one bug in the helper itself: with no remote branch yet, a
failed first push left an unpushed local commit, and the next attempt saw "nothing
staged" and reported success. "Nothing to change" now counts only when level with
a branch that exists. The apply functions also run where errexit is off, so each
of their commands is checked explicitly.

Verified by running the real `run:` scripts against a local bare repository with
injected failures (transient and permanent fetch errors, rejected pushes including
on a first run, a remote that moved mid-run, a corrupt ledger).

Known limitation, not addressed here: the bounds on `headlines` (3-5) and
`hashtags` (6-10) are, like the ones removed from `takeaways`, checked by Pydantic
after the model has answered, because the structured-output API cannot enforce
them. A bad count would raise and cost the post. It has not happened in roughly
70 runs, so it was left alone rather than widening this change.

---

### Stage 9 — Story history (`history.py`)

Stories are marked used **only after a post is live**. Build writes a pending
list; a successful publish commits it. Marking at build time would burn stories
whenever publishing failed later in the run — and publishing has failed for
image hosting, credentials and API quirks over this project's life.

The ledger is unbounded, which is deliberate. "Never repeat" means never, and
at roughly five URLs a day a decade of history is still a small file.

**The ledger only works if it survives the run**, and for three days it did
not. Posts on 15–17 August repeated because `posted.json` never reached
gh-pages: the ledger shipped after the 15th, the 16th's write died on a
worktree collision, and the 17th therefore started from an empty ledger and
filtered nothing. Every step reported success throughout. Two guards close
that gap:

- The fetch stages to a temp file and moves it into place only on success.
  Redirecting straight into the target created the file *before* `git show`
  ran, so a failure left a 0-byte ledger — indistinguishable from a genuine
  first run, and it repeats every story with nothing looking wrong. A ledger
  that exists but will not parse now fails the run loudly; a missed day is
  recoverable, an unnoticed stream of duplicates is what this mechanism exists
  to prevent. (`load_used` still degrades to empty, which is the right
  behaviour for the library — the workflow is where the distinction between
  "absent" and "broken" can actually be made.)
- A post-publish step re-fetches gh-pages and asserts every pending URL is
  present in the remote ledger, naming any that would repeat tomorrow. The
  test suite cannot see across the Python/YAML seam, and that seam has now
  broken three times — dated files never copied (run #125), the worktree
  collision (run #133), and this. Asserting the end state on the remote is
  the only check that spans it.

---

## 5. Costs

- **Claude**: ~4k input + ~1k output per run, roughly $0.05/day at Opus pricing.
  System prompt caching reduces repeated same-day runs.
- **GitHub Actions / Pages**: free at this volume.
- **Instagram API**: free.

---

## 6. Known limitations

- **Reels published via API carry no trending-audio signal.** Picking a sound in
  the app gets a reach boost this cannot replicate. This is a platform
  limitation, not something the code can work around.
- **Generated images are not Claude's work.** Claude picks the scene; an
  external provider renders it, at that provider's cost and quality.
- **The condensed typeface is environment-dependent.** CI installs
  `fonts-dejavu-extra`; on a machine without a condensed face the headline
  falls back to regular bold and reads noticeably wider.
- **One story per card, but the caption still references several.** The card is
  now single-story like the reference; the reference achieves depth with
  carousels, which this does not yet produce.
- **The slowtwitch feed path is unverified** — see the comment in `config.py`.
- **Model-supplied source urls are validated, not trusted.** Each headline
  carries the url it came from; any url not present in the fetched items is
  dropped rather than published, because a fabricated link is worse than a
  missing one. Dropped entries are backfilled from the fetched items.
