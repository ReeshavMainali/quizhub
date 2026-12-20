# QuizHub — Project Map

A live quiz-night app: one **host control panel** (laptop) drives a game while
a **display page** (projector) shows the audience. Host and display stay in
sync over WebSockets. Single-user app, no login, runs locally over SQLite.

Stack: **Flask + Jinja2 + Flask-SocketIO + SQLAlchemy + SQLite + TailwindCSS**.
Pure server-authoritative game state — timers are computed on the server and
clients only animate between updates.

---

## Quick orientation

| Concern | Where it lives |
|---|---|
| Entry point | `run.py` |
| App factory / config | `app/__init__.py` |
| Extensions (db, socketio) | `app/extensions.py` |
| DB models | `app/models.py` |
| Page routes (HTTP) | `app/routes.py` |
| Live game engine (pure logic) | `app/game_logic.py` |
| Real-time event handlers (Socket.IO) | `app/sockets.py` |
| CSV import | `app/csv_import.py` |
| Server-rendered pages | `app/templates/` |
| Client logic | `app/static/js/` |
| Styling (Tailwind) | `app/static/src/input.css`, `tailwind.config.js` |

**Data flow in one sentence:** the host clicks a button in
`app/static/js/control.js` → emits a Socket.IO event handled in
`app/sockets.py` → calls a function in `app/game_logic.py` that mutates the
DB → `broadcast_state()` serializes the new state and pushes `state_update`
to the `game_<id>_host` and `game_<id>_display` rooms → both `control.js` and
`display.js` re-render.

---

## Directory / file inventory

```
run.py                       socketio.run() default 127.0.0.1:5000 (env: QUIZHUB_HOST/PORT/DEBUG)
requirements.txt             pinned deps (Flask, SQLAlchemy, SocketIO, engineio, simple-websocket, Werkzeug)
package.json                 tailwind build/watch scripts
tailwind.config.js           design tokens, darkMode class, fonts, animations
sample_quiz.csv              optional local example CSV (gitignored; `/games/<id>/sample.csv` serves an inline template)
app/
  __init__.py                create_app(): config, imports sockets before init_app so handlers attach to every app instance, db/socketio init, create_all + lightweight schema migration, CSRF hook, blueprint
  extensions.py              shared db = SQLAlchemy(), socketio = SocketIO(threading mode)
  models.py                  Game, Team, Round, Question, ScoreEvent, GameState + constants
  routes.py                  HTTP blueprints: dashboard/setup/control/display + CRUD + replay
  sockets.py                 15 Socket.IO event handlers (the live game)
  game_logic.py              game engine: turns, timers, scoring, lightning, undo, serialization
  csv_import.py              CSV → rounds/questions import
  templates/                 9 Jinja templates (see below)
  static/
    src/input.css            Tailwind source with design tokens
    dist/output.css          compiled CSS (checked in)
    js/control.js            host control panel client
    js/display.js            projector/display client
    js/timer-ring.js         shared SVG countdown-ring widget
    js/vendor/socket.io.min.js  bundled Socket.IO client (offline)
    uploads/                 uploaded team avatars + question images/audio (gitignored except .gitkeep)
instance/quizhub.db          SQLite database (created at runtime, gitignored)
tests/test_quizhub.py        unittest suite (routes, CSV import, game logic, turns, replay, uploads)
```

---

## Models (`app/models.py`)

Constants:
- `TEAM_COLORS` — 8 hex colors for team color pickers
- `ROUND_TYPES = ("normal", "lightning", "av")`
- `QUESTION_STATUSES = ("pending", "active", "resolved")`
- `EVENT_TYPES = ("correct", "incorrect", "pass", "reveal", "lightning_correct", "lightning_incorrect")`
  (engine currently logs reveal/incorrect-as-`reveal`; `"incorrect"` is reserved)

### Game
| column | notes |
|---|---|
| `id`, `name` | |
| `default_timer` | seconds, default 30, per-round override possible |
| `status` | `"setup"` / `"active"` / `"completed"` |
| `created_at` | |

