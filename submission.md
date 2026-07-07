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

<!-- entries added below as each bug is fixed -->
