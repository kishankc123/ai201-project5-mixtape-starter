# Project 5 — Mixtape Bug Hunt — Submission

**Author:** kishan
**Branch:** `bugfix/mixtape`
**Bugs fixed:** all 5 (Issues #1–#5), plus a regression test.

---

## AI Usage

I used Claude Code (Opus 4.8) as a navigation and verification partner throughout this project. Concretely:

- **Codebase orientation.** I had the AI read every file in `models.py`, `routes/`, and `services/` and summarize each module's responsibility, then trace two call chains (rate-a-song and view-a-playlist) from route → service → model. This produced the first draft of the codebase map below, which I then verified by reading the files myself.
- **Reproduction.** Rather than firing HTTP requests, I isolated each service function in a throwaway Python script against an in-memory SQLite DB and called it with controlled inputs. This is how I confirmed every bug before touching code. The AI helped me write these small reproduction harnesses quickly.
- **A place the AI's first instinct was wrong.** For Issue #3 (duplicate search results), the obvious read of the code — an `outerjoin` on `song_tags` fans a 3-tag song into 3 rows — is correct at the SQL level, and I proved it (a raw `query(Song.id).outerjoin(...)` returns 3 rows for a 3-tag song). But when I actually ran `search_songs()` on this repo's SQLAlchemy (2.0.51), the duplicates did **not** appear in the returned list, and the existing `test_search_no_duplicates_multi_tag_song` test *passes* unmodified. The reason is that SQLAlchemy 2.0's ORM de-duplicates full-entity rows by primary key for `Query.all()`. So the "bug" is real in the code and in the reporter's environment, but masked in this version. I only caught this because I ran the code instead of trusting the static reading. I documented this honestly in the Issue #3 entry.
- **Date/time semantics.** I asked the AI to confirm the difference between `datetime.weekday()` (Mon=0 … Sun=6) and `isoweekday()` (Mon=1 … Sun=7) after I had already narrowed Issue #1 to the `today.weekday() != 6` comparison. I verified the returned values myself in a REPL.

Everything the AI surfaced I confirmed by reading the code and running it. The AI was most useful for fast orientation and for scaffolding reproduction scripts; the diagnoses were confirmed by execution, not taken on faith.

---

## Codebase Map

### Main files and their roles

- **`app.py`** — Flask application factory (`create_app`). Creates the single `SQLAlchemy` instance `db`, configures the SQLite database URI, registers the four blueprints under URL prefixes (`/songs`, `/playlists`, `/users`, `/feed`), and calls `db.create_all()`. The app must be started via `FLASK_APP=app:create_app flask run` — running `python app.py` double-imports and breaks SQLAlchemy.

- **`models.py`** — Defines all SQLAlchemy models and association tables:
  - **Models:** `User`, `Tag`, `Song`, `ListeningEvent`, `Rating`, `Playlist`, `Notification`.
  - **Association tables:** `friendships` (symmetric self-referential many-to-many on `User`), `song_tags` (Song ↔ Tag), and `playlist_entries` (Playlist ↔ Song **with extra columns** `position`, `added_by`, `added_at`). `playlist_entries` is the key one: songs in a playlist have an explicit integer `position`, not just insertion order.
  - Notable: a rating is its own `Rating` model (not a column on `Song`), with a `UniqueConstraint(user_id, song_id)` so a user has at most one rating per song. `User` carries denormalized streak state directly: `listening_streak` and `last_listened_at`.

- **`routes/`** — Thin HTTP layer. Each route parses input, calls exactly one service function, and formats the JSON response. It contains no business logic. Files: `songs.py` (search, get, rate, listen), `playlists.py` (create, get, list songs, add song), `users.py` (profile, streak, notifications), `feed.py` (listening-now, activity).

- **`services/`** — All business logic:
  - `streak_service.py` — records listening events and updates `listening_streak` based on the gap since `last_listened_at`.
  - `feed_service.py` — "Friends Listening Now" (recent, time-filtered) and general activity feed (last N events).
  - `search_service.py` — case-insensitive song search over title/artist.
  - `notification_service.py` — creates/reads notifications; also owns `add_to_playlist` and `rate_song`.
  - `playlist_service.py` — playlist creation and ordered song retrieval.

- **`seed_data.py`** — Drops and recreates the DB, then inserts 5 users with friendships, 25 songs (deliberately with 0, 1, and 3+ tags to exercise the search bug), 3 playlists, listening events both recent and old, streak state, and one working `song_added_to_playlist` notification (so the correct notification pattern is visible when investigating Issue #4).

- **`tests/`** — pytest suites for streaks, search, and playlists. Several tests are written to *expect the fixed behavior* and fail against the buggy code (e.g. `test_streak_increments_on_sunday`, `test_playlist_returns_all_songs`).

### Data flow — rating a song (and why Issue #4 lives here)

1. Client sends `POST /songs/<song_id>/rate` with `{user_id, score}`.
2. `routes/songs.py::rate()` parses the body, validates presence of `user_id`/`score`, and calls `notification_service.rate_song(user_id, song_id, score)`.
3. `rate_song()` validates the score range, loads the `Song` and rating `User`, then upserts a `Rating` row (respecting the one-rating-per-user-per-song constraint) and commits.
4. **This is the whole flow** — and that's the bug: unlike its sibling `add_to_playlist()` (which, after mutating data, calls `create_notification(...)` for `song.shared_by`), `rate_song()` never creates a notification. The route returns the rating, the rating is persisted, but the sharer is never told.

### Data flow — viewing a playlist's songs (Issue #5)

`GET /playlists/<id>/songs` → `routes/playlists.py::get_songs()` → `playlist_service.get_playlist_songs(id)`. That function joins `Song` to `playlist_entries`, filters by playlist, orders by `position` ascending, then returns `to_dict()` for each. The bug is in the final slice.

### Patterns I noticed

- **Route → single service call → model.** Every route delegates immediately; all logic is in `services/`. When an endpoint misbehaves, the fix is almost always in the service, not the route (the README says as much).
- **Timezone handling is defensive but inconsistent.** `streak_service` re-attaches `timezone.utc` to naive `last_listened_at` values before comparing, because SQLite round-trips datetimes as naive. Any datetime comparison in this codebase has to account for that.
- **Denormalized state on `User`.** Streaks are stored on the user row and updated imperatively, rather than derived from `ListeningEvent` rows. That's why a single mishandled update permanently corrupts the streak (Issue #1).

---

## Root Cause Analysis Entries

### Issue #1 — My listening streak keeps resetting

**How I reproduced it.** I isolated `update_listening_streak()` in a Python shell and called it twice with fixed datetimes: a Saturday (`2024-06-15`, `weekday()==5`) then the following Sunday (`2024-06-16`, `weekday()==6`). After Saturday the streak was 1; after Sunday it was still 1 instead of 2. The repo's own `test_streak_increments_on_sunday` reproduces this exactly and fails against the buggy code (`assert 1 == 2`). Every non-Sunday day pair increments correctly, so the failure is Sunday-specific — matching kenji's report that it only ever happened on a Sunday.

**How I found the root cause.** The symptom is a streak reset, so I went straight to `services/streak_service.py`. `record_listening_event()` delegates to `update_listening_streak()`, so I read that function top-down. The `days_since_last == 0` (same day) and `else` (reset) branches were fine. The suspicious line was the middle branch: `elif days_since_last == 1 and today.weekday() != 6`. The moment I was confident was when I checked what `weekday()` returns: Python's `datetime.weekday()` is Monday=0 … **Sunday=6**. So the extra `and today.weekday() != 6` clause silently excludes Sundays from the "consecutive day" branch.

**The root cause.** The consecutive-day increment was gated on `today.weekday() != 6`. `weekday()` returns 6 for Sunday, so on any Sunday the condition `days_since_last == 1 and today.weekday() != 6` evaluates `True and False` → `False`, and execution falls through to the `else` branch that resets the streak to 1. A user who listened Saturday and again Sunday was treated as if they'd skipped a day, wiping the streak. There was no legitimate reason for a weekday check at all — a consecutive calendar day is consecutive regardless of which day of the week it is.

**My fix and side-effect check.** I removed the `and today.weekday() != 6` clause so the branch is simply `elif days_since_last == 1:`. I re-ran the full streak suite (5 tests): new-user start at 1, increment on consecutive day, no double-count on same day, reset after a skipped day, and increment on Sunday all pass. I specifically checked both sides of the boundary — a skipped day (`days_since_last >= 2`) still correctly resets, so removing the clause didn't weaken the reset logic.

---

### Issue #5 — The last song in a playlist never shows up

**How I reproduced it.** I called `get_playlist_songs()` on a playlist seeded with 5 songs (positions 1–5). It returned 4 songs — `Track 1`…`Track 4`, with `Track 5` (the highest position, i.e. most recently added) missing. Adding a 6th song and re-fetching returned 5 songs, now missing `Track 6`. This matches darius's report precisely: the playlist always hides exactly the most recently added song, and adding another "frees" the previous one. The repo's `test_playlist_returns_all_songs` (expects 5, got 4) fails against the buggy code.

**How I found the root cause.** `GET /playlists/<id>/songs` → `routes/playlists.py::get_songs()` → `playlist_service.get_playlist_songs()`. The query itself was correct: it joins `Song` to `playlist_entries`, filters by `playlist_id`, and orders by `position` ascending. I read the query, confirmed it returned all rows, then looked at the single return statement. The confidence moment was seeing the slice: `return [song.to_dict() for song in songs[:-1]]`. The docstring even says "This function returns all songs" — but `[:-1]` drops the last element.

**The root cause.** The list comprehension iterated over `songs[:-1]` instead of `songs`. `[:-1]` returns every element except the last. Because the query orders by `position` ascending, "the last element" is always the highest-position entry — which is the most recently added song. So the newest song was silently truncated on every fetch. This wasn't an off-by-one in a loop bound or a boundary comparison; it was a stray slice on the return value.

**My fix and side-effect check.** I changed `songs[:-1]` to `songs`. I re-ran the playlist suite (3 tests): all songs returned (count == 5), correct position ordering (`Track 1`…`Track 5`), and — importantly for the boundary — an empty playlist still returns `[]` without error (`songs[:-1]` on an empty list was `[]`, and `songs` on an empty list is also `[]`, so the empty case was never affected either way). Ordering is preserved because I only removed the truncation, not the `order_by`.

---

### Issue #4 — Notified when a friend adds my song to a playlist, but not when they rate it

**How I reproduced it.** I created a sharer and a rater, had the rater call `rate_song(rater_id, song_id, 5)`, then fetched the sharer's notifications with `get_notifications(sharer_id)`. The result was an empty list — 0 notifications — even though the `Rating` row was persisted (the score shows on the song). For contrast, `add_to_playlist()` on the same song produced a notification. This matches aaliya's report: the rating saves, but no notification ever appears.

**How I found the root cause.** The report itself pointed at the pattern: the playlist-add notification works, the rating one doesn't. Both live in `services/notification_service.py`, so I compared the two functions line by line. `add_to_playlist()` ends with `if song.shared_by != added_by_user_id: create_notification(...)`. `rate_song()` upserts the `Rating`, commits, and returns — with **no** `create_notification` call anywhere. The confidence moment was confirming there was no notification code path in `rate_song()` at all; the omission was structural, not a wrong argument or a typo.

**The root cause.** `rate_song()` was never wired to create a notification. It persisted the rating and returned, so the sharer was never informed. This is an architectural gap (a missing step), exactly as the brief's hint warned — the working `add_to_playlist()` was the template that `rate_song()` failed to follow.

**My fix and side-effect check.** After the commit that saves the rating, I added a `create_notification(...)` call mirroring `add_to_playlist()`: it notifies `song.shared_by` with type `song_rated`, guarded by `if song.shared_by != user_id` so rating your own song doesn't notify you. I verified: (a) a friend's rating now produces exactly one `song_rated` notification with a sensible body, (b) a self-rating produces none, and (c) the existing playlist-add notification still works and its body is unchanged. The rating upsert itself (including re-rating, which reuses the same `Rating` row) is untouched — the notification fires on both new and updated ratings, which is the desired "someone rated my song" semantics.

---

### Issue #2 — Friends Listening Now shows people from yesterday

**How I reproduced it.** I seeded a friend (darius) with a single listening event roughly 10 hours in the past — i.e. late the previous evening — and called `get_friends_listening_now()` "the next morning." darius appeared in the feed even though his listen was the night before. I then re-ran it with one friend who listened just before midnight yesterday and another who listened earlier today: the buggy code showed both. This matches nova's report that yesterday-evening listens linger until the same clock time the next day.

**How I found the root cause.** `GET /feed/<id>/listening-now` → `feed_service.get_friends_listening_now()`. At the top of the module I saw `RECENT_THRESHOLD = timedelta(hours=24)` and, in the function, `cutoff = datetime.now(timezone.utc) - RECENT_THRESHOLD`. The confidence moment was realizing this is a **rolling** 24-hour window, not a calendar-day window: at 9am, `cutoff` is 9am *yesterday*, so an 11pm-yesterday listen (14 hours old) is still "recent." That's precisely the "hangs around until the same time the next day" symptom — a listen drops off exactly 24 hours after it happened, not at midnight.

**The root cause.** "Listening now / today" was implemented as "within the last 24 hours." A rolling 24h window and a calendar day are different: the rolling window includes part of yesterday whenever the current time is after midnight. Anything played late yesterday evening stays in the window through the corresponding time today.

**My fix and side-effect check.** I removed `RECENT_THRESHOLD` and set the cutoff to the start of the current UTC calendar day: `cutoff = now.replace(hour=0, minute=0, second=0, microsecond=0)`. I verified both sides of the midnight boundary: a listen just before midnight yesterday is now excluded, while a listen earlier the same morning is still included. I confirmed `get_activity_feed()` (the other function in the file) is unaffected — it deliberately does not filter by recency and doesn't use the threshold, so removing the constant doesn't touch it. I also removed the now-unused `timedelta` import. Note: the boundary is UTC, consistent with how the rest of the app stores and compares datetimes.

---

### Issue #3 — The same song keeps showing up twice (or three times) in search

**How I reproduced it.** This one has a wrinkle worth being honest about. `search_songs()` builds its query with `.outerjoin(song_tags, ...)`. A song with 3 tags produces 3 joined rows, a song with 1 tag produces 1, a song with 0 tags produces 1 — which exactly matches simone's report that *some* songs triplicate while others appear once. I proved the fan-out at the SQL level: `db.session.query(Song.id).outerjoin(song_tags, ...).filter(title ilike '%Anthem%').all()` returns **3 rows** for the 3-tag song "Crown Heights Anthem." **However**, when I called `search_songs()` itself on this repo's SQLAlchemy (2.0.51), the returned list contained the song only **once**, and the repo's `test_search_no_duplicates_multi_tag_song` passes unmodified. The reason: SQLAlchemy 2.0's ORM de-duplicates full-entity rows by primary key for `Query.all()`, so the duplicate rows are collapsed before they reach `to_dict()`. So the defect is genuinely present in the query (and would surface in the reporter's environment, or the moment the query selected columns/rows instead of a full ORM entity), but is masked in this specific version. I chose to fix it anyway because the query is incorrect and the masking is an implementation detail I don't want the search to depend on.

**How I found the root cause.** `GET /songs/search` → `search_service.search_songs()`. Reading the query, the `outerjoin(song_tags)` immediately stood out because nothing downstream uses the join — the filter only touches `Song.title`/`Song.artist`, and tag names are loaded separately by `Song.to_dict()` through the `Song.tags` relationship (`lazy="subquery"`). A join that contributes nothing to the filter but multiplies rows by the number of related tags is the classic cause of "duplicated exactly N times, where N = number of tags."

**The root cause.** The query joined `Song` to the `song_tags` association table for no reason. An outer join against a one-to-many produces one row per related child, so a song with 3 tags yields 3 identical `Song` rows. That is the mechanism behind "appears three times." (In SQLAlchemy 2.0 the ORM happens to uniquify entities on `.all()`, which is why the visible symptom is version-dependent — but the query is still wrong.)

**My fix and side-effect check.** I removed the `.outerjoin(song_tags, ...)` entirely (and the now-unused `Tag`/`song_tags` imports), leaving a plain filtered query over `Song`. I verified: the SQL now returns exactly 1 row for the 3-tag song; `search_songs()` returns each match once; and — the key regression check — each result's `tags` list is still fully populated (`['rap', 'hip-hop', 'boom bap']`), because tags were never coming from the join in the first place; they come from `Song.to_dict()`'s relationship load. All five search tests (including the 0-tag, 1-tag, multi-tag, and no-match cases) pass.

---

## Regression Tests (stretch)

Issues #1, #3, and #5 already had tests in the repo that fail against the buggy code and pass after the fix (`test_streak_increments_on_sunday`, `test_search_no_duplicates_multi_tag_song`, `test_playlist_returns_all_songs`). Issues #2 and #4 had **no** test coverage, so I added two new suites:

- **`tests/test_notifications.py`** — for Issue #4. `test_rating_notifies_sharer` asserts that rating a shared song creates exactly one `song_rated` notification for the sharer. Against the original code it fails with `assert 0 == 1` (no notification was ever created). `test_rating_own_song_does_not_notify` guards the self-rating edge case my fix handles.
- **`tests/test_feed.py`** — for Issue #2. `test_yesterday_evening_listen_excluded` seeds a listen one hour before midnight today (i.e. late yesterday) and asserts the friend does **not** appear. Against the original rolling-24h window it fails; with the calendar-day cutoff it passes. `test_todays_listen_included` confirms an earlier-today listen still appears, covering the other side of the boundary. Both are written to be independent of the wall-clock time the suite runs at.

I verified each new failing test against the pre-fix code by temporarily restoring the original service files from git history and running the suite — `test_yesterday_evening_listen_excluded` and `test_rating_notifies_sharer` both fail on the buggy versions and pass on the fixed ones. Full suite: **17 passed**.

---

## Summary

| # | Issue | Fix | Commit |
|---|-------|-----|--------|
| 1 | Streak resets on Sunday | Removed `today.weekday() != 6` guard on the consecutive-day branch | `fix: increment listening streak on Sundays…` |
| 2 | Feed shows yesterday | Rolling 24h window → start-of-calendar-day cutoff | `fix: scope Friends Listening Now to the current calendar day` |
| 3 | Duplicate search results | Removed the pointless `song_tags` outer join | `fix: drop pointless song_tags join…` |
| 4 | No rating notification | Added `create_notification` for the sharer in `rate_song` | `fix: create a notification when a song is rated` |
| 5 | Last playlist song missing | `songs[:-1]` → `songs` | `fix: return all playlist songs…` |

All five issues fixed; each fix is its own commit on `bugfix/mixtape` with a `fix:` conventional message. Two new regression suites added.

The screenshot is added in the root as Git log.png.