Relationships: `teams` (ordered), `rounds` (ordered), `score_events`,
`state` (one GameState). Methods: `to_summary()` — dict for dashboard cards
(also counts questions across rounds).

### Team
`id`, `game_id`, `name`, `color` (hex, default #8CB0D1), `score` (int, default 0),
`order`, `avatar_filename` (nullable — uploaded display picture relative to
`/static/uploads/`; when set it replaces the color dot). Properties/methods:
`avatar_url` (`/static/uploads/<filename>` or None), `to_dict()` (includes
`avatar_url`).

### Round
`id`, `game_id`, `name`, `type` (default `"normal"`), `order`,
`timer_seconds` (nullable — None means "use game default"),
`lightning_turn_size` (default 6, questions per team lightning turn).
Relationships: `questions` (ordered). Methods:
- `effective_timer()` → round override or `game.default_timer`
- `to_dict()`

### Question
`id`, `round_id`, `text`, `answer`, `choices` (JSON list or None, for
multiple choice), `points` (default 10), `order`,
`image_filename` / `audio_filename` (nullable, relative to `/static/uploads/`),
`status`, `used_in_lightning_turn` (int group id that marks a question as
consumed by a particular lightning turn).

Methods:
- `to_public_dict()` — **no answer** (safe for the projector pre-reveal):
  id, text, choices, points, `image_url`, `audio_url`, round_type
- `to_host_dict()` — public + `answer`

### ScoreEvent (audit log that powers Undo)
`id`, `game_id`, `team_id` (nullable — deleted/legacy data; correct, pass, reveal
and lightning events store the acting team), `question_id`, `round_id`,
`event_type`, `points`, `reversed` (bool — set True when undone), `created_at`.
Relationship: `team`.

### GameState (one row per game, the authoritative live state)
| column | notes |
|---|---|
| `game_id` | unique FK |
| `current_round_id`, `current_question_id`, `current_turn_team_id` | `current_turn_team_id` is the active team whose turn it is (current answerer during a question); resolution advances it to the team after the question's original owner in `Team.order`, resets to first team on round change/start/replay |
| `timer_duration`, `timer_started_at`, `timer_status` | status: stopped/running/paused |
| `timer_remaining_at_pause` | captured when pausing |
| `question_phase` | `idle` / `active` / `revealed` (+ `round_complete`, `lightning_turn_complete` are set ad-hoc in code) |
| `lightning_team_id`, `lightning_correct`, `lightning_total`, `lightning_points_earned`, `lightning_turn_number` | lightning turn counters |

Relationships: `current_round`, `current_question`, `current_turn_team`,
`lightning_team` (each with explicit `foreign_keys`).

---

## Routes (`app/routes.py`)

Blueprint: `main` (url prefix none). Module helpers:
- `_ext(filename)` — extension from filename
- `_save_upload(file_storage, allowed_exts)` — validates ext against
  `IMAGE_EXTS`/`AUDIO_EXTS`, saves as `uuid_orig.ext` in UPLOAD_FOLDER,
  returns filename (or None). Raises `ValueError` on bad type.
- `_delete_upload(filename)` — best-effort removal of a stored upload

### Dashboard
| Method | Route | Function | Purpose |
|---|---|---|---|
| GET | `/` | `dashboard` | lists all games (desc by created_at), renders dashboard.html |
| POST | `/games` | `create_game` | create game (name + default_timer, min 5), redirect to setup |
| POST | `/games/<id>/delete` | `delete_game` | cascade-delete game and delete its question media + team avatar files |
| GET | `/games/<id>/edit` | `edit_game` | render edit form |
| POST | `/games/<id>/edit` | `update_game` | save name + default_timer |

### Setup
| Method | Route | Function | Purpose |
|---|---|---|---|
| GET | `/games/<id>/setup` | `game_setup` | main setup page (teams, rounds, import) |
| POST | `/games/<id>/teams` | `add_team` | add team (name + color, or uploaded display picture when `avatar_mode=image`) |
| POST | `/games/<id>/teams/<team_id>/delete` | `delete_team` | deletes uploaded avatar file; if it was the lightning-turn team, releases unplayed questions, clears lightning state/timer |
| GET/POST | `/games/<id>/teams/<team_id>/edit` | `edit_team` | rename; switch between color dot and display picture; replacing/removing deletes old avatar file |
| POST | `/games/<id>/rounds` | `add_round` | add round (validates type in ROUND_TYPES) |
| POST | `/games/<id>/rounds/<round_id>/delete` | `delete_round` | |
| POST | `/games/<id>/rounds/<round_id>/move` | `move_round` | `direction` = up/down, swaps `order` |
| GET/POST | `/games/<id>/rounds/<round_id>/edit` | `edit_round` | name/type/timer/turn size; type changes clear stale `used_in_lightning_turn` tags and lightning state (normal→lightning returns an on-screen active/revealed question to idle) |
| POST | `/games/<id>/rounds/<round_id>/questions` | `add_question` | text, answer, points, choices a–d, optional image/audio upload |
| POST | `/games/<id>/questions/<q_id>/delete` | `delete_question` | |
| GET/POST | `/games/<id>/questions/<q_id>/edit` | `edit_question` | edit fields; `remove_image`/`remove_audio` checkboxes; replace-upload deletes old file |
| POST | `/games/<id>/import-csv` | `import_csv` | calls `parse_and_import`, flashes result |
| GET | `/games/<id>/sample.csv` | `sample_csv` | serves inline download-template CSV |
| POST | `/games/<id>/start` | `start_game` | requires ≥1 team and ≥1 round; sets active, creates state, selects first round (turn = first team) |
| POST | `/games/<id>/replay` | `replay_game` | completed games only; resets scores/questions/events/state via `reset_game_for_replay`, sets active, broadcasts state |

### Live app
| Method | Route | Function | Purpose |
|---|---|---|---|
| GET | `/games/<id>/control` | `control` | host panel page |
| GET | `/games/<id>/display` | `display` | projector page |
| GET | `/api/games/<id>/state` | `api_state` | JSON, **no answer** (public) |
| GET | `/api/games/<id>/host-state` | `api_host_state` | JSON **with answer** |

---

## Game engine (`app/game_logic.py`)

Custom exception: `GameLogicError` (caught in sockets and re-emitted as
`action_error`).

### State helpers
- `ordered_teams(game)` — teams sorted by `(order, id)` for turn rotation
- `_first_turn_team_id(game)` / `_next_turn_team_id(game, current_team_id)` —
  turn-order id lookup (wraps around)
- `ensure_turn(game, state)` / `advance_turn(game, state)` — initialize/validate
  and advance `current_turn_team_id` through the team order (wraps around)
- `current_turn_team(game, state)` — resolves the active Team row
- `_passed_team_ids(game, question_id)` — teams that already passed on a
  question (from unreversed pass ScoreEvents) so sequential passing can skip them
- `_question_owner_team_id(game, question, fallback_team_id)` — the team that
  originally had the turn when the question started (first unreversed pass
  event, or the current team if there were no passes); keeps passing from
  changing which team gets the next question
- `_advance_after_resolved_question(game, state, question, acting_team_id)` —
  sets next turn to the team after the question owner
- `get_or_create_state(game)` — returns `game.state`, creating a GameState row if
  missing (initializes current turn to first team; also repairs an invalid turn)
- `compute_timer_remaining(state)` — elapsed = now − `timer_started_at`;
  returns seconds left (floored, min 0); respects paused/stopped branches
- `_start_timer(state, duration)` — resets duration, started_at, status=running
- `select_round(game, state, round_obj)` — switch round, clears question/timer/
  lightning and **resets current turn to first team**
- `start_question(game, state, question)` — rejects questions already
  `resolved` (raises `GameLogicError`); ensures active turn and preserves
  `current_turn_team_id` (does not reset it), sets current question, starts its
  round's effective timer, phase=active, question.status=active
- `next_pending_question(round_obj, exclude_lightning=True)` — first
  `pending` question in round (excludes lightning-consumed ones by default)
- `reset_game_for_replay(game, state)` — resets team scores, question statuses,
  lightning markers, ScoreEvents, and live state; selects first round, resets
  turn to first team, and sets game active again

### Timer controls
- `pause_timer(state)` / `resume_timer(state)` / `restart_timer(state)` —
  restart uses current round's effective timer

### Normal / AV scoring (turn-based)
- `mark_correct(game, state, team=None)` — awards `question.points` to the
  current-turn (active answerer) team, resolves question, phase=revealed, stops
  timer, logs ScoreEvent(correct, acting team), then advances the turn for the
  next question to the team after the question's original owner (passes do not
  alter the rotation)
