# Project 5: Mixtape Bug Hunt — Submission

## AI Usage

I used an AI coding assistant (Claude, in an agentic IDE) throughout navigation and debugging. Specific uses:

1. **Orienting in the service layer.** I pasted each file in `services/` and asked the assistant "what is this module responsible for, and what does each function return?" This produced the first draft of my codebase map's per-file responsibilities. I then verified every claim against the actual code — e.g. the assistant initially described `get_activity_feed` as "recent friends' activity," but reading the docstring and the query showed it is explicitly *not* recency-filtered (no `cutoff`), so I corrected that in the map.

2. **Tracing the notification call chain for Issue #4.** I asked the assistant to "trace what happens when a user rates a song, from the route down to the service, and compare it to what happens when a song is added to a playlist." It correctly identified that `add_to_playlist()` calls `create_notification()` while `rate_song()` never does. I verified this myself by reading both functions line by line and by running a reproduction (rating a song and querying the sharer's notifications — the count stayed at 0).

3. **Verifying an assumption about Issue #3 that turned out to be wrong.** My initial hypothesis (and the assistant's first explanation) was that the `outerjoin(song_tags)` in `search_songs` would return a 3-tag song three times, and that adding `.distinct()` fixes it. When I actually reproduced it against the seeded database, the multi-tag song appeared **once**, and the provided test `test_search_no_duplicates_multi_tag_song` **passed** against the buggy code. I had to course-correct: I asked the assistant specifically "does SQLAlchemy 2.0's legacy `Query.all()` deduplicate rows for a single mapped entity?" and then verified by selecting `(Song.id, song_tags.c.tag_id)` directly — which returned 3 rows — proving the SQL join *does* fan out, but the ORM collapses the entities by identity map. This is documented honestly in the Issue #3 entry below. It was the clearest example in this project of the AI's explanation being plausible but incomplete until I ran the code.

4. **Confirming date/weekday semantics for Issue #1.** I asked "what does Python's `datetime.weekday()` return for Sunday?" (answer: 6) to confirm my reading of the streak condition, then verified with the failing test `test_streak_increments_on_sunday`.