- `pass_question(game, state)` — advances the active answerer for the current
  question to the next team in sequence that hasn't passed on it, restarts
  timer, stays active, logs ScoreEvent(pass, 0pts, team = team that passed);
  raises when every other team has already had a chance (no arbitrary target
  parameter); passing does not change the owner used for next-question rotation
- `reveal_answer(game, state)` — resolves question with 0 points, phase=revealed,
  stops timer, logs ScoreEvent(reveal, 0pts, acting team), then advances the
  turn for the next question to the team after the question's original owner

### Lightning
- `start_lightning_turn(game, state, round_obj, team, count)` — takes up to
  `count` unused pending questions from the round, stamps them all with the
  next `used_in_lightning_turn` number, resets turn counters, syncs
  `current_turn_team_id` to the selected team, then starts the first question
- `lightning_mark(game, state, correct)` — scores current lightning question
  (correct → team +points, counters up, ScoreEvent lightning_correct; else
  lightning_incorrect, 0pts), then auto-advances to the next unused question
  in the turn; when exhausted sets phase to `lightning_turn_complete` and
  advances the outer team turn

### Undo
- `undo_last_action(game, state)` — finds newest unreversed ScoreEvent, marks
  `reversed=True`, subtracts points (clamped ≥0), restores the question to
  `active`, restores `current_turn_team_id` to the event's acting team, rewinds
  lightning counters if it was a lightning mark, re-activates the question with
  a fresh timer. Returns the event or None.

### Serialization
- `serialize_state(game, state, include_answer)` — the single source of truth
  pushed over the socket. Contains: game_id/name/status, `phase`,
  `rounds` (all rounds with `is_current` flag), `round` (current round dict),
  `question` (public dict, or host dict if `include_answer`), `timer`
  (duration/remaining/status), `teams` (sorted by score desc for display,
  includes `order` + `avatar_url`, so turn order must come from `order`),
  `current_turn_team_id`, `next_turn_team_id`, `can_pass` (whether another
  non-passed team can still receive a pass on the active question),
  `lightning` (team/correct/total/points_earned — only
  for lightning rounds mid-turn), and `board` — the question-number picker grid
  for the current round (id, 1-based `number`, `status`, `is_current`; sent to
  both host and display; **no answer text**, safe for the projector). Plus
  `round_questions` (truncated question list for the host, only when
  `include_answer`).

---

## Socket.IO handlers (`app/sockets.py`)

Rooms: `game_<id>_host` and `game_<id>_display` (see `_rooms(game_id)`).

- `broadcast_state(game)` — emits `state_update` to host room with answer,
  and to display room **with answer only when `phase == "revealed"`** (keeps
  answers secret until revealed)
- `_game_or_error(game_id)` — helper, emits `action_error` if game missing