The pattern that worked: **find the suspicious code myself → ask the AI to explain the mechanism → verify by running it.** Asking the AI to guess the bug before reading the code (which I tried once for Issue #3) led somewhere plausible but wrong.

---

## Codebase Map
*(written during orientation, before fixing any bug)*

Mixtape is a Flask + SQLAlchemy JSON API. It uses the **application-factory** pattern (`create_app`) and organizes code into three layers: **routes** (HTTP parsing/response), **services** (all business logic), and **models** (persistence). Every route delegates immediately to a service function; the routes contain no business logic. This is the single most important pattern in the app — if an endpoint misbehaves, the cause is in the service it calls.

### Main files and their roles

- **`app.py`** — The application factory. `create_app(config)` builds the Flask app, configures the SQLite database (`mixtape.db` by default), initializes the shared `db = SQLAlchemy()` object, registers the four blueprints under their URL prefixes (`/songs`, `/playlists`, `/users`, `/feed`), and calls `db.create_all()`. The `db` object is defined here and imported everywhere else, which is why the app must be started with `FLASK_APP=app:create_app flask run` rather than `python app.py` (the latter re-imports the module and double-registers the models).

- **`models.py`** — Defines 6 SQLAlchemy models and 3 association tables:
  - `User` (has `listening_streak`, `last_listened_at`, and a self-referential many-to-many `friends` relationship via the `friendships` table).
  - `Song` (has `shared_by` → the user who shared it; many-to-many `tags` via `song_tags`).
  - `Tag`, `ListeningEvent` (one row per listen, with `listened_at`), `Rating` (unique per user+song), `Playlist`, and `Notification` (has `user_id` = recipient, `notification_type`, `body`, `read`).
  - Association tables: `friendships` (symmetric — the seed inserts both directions), `song_tags`, and **`playlist_entries`** — a join table with extra columns `position` (explicit ordering — songs have a defined position, not just insertion order), `added_by`, and `added_at`.

- **`routes/`** — Four blueprints. `songs.py` (search, get, rate, listen), `playlists.py` (create, get, list songs, add song), `users.py` (profile, streak, notifications), `feed.py` (listening-now, activity). Each handler parses the request, calls one service function, and formats the JSON response.

- **`services/`** — Where all logic (and all five bugs) live:
  - `streak_service.py` — `record_listening_event` creates a `ListeningEvent` and calls `update_listening_streak`, which compares `now.date()` to the user's `last_listened_at.date()` to increment/reset the streak.
  - `feed_service.py` — `get_friends_listening_now` filters friends' `ListeningEvent`s to a recency window (`RECENT_THRESHOLD`) and dedupes to the most recent song per friend. `get_activity_feed` returns the most recent N events with no recency filter.
  - `search_service.py` — `search_songs` matches `title`/`artist` with `ILIKE` over an outer join to `song_tags`.
  - `notification_service.py` — `create_notification` (the shared helper), `add_to_playlist` (adds a song and notifies the sharer), `rate_song` (upserts a `Rating`), and notification retrieval.
  - `playlist_service.py` — `get_playlist_songs` joins `Song` to `playlist_entries` and orders by `position`.

- **`seed_data.py`** — Drops and recreates all tables, then inserts 5 users with friendships, 13 songs (deliberately with 0, 1, and 3+ tags — the 3+-tag songs are what would expose Issue #3), listening events both recent (~10–20 min ago) and old (2h–58h ago), 3 playlists (7 songs each), streak state, and one example "song added to playlist" notification (so the correct notification pattern is visible when investigating Issue #4).

- **`tests/`** — `pytest` suites for streaks, search, and playlists. Several tests already encode the *correct* (post-fix) behavior and fail against the buggy code (e.g. `test_streak_increments_on_sunday`, `test_playlist_returns_all_songs`).

### Data flow trace — sharing/rating a song produces a notification

Take the "notify the sharer" feature, which two actions are supposed to trigger:

1. **Adding a song to a playlist:** `POST /playlists/<id>/songs` → `routes/playlists.py:add_song` parses `song_id` + `added_by` → `notification_service.add_to_playlist(playlist_id, song_id, added_by)`. That function loads the `Song`, `User`, and `Playlist`, appends the song to `playlist.songs`, commits, and — **if the adder is not the original sharer** (`song.shared_by != added_by_user_id`) — calls `create_notification(user_id=song.shared_by, type="song_added_to_playlist", body=...)`, which writes a `Notification` row for the sharer.

2. **Rating a song:** `POST /songs/<id>/rate` → `routes/songs.py:rate` → `notification_service.rate_song(user_id, song_id, score)`. This upserts a `Rating` and commits — **but never calls `create_notification`.** The two flows live in the same file and are meant to mirror each other, which is what makes the asymmetry (Issue #4) visible: the sharer gets told when their song is added to a playlist but not when it's rated.

### Patterns I noticed
- **Route → service delegation** everywhere; no logic in routes.
- **Timezone handling is defensive but inconsistent:** the models store UTC via `datetime.now(timezone.utc)`, but `update_listening_streak` has to re-attach `tzinfo` to `last_listened_at` because SQLite round-trips datetimes as naive. Any date/time bug is worth checking against this.
- **`position` on `playlist_entries`** means ordering is explicit — a good place to look for off-by-one bugs (Issue #5).
- Notifications are only created when the actor ≠ the content owner (the `!=` self-check), a pattern any new notification must copy.

---

## Root Cause Analysis Entries

### Issue #1 — My listening streak keeps resetting (`streak_service.py`)

**How I reproduced it.** Ran the provided suite (`pytest tests/`) against the untouched code. `test_streak_increments_on_sunday` failed: it feeds a listen on Saturday 2024-06-15 (streak → 1) then Sunday 2024-06-16 and asserts the streak becomes 2, but it stayed at **1**. I reproduced it in isolation too: any user who listens on consecutive days where the *second* day is a Sunday sees their streak reset to 1 instead of incrementing.

**How I found the root cause.** Started from the failing test, which pointed at `update_listening_streak`. I read the branch that decides increment-vs-reset (lines 70–76). The increment branch was `elif days_since_last == 1 and today.weekday() != 6:`. I asked myself what `weekday()` returns for Sunday, confirmed it is **6** (Monday is 0, Sunday is 6), and that was the moment it clicked: the extra `and today.weekday() != 6` clause silently excludes Sundays from the "consecutive day" case.

**The root cause.** `datetime.date.weekday()` returns `6` for Sunday. The increment condition required both `days_since_last == 1` *and* `today.weekday() != 6`. So when a user listened yesterday and today happens to be Sunday, `days_since_last == 1` is true but `today.weekday() != 6` is **false**, so the `elif` fails and control falls through to the `else` branch, which sets `user.listening_streak = 1`. The result: every streak that crossed into a Sunday was reset to 1 instead of incremented. There is no rule in the streak spec that treats Sundays specially — the clause was simply wrong. The *correct* behavior needs nothing more than "listened yesterday → increment," because the calendar day of the week is irrelevant to whether two listens are on consecutive days.

**Fix and side-effect check.** Removed the `and today.weekday() != 6` clause so the branch is just `elif days_since_last == 1:`. Side-effect check: I re-ran all five streak tests. Beyond the Sunday case, I specifically confirmed the two branches adjacent to the boundary still behave: `test_streak_resets_after_skipped_day` (a 2-day gap → the `else` still resets to 1) and `test_streak_does_not_double_count_same_day` (`days_since_last == 0` → early return, no change). Both pass, so the fix restored the Sunday case without weakening the genuine reset path.

### Issue #5 — The last song in a playlist never shows up (`playlist_service.py`)

**How I reproduced it.** Seeded the DB and called `get_playlist_songs` on the "Late Night Vibes" playlist, which the seed populates with **7** entries. It returned **6** songs (`Midnight Drive` … `Golden Hour`), missing the 7th. I cross-checked by counting the raw rows in `playlist_entries` for that playlist (`7`), confirming a song exists in the join table but is absent from the returned list. The provided `test_playlist_returns_all_songs` (expects 5, seeds 5) also failed, returning 4.

**How I found the root cause.** This one was fast because the symptom ("last item missing") is a classic slice/off-by-one signature. I opened `get_playlist_songs`, read the query — it correctly joins `Song` to `playlist_entries`, filters by `playlist_id`, and orders by `asc(position)`, so ordering and filtering were fine. The give-away was the very last line: `return [song.to_dict() for song in songs[:-1]]`. The `[:-1]` slice drops the final element of an already-correct list. The function's own docstring says "returns **all** songs," which contradicted the slice — that mismatch is what made me certain this was the cause rather than a query problem.

**The root cause.** The list comprehension iterates `songs[:-1]` instead of `songs`. `songs` is the fully-ordered result of the query; `[:-1]` is a Python slice meaning "everything except the last element." So the query fetched all N songs correctly and the code then deliberately discarded the highest-`position` one before serializing. Because it's a slice and not a query bug, it affected *every* playlist uniformly (always exactly the last-positioned song) — and would silently return `[]` for a 1-song playlist.

**Fix and side-effect check.** Changed `songs[:-1]` to `songs`. Side-effect check: the risky edge case for a slice fix is the empty playlist — I confirmed `test_empty_playlist_returns_empty_list` still passes (an empty query result serializes to `[]` with no `IndexError`), and `test_playlist_returns_songs_in_order` passes, so ordering by `position` is preserved and no duplicate/last element is introduced. I also confirmed the seeded 7-song playlist now returns all 7.

### Issue #4 — Notified when a friend added my song to a playlist, but not when they rated it (`notification_service.py`)

**How I reproduced it.** With seeded data, I picked a song shared by `simone`, had `darius` rate it 5/5 via `rate_song(darius.id, song.id, 5)`, then queried `get_notifications(simone.id)`. The count stayed at **0**. For contrast I ran the working path — adding a song to a playlist *did* create a `song_added_to_playlist` notification for the sharer — confirming the asymmetry described in the issue: playlist-adds notify, ratings don't.

**How I found the root cause.** I traced both flows from their routes. Rating: `POST /songs/<id>/rate` → `routes/songs.py:rate` → `notification_service.rate_song`. Playlist-add: `POST /playlists/<id>/songs` → `routes/playlists.py:add_song` → `notification_service.add_to_playlist`. Both target functions live in the same file, so I read them side by side. `add_to_playlist` ends with an explicit block: `if song.shared_by != added_by_user_id: create_notification(user_id=song.shared_by, notification_type="song_added_to_playlist", ...)`. `rate_song` upserts the `Rating`, commits, and returns — there is **no `create_notification` call anywhere in it.** The moment I confirmed the working path's notify-block had no counterpart in `rate_song`, I knew this was the root cause: as the hint said, it's architectural (a whole missing step), not a typo.

**The root cause.** `rate_song` never notifies anyone. The notification feature is implemented per-action, and the rating action simply omits the notify step that the playlist-add action performs. The correct behavior requires the same "notify the content owner when someone else interacts with their content" step that `add_to_playlist` already models — including the self-interaction guard (`song.shared_by != user_id`) so users aren't notified about rating their own songs.

**Fix and side-effect check.** After the rating commits, I added a block mirroring `add_to_playlist`: `if song.shared_by != user_id: create_notification(user_id=song.shared_by, notification_type="song_rated", body=f"{rater.username} rated your song '{song.title}' {score}/5.")`. `song` and `rater` are already loaded earlier in the function, so no extra queries. Side-effect checks, all verified by running them:
1. **Another user rates → exactly one notification** with the correct body.
2. **The sharer rates their own song → no notification** (the `!=` self-guard fires, matching `add_to_playlist`'s behavior).
3. **The existing playlist-add notification path still fires** unchanged (`song_added_to_playlist`), so I didn't disturb the shared `create_notification` helper — this is the "beyond it-still-runs" check: I exercised the *other* notification code path that touches the same helper and confirmed its output type and count were unaffected.
4. Full `pytest` suite stays green (13 passed).

*Discovered in passing (out of scope):* while side-effect-checking the playlist path, I found that `add_to_playlist` cannot add a song that isn't already in the playlist — `playlist.songs.append(song)` doesn't populate the `NOT NULL` `position` column on `playlist_entries`, raising an `IntegrityError` on commit. This is a real latent bug but is not one of the five listed issues and is unrelated to the rating notification, so I left it untouched to keep this fix targeted.

### Issue #2 — Friends Listening Now shows people from yesterday (`feed_service.py`)

**How I reproduced it.** "Listening Now" should mean *right now* (the last few minutes). The seed inserts recent listens (~10–20 min ago) plus older ones (2h–58h ago). I called `get_friends_listening_now(kenji.id)`. Kenji's friends are `nova` and `aaliya`; `aaliya` has no listen within a day, and `nova`'s most recent listen is **2 hours ago**. The feed returned `nova` — i.e. it presented someone who last listened *2 hours ago* as "listening now." That's the reported bug. (For `nova` herself the bug is masked, because all three of her friends happen to have <20-min-old listens, so the per-friend dedup already picks a fresh event — which is why I chose `kenji` as the reproduction case.)

**How I found the root cause.** Traced `GET /feed/<id>/listening-now` → `routes/feed.py:listening_now` → `feed_service.get_friends_listening_now`. The function computes `cutoff = now - RECENT_THRESHOLD` and filters `ListeningEvent.listened_at >= cutoff`. The logic (filter by cutoff, order by recency, dedupe to one row per friend) is all correct — so the only thing that could make a 2-hour-old event qualify as "now" is the window size. I looked up the module constant: `RECENT_THRESHOLD = timedelta(hours=24)`. A 24-hour window is what let a listen from earlier today (or literally yesterday) count as "listening now."

**The root cause.** `RECENT_THRESHOLD` was `timedelta(hours=24)`. "Friends Listening Now" is meant to show who is *currently* listening, but a 24-hour cutoff admits any listen from the past full day. So a friend whose most recent listen was hours ago — including yesterday evening — passes the `listened_at >= cutoff` filter and is surfaced as active now. The correct behavior needs a window that reflects "now" on the scale of minutes, not a day; the seed's own comments define the intended cohort as "within the past 30 minutes."

**Fix and side-effect check.** Changed `RECENT_THRESHOLD` to `timedelta(minutes=30)`. I verified **both sides of the boundary**: after the fix, `kenji`'s feed is empty (nova's 2-hour-old listen is correctly excluded), while `nova`'s feed still shows all three friends who listened 10/15/20 minutes ago (correctly *kept* — they're inside 30 minutes). Side-effect check on related functionality: `get_activity_feed` deliberately has no recency filter (it returns the most recent N events regardless of age), and it shares the same `ListeningEvent` data. I confirmed `RECENT_THRESHOLD` is referenced *only* by `get_friends_listening_now`, and that `get_activity_feed(nova.id)` still returns its full set of 8 events — so shrinking the window did not accidentally hide older activity where age is supposed to be irrelevant.

### Issue #3 — The same song keeps showing up twice in search (`search_service.py`)

> **Honesty note up front:** unlike the other four, I could **not** reproduce a user-visible duplicate under this environment's SQLAlchemy (2.0.51). I still applied the correct fix and I explain below exactly why the duplicate doesn't surface here — this is the bug where verifying-by-running overturned my initial diagnosis.

**How I tried to reproduce it (and what actually happened).** The seed deliberately includes songs with 3+ tags "to expose Issue #3," so I searched for the 3-tag song `Crown Heights Anthem`. I *expected* three copies. It came back **once**. The provided test `test_search_no_duplicates_multi_tag_song` (which asserts exactly one result and is commented "bug causes it to be 3") also **passed** against the unmodified code. So the reported symptom does not manifest at runtime here.

**How I found the root cause anyway.** `search_songs` does `db.session.query(Song).outerjoin(song_tags, ...).filter(...).all()`. A song with N tags matches N rows in the `song_tags` join, so the underlying SQL result set genuinely fans out. I verified this directly by selecting the join columns instead of the entity: `query(Song.id, song_tags.c.tag_id).outerjoin(...).filter(title ILIKE '%Crown Heights%').all()` returns **3 rows** — proving the join multiplies rows exactly as the bug report implies. The reason the *service* returns one song is that `Query.all()`, when the query targets a **single mapped entity**, deduplicates the returned objects by identity (same primary key → same `Song` instance collapses to one). I confirmed my understanding of this by asking specifically about SQLAlchemy's entity-uniquing behavior and then checking the two queries side by side (`query(Song)` → 1 result; `query(Song.id, tag_id)` → 3 rows).

**The root cause.** The query joins `song_tags` but never de-duplicates at the query level. The join is present only to make tags reachable, but tags aren't even used in the `filter` or the projection (`to_dict` loads tags via the model's own `lazy="subquery"` relationship), so the outer join contributes nothing except row multiplication. The correct result requires distinct songs; the code relies entirely on the ORM's implicit entity-uniquing to hide the fan-out. That implicit behavior is what saves it under SQLAlchemy 2.0 — but the moment the query selected additional columns, used a `yield_per`/streaming path, was rewritten in 2.0 `select()` style with `.scalars()` (which does *not* uniquify without an explicit `.unique()`), or ran on a backend/config without the uniquing, the duplicates would appear exactly as reported. In other words, the code is one refactor away from the reported bug.

**Fix and side-effect check.** Added `.distinct()` to the query so de-duplication is explicit and correct regardless of ORM row-uniquing behavior. Side-effect check: I re-ran the seed and confirmed the raw join still produces 3 rows (the fan-out is real) while `search_songs("Crown Heights")` returns exactly one song; searched a broad term (`"e"`) and confirmed no title appears more than once; verified a no-tag song and a one-tag song each still return once; and confirmed a no-match query still returns `[]`. All search tests and the full suite (13) remain green. Because `.distinct()` on a single-entity query dedupes by the selected `Song` columns, it cannot drop legitimately distinct songs.

---

## Regression Tests

The starter suite already had tests that encode the correct behavior for Issues #1, #3, and #5. The two bugs with **no** coverage — and therefore the two worth adding tests for — were #2 (feed window) and #4 (rating notifications). I added:

- **`tests/test_notifications.py`** — `test_rating_notifies_sharer` seeds a song shared by one user, has a *different* user rate it, and asserts the sharer receives exactly one `song_rated` notification whose body names the rater. **This test fails against the buggy `rate_song`**, which upserted the `Rating` but never called `create_notification`, so the sharer had 0 notifications. I verified this directly: checking out the pre-fix `notification_service.py` and running the test yields `assert 0 == 1`. A companion test, `test_rating_own_song_does_not_notify`, pins the self-guard so the fix can't over-notify.

- **`tests/test_feed.py`** — `test_stale_listen_excluded_from_listening_now` makes a friend whose only listen was **2 hours ago** and asserts they do *not* appear in "Friends Listening Now." **This fails against the buggy 24-hour `RECENT_THRESHOLD`** (the friend appears). I verified it by temporarily restoring `timedelta(hours=24)` and watching the test fail. `test_recent_listen_appears_in_listening_now` (a 5-minute-old listen) guards the other side of the boundary, so the window can't just be shrunk to nothing.

Both new tests pass against the fixed code; the full suite is now **17 passed** (13 original + 4 new).

---

## Commit History (`git log --oneline` on `bugfix/mixtape`)

![git log on bugfix/mixtape](docs/git-log.png)

```
5d4a565 test: add regression tests for rating notifications and feed window
0fc9f41 fix: de-duplicate song search results with distinct()
9820d95 fix: narrow Friends Listening Now window from 24h to 30 minutes
8085d6a fix: notify the song sharer when their song is rated
cbc0027 fix: return all playlist songs instead of dropping the last one
17d61ea fix: increment streak on consecutive days including Sunday
f9e06e2 docs: add codebase map and AI usage section to submission
2dfdeaa Add .gitignore file and update README with setup instructions
7b64551 initial commit
```

Five separate `fix:` commits, one per bug (Issues #1–#5), plus the codebase-map doc commit and the regression-test commit. Each fix message identifies the bug without needing to read the diff.

## Summary

| Issue | Bug | File | Fix |
|-------|-----|------|-----|
| #1 | Streak resets when the week crosses a Sunday | `streak_service.py` | Removed the `today.weekday() != 6` clause from the increment condition |
| #2 | "Listening Now" shows friends from up to a day ago | `feed_service.py` | `RECENT_THRESHOLD` 24h → 30 min |
| #3 | Multi-tag songs can duplicate in search | `search_service.py` | Added `.distinct()` (see honesty note — masked at runtime by ORM entity-uniquing) |
| #4 | Rating a song never notified the sharer | `notification_service.py` | Added a `create_notification` block to `rate_song`, mirroring `add_to_playlist` |
| #5 | Last song in a playlist never shows | `playlist_service.py` | `songs[:-1]` → `songs` |

All five bugs fixed; four (#1, #2, #4, #5) reproduced at runtime and one (#3) fixed with a documented explanation of why it doesn't surface under SQLAlchemy 2.0.51. Regression tests added for the two bugs (#2, #4) the starter suite didn't cover.