| Event (client → server) | Handler | Does |
|---|---|---|
| `join` | `on_join` | join room by role (host/display), send initial state |
| `select_round` | `on_select_round` | validate round belongs to game, `select_round` |
| `start_question` | `on_start_question` | validate, `start_question` |
| `pause_timer` | `on_pause_timer` | |
| `resume_timer` | `on_resume_timer` | |
| `restart_timer` | `on_restart_timer` | |
| `mark_correct` | `on_mark_correct` | awards active team, advances next-question turn from question owner (no team payload) |
| `pass_question` | `on_pass_question` | advances active answerer to next eligible team in sequence, no target payload |
| `reveal_answer` | `on_reveal_answer` | 0 points, reveals, advances next-question turn from question owner |
| `next_question` | `on_next_question` | **Lightning:** next pending, else phase=`round_complete`. **Normal/AV:** clears the question and returns to `idle` (back to the question-number board so the room can pick another) |
| `start_lightning_turn` | `on_start_lightning_turn` | round_id, team_id, count (validated 1–50; defaults to round.turn size) |
| `lightning_mark` | `on_lightning_mark` | `correct: bool` |
| `play_audio` | `on_play_audio` | relays `audio_play` to the display room only (host's play button → projector plays clip) |
| `undo` | `on_undo` | `undo_last_action` |
| `end_game` | `on_end_game` | game.status=completed, emits `game_ended` with standings to both rooms |

Every handler ends with `broadcast_state(game)` (except join/play_audio/end_game).

---

## CSV import (`app/csv_import.py`)

- `CsvImportError` — user-facing message, flashed on the setup page
- `parse_and_import(game, file_stream)`:
  - decodes bytes as UTF-8-sig, uses `csv.DictReader`
  - validates header has all of `REQUIRED_COLUMNS` (`round_name`, `round_type`, `question`, `answer`)
  - rows grouped into rounds by `round_name` (case-insensitive); reuses an
    existing round with the same name in this game; round_type taken from the
    first row of that round
  - validates `round_type` ∈ ROUND_TYPES, blank rows, integer `points`
    (default 10)
  - optional `choice_a..d` → `choices` list (None if all empty)
  - returns `{"rounds_created": n, "questions_created": n}`

---

## Templates (`app/templates/`)

| Template | Extends | Purpose / key blocks |
|---|---|---|
| `base.html` | — | Layout: nav bar, theme-toggle (localStorage `quizhub-theme`, no-flash inline script), flash messages with category styling, `{% block head %}`/`content`/`scripts` |
| `dashboard.html` | base | Game cards (summary via `game.to_summary()`), status badge, new-game modal (name + default timer), **Replay** button for completed games |
| `game_setup.html` | base | The big setup page: teams list (avatar image or color dot) + add form (color or display-picture mode, file upload), CSV import + sample link, add-round form, per-round `<details>` with question table (add/edit/delete/move), add-question form (with image/audio file inputs only for AV rounds) |
| `edit_game.html` | base | name + default timer form |
| `edit_team.html` | base | rename/color/display-picture form (toggle removes avatar; upload replaces it) |
| `edit_round.html` | base | name/type/timer/turn-size form |
| `edit_question.html` | base | text/answer/points/choices; for AV rounds: current-media view, remove checkboxes, replace uploads |
| `control.html` | base | Host panel: conn-dot, round tabs, `#stage`, `#question-list`, `#scoreboard`, `#toast-area`, undo/end-game buttons, final-overlay (standings + **Replay game** form). Injects `window.QUIZHUB.gameId`, loads socket.io, timer-ring, control.js |
| `display.html` | — (standalone, no nav) | Projector screen: round stepper, `#stage` + right-side team panel (`#scoreboard-strip`), fullscreen + theme toggles, click-to-begin overlay (unlocks audio + fullscreen), final-results overlay, hidden `<audio>` element |

---

## Client JS (`app/static/js/`)

### `timer-ring.js` (shared)
`class TimerRing` — animates an SVG stroke-dasharray countdown ring given
`set(duration, remaining, status)`. Uses `requestAnimationFrame` to tick
smoothly between authoritative server updates; turns the ring lightning-color
+ pulsing when ≤5s remain and running. Label shows `ceil(remaining)`. `stop()`
cancels the RAF.

### `control.js` (host)
- connects socket with websocket+polling, joins `host` room on connect,
  turns `#conn-dot` green/red on connect/disconnect
- `esc()` XSS-escapes strings; `avatarHtml()` renders the uploaded team avatar
  or a color-dot fallback; `showToast()` prepends a toast that fades out
- on `state_update` → re-render round tabs (active styling), stage,
  question list, scoreboard; completed games show the final overlay
- **question-number board**: for normal/AV rounds, the idle stage shows a grid
  of numbered cells built from `state.board` (all non-lightning rounds by
  default). Pending cells are clickable and emit `start_question` with the
  question id; resolved cells are grayed out and disabled; the active team's
  avatar/name heads the board (`<Team>'s turn — pick a number`). The board
  reappears after every question (see `next_question` above), so the room picks
  the next number — this is the default question-selection UI except in
  lightning rounds, which still auto-pull.
- question list (text): pending questions clickable (jump-starts them) — not
  for lightning rounds (which pull automatically); status badges
  (done/current/pool/pending)
- stage renderer branches: no round → "No round selected"; normal/AV →
  `normalStageHtml()` (idle → board grid, else question view); lightning →
  `lightningStageHtml()`
  - normal active view: ring + round badge + active team avatar/name + points,
    timer pause/resume/restart, question, media (image / play-audio button),
    choices, host-only answer box, one large **✓ Correct (+N to Team)** button,
    one **✗ Incorrect / Reveal** button, and **Pass → next team** (disabled when
    no other team is eligible; passing keeps the question active and restarts
    the timer)
  - normal revealed view: answer box, "Next up: <Team>" (with avatar) and
    "Back to board →"
  - lightning idle: start-turn form (team select defaults to the active turn
    team, count input, "Start turn")
  - lightning active: ring, answer box, big "Correct / Incorrect" buttons
  - turn UI: active team's scoreboard row is highlighted with its avatar and an
    "On turn" badge; all turn labels use the serialized `current_turn_team_id` /
    `next_turn_team_id`
- `wireStageEvents()`: maps `data-action` clicks to socket emits; board cells
  emit `start_question`
- undo / end-game (confirm dialog) buttons at top
- `game_ended` → fill `#final-standings` (with avatars), show `#final-overlay`
  (which includes the replay form)

### `display.js` (projector)
- click-to-begin overlay: on click hides overlay, requests fullscreen, and
  plays/pauses a muted empty audio to unlock programmatic audio later
- fullscreen + theme toggles
- on `state_update`: if question changed, stop/reset current audio; render
- `audio_play` event → sets `#clip-audio.src` to current question's audio_url
  and plays (with visual eq-bar indicator)
- `esc()` + `avatarHtml()` helpers (uploaded team picture or color-dot fallback)
- renderer: round stepper pills, right-side team panel (large 56px team
  avatars, names, scores sorted desc, active team highlighted with "On turn";
  pulses when a team's score grows via `prevScores` tracking), stage:
  - active/highlighted turn team is surfaced in the team panel ("On turn"),
    on the number board (avatar + "<Team>'s turn"), and in the active question
    banner; revealed view shows "Next up: <Team>" with avatar
  - no round → "Get ready…"
  - idle/round_complete → for normal/AV rounds shows the **question-number
    board** (big numbered grid, grayed-out for played questions, "Round
    complete" when all done); for lightning rounds shows the round name
    headline (board is not used for lightning)
  - lightning turn complete → big "correct / total" + points
  - revealed → question + media + answer banner
  - active → big countdown ring (TimerRing, radius 100), lightning/turn banner,
    question text, media, choices
- `game_ended` → final standings overlay (winner highlighted, team avatars)

---

## Styling

- `tailwind.config.js`: content scans templates + JS; `darkMode: "class"`;
  custom colors map to CSS vars (`--color-*` as RGB triples so opacity
  modifiers work), fonts (Space Grotesk display / Inter body), shadows
  (`panel`, `lift`), keyframes/animations (`pulse-score`, `fade-up`,
  `ring-urgent`)
- `input.css`: light + dark palettes, base body font, component classes
  (`.btn*`, `.card`, `.input`, `.label`, `.badge`), responsive `.board-grid` /
  `.board-cell` / `.board-cell--display` question-number cells, equalizer-bar
  animation for the audio indicator, prefers-reduced-motion guard
- `output.css` is the committed build artifact (`npm run build:css` to rebuild)

---

## App lifecycle / startup

1. `run.py` → `create_app()` (`app/__init__.py`)
2. Config set: SECRET_KEY from env, SQLite URI pointing at
   `instance/quizhub.db`, UPLOAD_FOLDER, 25MB MAX_CONTENT_LENGTH,
   `CSRF_ENABLED` (default True)
3. `instance/` and `app/static/uploads/` dirs ensured; `db.create_all()`;
   lightweight startup migration adds `teams.avatar_filename` if an older DB
   lacks the column
4. CSRF `before_request` hook enforces a session token on form POST/PUT/PATCH/
   DELETE (exempting `/socket.io`)
5. `main` blueprint registered; `sockets` module imported (registers handlers)
6. `socketio.run(..., host=QUIZHUB_HOST, port=QUIZHUB_PORT, debug=QUIZHUB_DEBUG, allow_unsafe_werkzeug=True)`

### Typical game flow (end to end)
1. `/` dashboard → New game → `/games/<id>/setup`
2. Add teams (color dot or uploaded display picture), add rounds
   (normal/lightning/av, optional timer override, lightning turn size) +
   questions manually or via CSV import; attach media on AV rounds
3. **Start game** → `/games/<id>/control` (host) — state row created, first
   round selected, first team in `Team.order` on turn; **Open display** →
   `/games/<id>/display` in another tab
4. Host picks a question from the **number board** (or starts a lightning
   turn) → socket event → engine mutates state → broadcast → display shows
   question + countdown; the played number grays out on the board afterwards
5. Active team answers: **Correct** awards points and advances to the next team
   after that question's original owner; **Incorrect / Reveal** awards 0 and
   advances the same way; **Pass** moves the active answerer to the next team in
   order (same question, timer restarted) until every team has had a chance,
   without changing the rotation for the following question. Starting a new
   question preserves the advanced turn; changing rounds resets it to the first
   team.
6. Undo available for the single most recent scoring/pass/reveal action,
   restoring both score and the acting team's turn
7. **End game** → final results overlay on both screens; completed games can be
   **replayed** from the control overlay or dashboard, resetting scores,
   questions, events and turn

---

## Notes / gotchas

- **Answer secrecy**: the display room only receives answers when
  `question_phase == "revealed"` (see `broadcast_state` in `sockets.py:16`),
  but anyone who opens `/games/<id>/control` or `/api/games/<id>/host-state`
  can read answers — by design (single trusted host).
- Timer is server-authoritative: a "running" timer is extrapolated from
  `timer_started_at` on every read (`compute_timer_remaining`), so refreshes
  and reconnects stay correct.
- `question_phase` "round_complete" and "lightning_turn_complete" are set
  directly in code but not listed in the model's comment (see
  `game_logic.py` and `sockets.py`).
- `used_in_lightning_turn` prevents a question from being re-used after a
  lightning turn and also distinguishes lightning questions for undo logic.
- Media removal/replacement and team avatar changes delete old files from the
  uploads folder; filenames are UUID-prefixed and served from
  `/static/uploads/`.
- **Turn order is authoritative on the server** (`Team.order`, not the
  score-sorted `teams` array used for display). `current_turn_team_id`,
  `next_turn_team_id` and `can_pass` are serialized so both clients agree.
  During a question, `current_turn_team_id` follows passes; when the question
  resolves, the next turn is derived from the original question owner (first
  unreversed pass event, or the acting team if there were no passes), so a pass
  chain never changes which team owns the next new question.
- **CSRF**: form POSTs require a session token (`csrf_token` field or
  `X-CSRF-Token` header). Socket.IO traffic is exempt; set `CSRF_ENABLED=False`
  in config for tests.
- No auth — designed as a trusted localhost tool.
