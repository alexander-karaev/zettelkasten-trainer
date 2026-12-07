# Architecture

This document explains how zettelkasten-trainer is built. It is written to be read from top to bottom by
someone who has never seen the code:

- **Part 1, The big picture**, takes about ten minutes. It says what the app does, names its
  parts, follows one card through the whole system, and explains the handful of design decisions
  that shape everything else. If you only read one part, read this one.
- **Part 2, How each part works**, revisits every part in more depth, in roughly the order a
  card meets them. Each section opens with a short summary, so you can skim and stop when you
  have enough.
- **Part 3, Reference**, holds the full tables (every event type, every legacy leftover) that are
  useful to look things up in but not to read straight through.

`README.md` covers what this one doesn't: how to set up and use the app.

Code is referred to by file and function name rather than line number, so it stays easy to
search for as the code moves. Paths like `app/grading.py` are relative to `services/trainer/`.

---

# Part 1: The big picture

## 1. What the app does

zettelkasten-trainer is a spaced-repetition app, like Anki, with one difference: you never write
flashcards. You write **concepts**, short Markdown notes about something you want to remember,
and an LLM writes the review **questions** for you. Every time you pass a question, the next one
it asks about that concept is new, so you can't simply memorize the wording.

A review looks like this. The app shows a question. You can reveal the reference answer and rate
yourself (Again, Hard, Good or Easy), or you can talk the question through with an LLM **tutor**
and let an LLM **evaluator** grade the conversation when you finish. Either way, the rating goes
to a standard spaced-repetition scheduler (FSRS), which decides when that concept is due again.

It is a single-user, self-hosted app: one person, one server, no accounts beyond an optional
password. Three integrations are optional and do nothing unless configured: indexing an
**org-roam** notes folder, writing concepts back into that folder through **Dropbox**, and
backing up the app's data to a **Git remote**.

## 2. The parts

```
          Browser: React single-page app  (apps/web/)
                         │  HTTP + streamed replies (SSE)
                         ▼
          API server  (services/api/server.py)
                         │  plain method calls
                         ▼
          TrainerApp: all the app's logic  (services/trainer/)  ───▶  LLM (Claude),
               │ writes                    │ reads                     through a "model gateway"
               ▼                           ▼
     Learning repo (Git)  ────────▶  SQLite database
     the permanent record   rebuilt   a fast, disposable copy
                             from        for queries
                               ▲
                               │ every 60 seconds
          Worker  (services/worker/run_worker.py)
          does the slow model work: writing questions, grading finished sessions
```

- **The browser app** (`apps/web/`) is a React + TypeScript app. The API server also serves its
  built files, so there is only one thing to run.
- **The API server** (`services/api/server.py`) is a small HTTP server built on Python's standard
  library, with no web framework. It checks the password, maps each URL to a `TrainerApp` method
  and streams chat replies back as they're written.
- **`TrainerApp`** (`services/trainer/application.py`) is where all behaviour lives: decks,
  concepts, sessions, chats, grading, scheduling. The API server and the worker are both thin
  layers over it.
- **The learning repo** is a local Git repository that holds the permanent record of everything
  that happened, as one small JSON file per change.
- **The SQLite database** holds the same information in tables that are fast to query. It can be
  deleted and rebuilt from the learning repo at any time.
- **The worker** (`services/worker/run_worker.py`) is a short command that runs every 60 seconds.
  It does the work that's too slow to make the user wait for, mainly asking the model to write
  questions.
- **The model gateway** is the one place the app talks to an LLM. In normal use that's Claude.
  The tests swap in a fake that gives fixed answers.

## 3. Following one card through the system

This is the path a single concept takes, start to finish. Part 2 explains each step in detail.

1. **You add a concept.** The browser sends it to the API server, which calls `TrainerApp`.
   `TrainerApp` commits a `concept_created` event to the learning repo, updates SQLite, and adds
   the concept to a to-do list of concepts that need a question.
2. **The worker writes a question.** Within a minute the worker picks up that to-do list, asks
   the model for one focused question with a hidden reference answer and grading rubric, and
   stores it. Questions are always written ahead of time, so a review never waits for the model.
3. **The concept becomes due.** The scheduler says a new concept is due straight away. When you
   press a deck's Review button, the app builds a **review session**, a queue of that deck's due
   questions, and shows the first one. Each showing of a question is called a **presentation**.
4. **You answer.** Either you reveal the answer and press a rating button, or you chat with the
   tutor. Tutor replies stream in word by word, and each one carries the tutor's current guess
   at your grade.
5. **Your answer is graded.** A rating button is the grade. A chat is graded by the evaluator
   when you press Finish Concept, or in the background after Finish Session. The evaluator reads
   the conversation and returns a rating and a short diagnosis of what you knew and what you
   missed.
6. **The schedule updates.** The rating goes to FSRS, which works out the next due date.
7. **The question changes.** If you passed, the concept goes back on the worker's to-do list, so
   next time you'll see a different question. If you rated it Again, the same question comes
   back later in the same session.

## 4. The design decisions that shape everything

A few choices explain most of why the code looks the way it does.

- **Git is the record; SQLite is a cache**. Every change is written as an event file
  and committed to Git first, then applied to SQLite. Git makes the history inspectable, diffable
  and easy to back up, and because SQLite is only ever derived from the events, a damaged
  database is fixed by rebuilding it.
- **Every change can safely be sent twice**. Each request that changes something
  carries an *idempotency key*, a unique ID for that one user action. If the same key arrives
  again (a retry, a double click, an offline device catching up), the server returns the first
  result instead of doing the work twice.
- **The LLM sits behind one narrow interface**. Everything that talks to a model goes
  through a `ModelGateway`. That gives the tests a fake to use, and it keeps provider details in
  one file.
- **LLM output is checked before it is trusted**. A model can omit a field or invent
  an impossible rating, so every structured reply is validated before it reaches the database
  or the scheduler.
- **Slow model work never blocks a click.** Question writing happens in the worker; tutor
  replies run in a background thread that the browser follows; grading after Finish Session runs
  in the background too.
- **Optional parts are inert when off.** Org-roam, Dropbox and the Git backup each do nothing,
  and add no prompts or checks, unless configured.
- **A broken dependency stops the app loudly**. If Claude, Dropbox or the Git backup
  starts failing, the app shows a blocking screen that says what failed and how to fix it, rather
  than carrying on in a half-working state.
- **As simple as one user allows.** A standard-library HTTP server, SQLite, a timer-driven
  worker: no web framework, database server or message queue.

## 5. Where things live

| Path | What's there |
|---|---|
| `services/api/server.py` | HTTP routes, password check, static files, streamed replies |
| `services/worker/run_worker.py` | The worker command, plus maintenance commands such as `--rebuild-projection` |
| `services/worker/roam_sync_watch.py` | Optional: watches an org-roam folder and sends changes to the server |
| `services/trainer/application.py` | `TrainerApp`, which wires the parts together, and `create_app_from_env` |
| `services/trainer/app/` | `TrainerApp`'s methods, one file per feature (see below) |
| `services/trainer/learning_repo.py` | `GitWriter`: writes events and files to the learning repo, pushes backups |
| `services/trainer/projector.py`, `storage.py`, `schema.sql` | Applying events to SQLite; the database schema |
| `services/trainer/model_gateway.py`, `anthropic_gateway.py`, `openai_gateway.py`, `local_gateway.py` | The model interface, the Claude and OpenAI implementations, the test fake |
| `services/trainer/generation.py`, `tutor.py`, `concept_capture.py`, `evaluator.py` | What the app asks the model: questions, tutoring, concept drafting, grading |
| `services/trainer/contracts.py` | Validation of everything the model returns |
| `services/trainer/scheduler.py`, `session_queue.py` | FSRS scheduling; the order cards come up within a session |
| `services/trainer/service_health.py` | Tracking failing services for the blocking error screen |
| `services/trainer/config.py` | Reading settings from environment variables |
| `apps/web/src/` | The React app: `App.tsx`, `components/`, `hooks/`, `lib/` |
| `tests/`, `apps/web/e2e/` | Python tests; browser tests |

`TrainerApp` is large, so its methods are split by feature under `services/trainer/app/`:
`decks_and_concepts`, `review_sessions`, `offline_review`, `tutor_chat`, `attachments`,
`concept_chats`, `grading`, `question_pipeline`, `roam_integration` and `idempotency`. Each file is
a mixin class that `TrainerApp` inherits, so they all share one set of state. Everything about
org-roam and Dropbox is in `app/roam_integration.py`; if you don't use them, you can skip that
file entirely.

---

# Part 2: How each part works

## 6. The data model

*In short: decks contain concepts; each concept has one active question; a review session shows
questions as presentations; answers become attempts, attempts get assessments, and assessments
produce schedule decisions.*

All tables are defined in `services/trainer/schema.sql`. The learning repo holds the same data as
files plus the full event history.

| Thing | Table(s) | What it is |
|---|---|---|
| **Deck** | `decks` | A named set of concepts reviewed together. |
| **Concept** | `concepts` | One Markdown note to remember. A concept with no deck is never scheduled. `roam_node_id` links it to an org-roam note, if any; `roam_dropbox_sync_pending` marks a Dropbox write that still has to happen. |
| **Prepared question** | `prepared_questions` | An LLM-written question about one concept, with a `hidden_reference_answer` and `hidden_rubric` the learner sees only after revealing the answer. `state` is `active`, `stale` or `retired`; a concept has at most one `active` question. `retry_enqueued_at` marks a question that must come back as a retry. |
| **Review session** | `review_sessions` | One pass through a deck's due questions. `queue_state_json` holds the session's queue (§7). `status` is `active` or `completed`. |
| **Presentation** | `review_presentations` | One showing of a question in a session. `source` is `ordinary` or `retry`. `status` goes `presented` → `answer_revealed` → `manual_rated` or `assessed`. |
| **Attempt** | `review_attempts` | One answer, typed or taken from a chat. `attempt_number` counts per question. |
| **Assessment** | `assessments` | The evaluator's judgment of an attempt: a diagnosis (what was shown, what's missing, what to focus on next), a confidence, and, if graded, the rating for the scheduler. |
| **Schedule decision** | `schedule_decisions` | The scheduler's output for one assessment: card state before and after, and `next_due_at`. |
| **Tutor message / grade / job** | `tutor_messages`, `tutor_grades`, `tutor_jobs` | A presentation's chat, the tutor's running guess at the grade, and the background job that produces each streamed reply. |
| **Concept chat** | `concept_chats`, `concept_chat_messages`, `concept_chat_jobs` | The one conversation used to draft a new concept or edit an existing one (§9). |
| **Generation batch** | `generation_batches`, `generation_batch_concepts` | The worker's to-do list of concepts that need a question (§8). |
| **Roam node / link / dependency** | `roam_nodes`, `roam_links`, `concept_roam_dependencies`, `question_roam_dependencies` | The indexed org-roam notes, the links between them, and which concepts and questions depend on which notes (§12). |
| **Idempotency key** | `idempotency_keys` | One row per user action, holding its status and saved response (§7). |
| **Attachment** | `message_attachments` | Images and PDFs attached to chat messages, in either kind of chat (§9). |

How they relate:

```
  Deck 1──* Concept 1──* Prepared Question (at most one active at a time)
                 │
                 └── roam_node_id ── Roam Node   (optional; not stored as events, see §7)

  Review Session 1──* Presentation ──* Tutor Message
                         │    └──1── Tutor Grade (live guess, not final)
                         │
                         └──*── Review Attempt ──1── Assessment ──1── Schedule Decision

  Concept Chat (at most one active at any time)
      ├─ drafting a new concept: concept_id is empty until it's saved
      └─ editing an existing concept: editing_concept_id is set, and the app is locked to it
```

An attempt links to presentations through `review_attempt_presentations` as well as its own
`presentation_id` column, because one chat-graded attempt can cover several presentations: if a
concept came up more than once in a session and you discussed it each time, all those
presentations are graded together as one attempt.

## 7. Storage: events, the database and safe retries

*In short: every change is an event file committed to Git, then applied to SQLite. A rebuild
replays every event into an empty database. Idempotency keys make every change safe to repeat.*

**Events.** `GitWriter.write_event` (`learning_repo.py`) wraps each change in an envelope and
commits it as `events/<yyyy>/<mm>/<dd>/<event_id>.json`:

```json
{
  "schema": "trainer.event/v1",
  "event_id": "<uuidv7>",
  "event_type": "...",
  "created_at": "<iso8601>",
  "idempotency_key": "...",
  "payload": { ... }
}
```

One user action often writes several events. Answering a question, for example, records an
attempt, an assessment and a schedule decision as separate events. Each event type maps to one
simple table change, which keeps the code that applies events (`Projector._apply`, `projector.py`)
a direct, auditable mapping from event to SQL. The full list is in §17.

**Rebuilding.** `run_worker.py --rebuild-projection` (`TrainerApp.rebuild_projection`, which calls
`Projector.rebuild`) reads every event file, sorts them by `(created_at, event_id)` and applies
them to a fresh database. Nothing in Git changes.

```
   events/YYYY/MM/DD/*.json  ──sorted──▶  Projector._apply  ──▶  SQLite tables
     (Git, permanent)                                            (disposable)
```

There is one exception. The org-roam index (`roam_nodes`, `roam_links`) isn't stored as events;
it is rebuilt by syncing the org-roam folder again. Only the link from a concept or
question to a roam note is an event. So if any concept is linked to roam, a rebuild stops with a
`ProjectionError` until that folder has been re-synced (§12).

**Idempotency keys.** Every `TrainerApp` method that changes something runs inside `_idempotent`
(`app/idempotency.py`). It records the key as `running`, does the work, then stores `succeeded` or
`failed` with the response. The same key arriving again gets the stored response back, without
the work being repeated; a unique constraint on the key handles two copies arriving at once. Each
success also writes an `idempotency_recorded` event, so the keys survive a rebuild.

That is why every changing API route needs an `idempotency_key`. The browser makes one per user
action and keeps it in `sessionStorage` until the action completes (`idempotencyKey` and
`pendingMutationKey`, `apps/web/src/lib/trainerTransport.ts`), so a reload in the middle of a
save resends the same key instead of saving twice.

## 8. Writing questions: the worker

*In short: concepts that need a question go on one of two to-do lists; the worker drains them
every 60 seconds, asking the model to write each question.*

**The two to-do lists.** Generation work is tracked in two long-lived batch rows, each listing
many concepts:

- **`initial-concepts`** (`INITIAL_GENERATION_BATCH_ID`) gets a concept that has become
  reviewable and has no active question: when it's created in a deck (`_create_concept`), first
  assigned to a deck (`_assign_concept_to_deck`), edited (`_update_concept`, which marks the old
  question stale), or when a linked org-roam note changed in a way that matters
  (`_reevaluate_roam_dependents`, §12).
- **`replacement-concepts`** (`REPLACEMENT_GENERATION_BATCH_ID`) gets a concept as soon as one
  of its questions is passed with anything other than Again (`_queue_immediate_regeneration`,
  `app/question_pipeline.py`). So the question is queued for replacement at once, and written by
  the worker shortly after.

There is exactly one row for each list. Adding a concept re-opens the row and marks that concept
pending again, even if it was done before. The two lists are kept separate because they need
opposite behaviour: an initial question is kept if one already exists (so a retried request
doesn't create two), while a replacement must retire the old question and write a new one.

**One worker cycle** (`TrainerApp.evaluate_and_generate`, `application.py`):

```
  evaluate_and_generate()
       ├── recheck_services()                  only if a service is failing (§10)
       ├── grade_finished_sessions()           grade chats from finished sessions (§9)
       ├── process_evaluation_batches()        legacy, usually nothing to do (§18)
       ├── process_generation_batches()        for each pending concept, _process_batch asks the
       │                                       QuestionGenerator for a question, stores it in Git
       │                                       and SQLite, and retires the old one for replacements
       └── sync_pending_roam_dropbox_concepts()   retry Dropbox writes that failed (§12)
```

Each step checks the database before acting, so two worker runs that overlap never do the same
work twice.

**What the question generator sees.** `_generate_question_for_concept`
(`app/question_pipeline.py`) passes the concept's Markdown, the concept's recent evaluator notes
(see "What carries over between sessions" in §9), and, if org-roam is in use, the notes linked to
the concept's own note (`_connected_roam_notes`). The generator is asked for exactly one focused
question, not a multi-part one.

## 9. Review sessions, chats and grading

*In short: a session is a queue of due questions. Each question is resolved by a rating button,
by Finish Concept (grade the chat now) or by Finish Session (grade the chats in the background).
The tutor and the concept-capture chat are two separate chat systems.*

### Sessions and the queue

**Starting.** `start_session` (`app/review_sessions.py`) reuses the deck's active session if
there is one. Otherwise it builds a queue from every active question in the deck that is either
a pending retry (these go first) or is due now (`is_due`, `scheduler.py`).

**The queue** (`session_queue.py`) is a set of pure functions over a plain dictionary with four
parts: `ordinary` (first in, first out), `retries`, `current` (the question on screen) and some
counters.

- `advance_to_next` picks the next retry that's ready, or else the next ordinary question, or,
  if nothing else is left, the oldest retry even if it's not ready yet. A retry is ready once two
  other questions have been shown since, once 120 seconds have passed, or straight away if it
  was flagged that way.
- `answer_current` and `rate_presented` resolve the current question: Again puts it back as a
  retry; any other rating marks it done.
- Retries still open when a session ends are saved (`unresolved_retries_from_state`), and the
  next session for that deck starts with them.

**Ending.** A session ends when you press Finish Session, or on its own once nothing is left to
show (`_complete_session_if_exhausted`), unless a chat is still waiting to be graded or
a tutor reply is still being written. Both ways record the same `review_session_completed`
event.

### The three ways a question is graded

```
 question shown ──▶ [chat and/or Show Answer] ──▶ one of:

   (a) rating button             (b) Finish Concept               (c) Finish Session
          │                             │                                │
   rating used as-is             evaluator grades the chat       session closes now; the
   (no model call)               right away                      evaluator grades each chat
          │                             │                        in the background
          │                     ┌───────┴────────┐                       │
          │                  graded        ungraded ─────▶ nothing changes; the
          │                     │                          question stays active
          └──────────┬──────────┘
                     ▼
          schedule updated (FSRS)
                     │
          passed? ── yes ──▶ new question queued (§8)
                     │ no
                     ▼
          comes back later as a retry
```

1. **Rating button** (`rate_focused_presentation`, `app/review_sessions.py`). The button's label
   becomes the assessment (`_manual_assessment`, no model call), the scheduler runs, and the
   queue moves on.
2. **Finish Concept** (`finish_presentation`, `app/grading.py`). Every presentation of that
   concept you discussed in this session is gathered into one attempt
   (`_resolve_presentation_from_chat`) and sent to the evaluator.
3. **Finish Session** (`finish_session`). The session closes immediately and you're returned
   home. Concepts you only chatted about are graded afterwards by `grade_finished_sessions`,
   using the same `_resolve_presentation_from_chat` path. It runs in a thread started
   by the finish, in every worker cycle, and from the Retry button on the error screen, under a
   cross-process file lock so only one runs at a time. Until they're graded, those concepts don't
   count as due and can't start a new session. If grading fails, the app shows the "Grading a
   finished session" error.

**The "ungraded" verdict.** Before grading, the evaluator checks whether your last reply is a
real answer. If it's empty, a stray word or obviously cut off, the verdict is `ungraded`: no
rating, no schedule change, no new question, exactly as if the question had never been shown.
`validate_assessment` (`contracts.py`) makes sure an ungraded verdict never carries a rating.

**What the evaluator reads.** It gets the last 25 messages of the chat being graded
(`EVALUATOR_HISTORY_WINDOW`, `evaluator.py`) and every file attached in them (each file once),
but judges whether the answer is complete from the last presentation's replies only, which are
passed separately. So an interrupted last reply can't be graded as complete, but it doesn't erase
a good discussion earlier on either.

### The tutor chat

Each presentation has its own chat with the tutor (`app/tutor_chat.py`, model calls in
`tutor.py`).

- **Background replies.** Sending a message creates a tutor job (`_create_tutor_job`) and starts
  a thread that writes the reply (`_run_tutor_job`). The browser follows the job's progress over
  SSE (`_follow_tutor_job`), so closing the page doesn't cancel the reply.
- **Live grade.** The tutor is told (`GRADE_INSTRUCTION`, `tutor.py`) to begin each reply with a
  line like `GRADE: Good | <reason>`. `_extract_live_grade` removes that line from what you see and
  sends it alongside, and `_record_tutor_grade` stores it when it changes. It is only a guess: it
  never schedules anything. Its one effect is that a live "Again" re-queues the question as a
  retry when you move on.
- **What the tutor sees.** The concept, the question, the last 8 messages
  (`TUTOR_HISTORY_WINDOW`), your earlier attempts at this question and the concept's recent
  evaluator notes.

### The concept-capture chat

This is a separate chat (`app/concept_chats.py`, model calls in `concept_capture.py`) for working
out a new concept with the model, or editing an existing one. Only one can be active at a time:
`_create_concept_chat` refuses a second one, and a partial unique index (`one_active_concept_chat`,
`schema.sql`) enforces it in the database too. The browser asks the server for the current chat
(`get_current_concept_chat`) on every load rather than keeping its own copy.

It works in two modes:

```
  no active chat
       │ you type a first message (drafting) or press "Edit Concept" (editing)
       ▼
  chat created
       ├─ drafting: doesn't block anything else. "Draft Concept" turns the chat into a title and
       │  note in the Manual tab for you to check; nothing is saved automatically.
       └─ editing: editing_concept_id is set at once, and the whole app is locked to this task
          until you save or discard. The lock is read from the server, so it survives closing the
          browser.
       ▼
  conclude: "saved" (concept created or updated) or "discarded"
       ▼
  chat archived; a new one can start
```

`ConceptCapture.draft_concept` turns the chat into a draft, revising the draft you already have
open if there is one. The model sees the last 12 messages (`CONCEPT_CHAT_HISTORY_WINDOW`) plus a
summary of recent evaluator notes across all concepts. An edit chat can start from a copy of a
review chat (`start_concept_edit_chat`); nothing said in it is written back to that review.

### Attachments

Messages in either chat can carry images and PDFs, up to 6 per message, stored in
`message_attachments` (`app/attachments.py`). The files go into the learning repo's
content-addressed asset store (`write_asset`, `learning_repo.py`), so they're backed up with
everything else. The model only receives the actual file contents for messages inside the chat's
history window (`_windowed_attachment_payloads`); older files drop out the same way older text
does, which keeps cost bounded in a long chat. Files from earlier turns are labelled as such, so
the model knows they were raised a few messages back.

### What carries over between sessions

Raw chat never carries over: every query for tutor messages is limited to one presentation, or to
one session and question. What carries over is structured history:

- **Earlier attempts at the same question** (`_attempts_for_question`), which the tutor sees. A
  question that has since been replaced has a different ID, so attempts at the old question
  aren't included.
- **The concept's evaluator notes** (`_concept_evaluator_notes`, `app/grading.py`), used by both
  the question generator and the tutor: up to 5 recent graded diagnoses across all past sessions.
  Ratings from buttons are included for their label but don't count toward the 5, because their
  diagnosis is only a placeholder ("user supplied a manual recall rating").

## 10. Talking to the model

*In short: one interface, two implementations (Claude and a test fake). Everything the model
returns is validated. Failures are tracked and block the app until fixed.*

**The interface.** `ModelGateway` (`model_gateway.py`) has two methods: `generate_structured`
for replies that must match a JSON schema, and `stream_text` for chat replies streamed piece by
piece. Each call names a `role`. There are seven:

| Role | Method | Used for |
|---|---|---|
| `question_generator` | structured | Writing a question (`generation.py`) |
| `evaluator` | structured | Grading a chat (`evaluator.py`) |
| `concept_drafter` | structured | Drafting a concept from a capture chat (`concept_capture.py`) |
| `roam_impact_check` | structured | Deciding whether an org-roam note change matters (§12) |
| `tutor` | streamed | Review tutor replies (`tutor.py`) |
| `tutor_chat` | streamed | Concept-capture chat replies (`concept_capture.py`) |
| (probe) | `probe()` | A one-token "ping" that checks whether a failing API works again |

Adding a new kind of model task means adding a branch for its role to both implementations, plus
a schema in `contracts.py`.

**`AnthropicModelGateway`** (`anthropic_gateway.py`) calls Claude. Structured calls use a forced
tool call against a schema for the role, and are retried up to 3 times if the model leaves out a
required field.

**`OpenAIModelGateway`** (`openai_gateway.py`) calls OpenAI's Responses API with the same prompts
and schemas, which it imports from `anthropic_gateway.py`. Structured calls ask for JSON in strict
schema mode. Strict mode needs every field listed as required, so optional fields are sent as
nullable and dropped from the reply when null.

**`DeterministicModelGateway`** (`local_gateway.py`) is the test fake. It makes no network calls
and decides its answers by keywords: an answer containing "again" or "wrong" is rated Again,
"hard" Hard, "easy" Easy, anything else Good; an empty last reply is ungraded; a roam change
mentioning "cosmetic" doesn't matter. The test suites use it so they're fast, free and give the
same result every time.

`model_gateway_from_env` (`config.py`) chooses between them using `TRAINER_MODEL_GATEWAY`. The
default is Claude; `openai` picks OpenAI, and the fake runs only when set to `stub`. Without the
chosen provider's key (and, for OpenAI, `TRAINER_OPENAI_MODEL`), the server won't start, and says
which setting to add.

**Validation** (`contracts.py`). `validate_assessment`, `validate_prepared_question`,
`validate_scheduling_signal`, `validate_schedule_decision`, `validate_tutor_grade` and
`validate_concept_draft` check everything the model returns before it reaches the database or
the scheduler. A malformed reply raises an error rather than quietly corrupting a schedule.

**Service health** (`service_health.py`). `TrainerApp` wraps the gateway in a
`HealthTrackedGateway`. A failed Claude call records an open problem; the next successful call
clears it. Dropbox uploads, Git backup pushes and background grading report problems the same
way. Each problem is a small JSON file next to the database, so the API server and every worker
run see the same state. While any problem is open, the browser shows a blocking screen naming
what failed and how to fix it, and `recheck_services` retries only the failing services, once
per worker cycle or when you press Retry.

## 11. Scheduling

*In short: a thin wrapper around the FSRS v5 library.*

`Scheduler.decide` (`scheduler.py`) takes an assessment and the concept's previous card state,
rebuilds an FSRS card from that state (`_card`), applies the rating and returns the new state and
`next_due_at`, checked by `validate_schedule_decision`. Ratings are fixed in
`contracts.RATING_LABELS`: 1 = Again, 2 = Hard, 3 = Good, 4 = Easy.

Every decision also records a `scheduler_config_revision`, a hash of the FSRS settings used
(target retention and fuzzing, from `scheduler_settings_from_env` in `config.py`), so a later
change to the settings is visible in the history. Fuzzing must stay off, because it would make
replaying events give different results. `is_due` is the "is this concept due now" check used
when a session's queue is built.

## 12. Optional: org-roam and Dropbox

*In short: the app can index an org-roam notes folder, turn notes into concepts, keep those
concepts in step with the notes, and write a concept out as a new note through Dropbox. None of
this runs unless you use it. All the code is in `app/roam_integration.py`.*

Once a concept is backed by a real `.org` file, the notes folder is in charge: changes flow from
roam to the app, and the app never writes to that file again.

```
  Your org-roam folder (synced by Dropbox)          This app's server
  ┌───────────────────────────┐                     ┌──────────────────────────────────┐
  │ *.org files with :ID:      │  "Choose Folder" or │ 1. index notes and links          │
  │ and [[id:...]] links       │ ──────────────────▶ │ 2. track which concepts and       │
  │                            │  roam_sync_watch.py │    questions depend on which note │
  │                            │                     │ 3. on a change: ask the model if  │
  │                            │                     │    it matters; if so, new question│
  │                            │                     │    and updated concept text       │
  │  <node_id>.org  ◀───────── │ ─ Dropbox upload ── │ 4. "Promote to Roam": write the   │
  │  (written once)            │                     │    concept out as a new note      │
  │                            │                     │ 5. app-side editing locked        │
  └───────────────────────────┘                     └──────────────────────────────────┘
```

1. **Indexing.** `sync_roam_nodes` accepts a batch of org files, sent either by the browser's
   "Choose Folder" import or by `services/worker/roam_sync_watch.py`, a watcher that checks the
   folder every few seconds and sends changed files to `/api/roam-nodes/sync`. `org_metadata.py`
   reads each file's `:ID:`, `#+title:` and `[[id:...]]` links; a file without an `:ID:` is
   skipped. A note is identified only by its `:ID:`, never by its path, so devices that mount the
   same synced folder in different places still agree on which note is which. Indexing alone
   never creates a concept: indexed notes wait in the "All Cards" page until you give one a deck
   (`create_concept_from_roam_node`).
2. **Dependencies.** `concept_roam_dependencies` and `question_roam_dependencies` record which
   notes each concept and question depends on: the concept's own note, and any linked notes the
   question generator drew on.
3. **Changes.** When a note's content changes, `_reevaluate_roam_dependents` asks the model (role
   `roam_impact_check`) whether the change matters for each dependent concept. Only if it does is
   the active question marked stale and a new one queued, so a typo fix doesn't use up a question.
   The concept's own title and text are updated from the note too (`_propagate_roam_node_to_concept`),
   as a `concept_updated` event so it survives a rebuild.
4. **Promoting.** "Promote to Roam" writes a concept out as a new note, `<node_id>.org`, through
   the Dropbox API (`_promote_concept_to_roam_node`, `_attempt_roam_dropbox_sync`). It is refused
   if Dropbox isn't configured. Because the file is new, there's nothing to overwrite. If the
   upload fails, `concepts.roam_dropbox_sync_pending` is set and the worker retries
   (`sync_pending_roam_dropbox_concepts`); `/api/health` reports how many are pending, which the
   home screen shows.
5. **Editing lock.** Once a concept has a `roam_node_id`, the app refuses to edit it
   (`_update_concept`); you edit the note instead. The browser disables the matching buttons, but
   the server's refusal is what enforces it.

Dropbox access goes through a `DropboxGateway` (`dropbox_gateway.py`) shaped like the model
gateway: `DropboxApiGateway` makes the real calls, and `NullDropboxGateway`, used when Dropbox
isn't configured, does nothing.

The **Roam Viewer** (`apps/web/src/components/RoamViewer.tsx`) browses the note graph using
`get_roam_node` and `get_roam_node_graph`, which returns the notes within a few links of a
starting note (at most 4), so the graph can be expanded step by step.

## 13. The API server

*In short: one hand-written dispatcher that maps each URL to a `TrainerApp` method.*

`TrainerRequestHandler._api` (`services/api/server.py`) is a chain of
`if method == ... and parts == [...]` checks, each unpacking the JSON body and calling one
`TrainerApp` method. Every route that changes something passes its `idempotency_key` straight
through (§7). The two chat routes (`tutor-stream` and `concept-chats/current/messages`) answer
with a `text/event-stream` instead of JSON; `_stream_events` writes one SSE frame per event and
ignores a client that disconnects.

`GET /api/health` returns `ok`, `model_gateway` (shown in the header as "Backend ready: ..."),
`learning_repo_revision`, `dropbox_configured`, `pending_roam_dropbox_sync_count` and
`service_problems` (which drives the blocking error screen).

**Password.** If `TRAINER_AUTH_USERNAME` and `TRAINER_AUTH_PASSWORD` are both set, every request,
including static files and uploaded images, needs HTTP Basic auth (`_authenticated`). If they
aren't set, there's no password, which suits local use.

`TrainerApp` is built once per process, on the first request, behind a lock (`get_app`), so two
simultaneous first requests can't both initialise the learning repo.

## 14. The browser app

*In short: React + TypeScript, built with Vite. Server data is fetched through react-query hooks;
almost nothing is stored in the browser, except for offline use (§15).*

- **`App.tsx`** lays out the home view (Decks and Concepts, side by side on wide screens or as
  tabs on narrow ones), the Review view (opened by a deck's Review button, left with Back) and the
  full-screen "All Cards" page. It also enforces the concept-edit lock: when the current concept
  chat has an `editing_concept_id`, only the concept panel and a lock banner are shown.
- **Components** (`apps/web/src/components/`): `DeckPanel`, `ConceptPanel`, `ConceptDetailView`,
  `ConceptChatPanel`, `ReviewPanel`, `TutorPanel`, `AllConceptsPanel`, `RoamViewer` and
  `ServiceProblemScreen`, each a self-contained panel built on the hooks below.
- **Hooks** (`apps/web/src/hooks/`): `useDecks`, `useConcepts`, `useSession`, `useTutorChat`,
  `useConceptChat` and others are thin react-query wrappers around `apps/web/src/lib/api.ts`,
  which has one typed function per API route.
- **Transport** (`apps/web/src/lib/trainerTransport.ts`): `apiJson` wraps `fetch` and throws on an
  error response; `apiStream` turns an SSE response into typed events; `idempotencyKey` and
  `pendingMutationKey` make and remember idempotency keys (§7).
- **Shared state**: `AppStateContext` holds UI state that isn't server data (selected deck,
  active session, active tab). `ErrorContext` and `FeedbackContext` carry the error popup and
  status messages. `QueryProvider` sets up react-query and sends failed queries to the error
  popup.

## 15. Offline support

*In short: while online, the app keeps a copy of each deck's open session on the device. Offline,
you can keep reviewing and make simple edits; changes are queued and sent once you're back online.*

- **Knowing when you're offline** (`useOnlineStatus.ts`). `navigator.onLine` can say "online" on
  a Wi-Fi login page with no real internet, so the app also polls `/api/health` and treats a
  request that never reaches the server as offline. All components share one cached answer, so
  they always agree.
- **What's stored** (`offlineStore.ts`, in IndexedDB): `offlineSessions` (each deck's session
  from the server, plus this device's progress through it), `conceptsCache` (every concept,
  for browsing and editing) and `pendingActions` (changes waiting to be sent, each with the
  idempotency key it will be sent with, so an interrupted send is safe to retry).
- **Keeping the copy fresh** (`syncAll`, `offlineSync.ts`). It runs on load, on reconnecting,
  every 5 minutes (`useAutoSync`) and from the Sync button. It first sends pending changes, then
  calls `POST /api/offline-sessions` (`sync_offline_sessions`, `app/offline_review.py`), which
  returns every deck's open session, opening one for any deck with cards due. These copies
  include the reference answers, since there's no server to ask once offline. Devices never
  create sessions themselves.
- **Reviewing offline** (`offlineQueue.ts`, `useOfflineReview.ts`). `offlineQueue.ts` is a port of
  `session_queue.py`, tested against the same cases, so cards come up in the same order as they
  would on the server. `ReviewPanel` switches between online and offline versions with the same
  interface. Revealing an answer offline is local only.
- **Editing offline.** The chat-based editor needs the server, so offline, `ConceptDetailView`
  shows a simple edit form instead, only for concepts not backed by roam. Creating, editing and
  promoting concepts offline (`useConcepts.ts`) queue a pending action instead of calling the API.
  New concepts appear only after they've been sent, since their ID comes from the server.
- **Catching up** (`syncOfflineQueue`). Pending actions are sent in order and removed once
  answered. An offline rating goes to `POST /api/decks/{id}/offline-ratings`
  (`_rate_offline_question`), which rates that exact question whatever the session's order. The
  server wins conflicts: a rating is dropped as `superseded` if the question was reviewed
  elsewhere in the meantime, or as `not_due` if it left the session. Dropped ratings are reported
  to you. Sessions are re-downloaded only after every pending action has been answered, so
  unsent progress is never lost.
- **The app itself** (`vite-plugin-pwa`, `vite.config.ts`) is cached by a service worker, so it
  can open with no network at all.

## 16. Running it and testing it

**Deployment.** The intended shape is a single small Linux server:

- a reverse proxy such as Caddy terminates HTTPS and forwards to the API server on
  `127.0.0.1:8000`;
- one service runs the API server and restarts it if it fails;
- a timer runs `python3 -m services.worker.run_worker` every 60 seconds;
- settings live in a `.env` file at the project root, which both read at startup.

Code can be copied to the server (for example with `rsync`), so the server doesn't need Git
credentials for this repository. The learning repo's optional backup push is configured
separately (`TRAINER_LEARNING_REPO_REMOTE`, see the README). `docs/DEPLOYMENT.md` walks
through setting one up.

**Python tests** (`tests/`, run with `python -m unittest discover -s tests`) exercise `TrainerApp`
directly with the test fake (§10), so they cost nothing and always give the same results.
`TestSandbox` (`tests/sandbox.py`) gives each test its own temporary database, learning repo and
log folder. `test_e2e.py` drives full workflows through the real HTTP layer.

**Browser tests** (`apps/web/e2e/`, configured in `apps/web/playwright.config.js`) run the built
app against a real server, also using the test fake, in Chromium, Firefox and WebKit; an `api`
project (`api.spec.js`) tests the API without a browser. Specs are grouped by feature, for
example `review.spec.js`, `concept-chat.spec.js`, `offline.spec.js`, `roam.spec.js` and
`service-health.spec.js`.

Because the fake's answers depend only on keywords in its input, a test can type "this was hard"
and expect the rating Hard. Every model-driven feature therefore has to be implemented in both the
Claude gateway and the fake.

---

# Part 3: Reference

## 17. Every event type

Applied by `Projector._apply` (`projector.py`).

| Event type | Effect on SQLite |
|---|---|
| `deck_created` / `deck_deleted` | Add or remove a `decks` row. |
| `concept_created` / `concept_updated` | Insert or replace a `concepts` row; re-link its roam dependencies if it has a `roam_node_id`. |
| `concept_deck_assigned` | Change a concept's `deck_id`. |
| `concept_promoted_to_roam_node` | Point a concept at a new roam note ID (the note itself isn't an event). |
| `roam_dropbox_sync_queued` / `roam_dropbox_sync_resolved` | Set or clear `concepts.roam_dropbox_sync_pending`. |
| `question_activated` | Retire the concept's previous active question, insert the new one, link its roam dependencies. |
| `review_session_started` | Insert a `review_sessions` row with its starting queue. |
| `question_presented` | Insert a `review_presentations` row; update the session's focus and queue. |
| `answer_revealed` | Move a presentation from `presented` to `answer_revealed`. |
| `presentation_focused` | Change which presentation the session shows, without changing the queue order. |
| `review_session_completed` / `review_session_stopped` | Update the session's status and queue; save any open retries. |
| `review_attempt_submitted` | Insert a `review_attempts` row and link it to its presentations. |
| `manual_rating_submitted` | Insert the attempt, assessment and schedule decision together; close the presentation; open the next one if any. |
| `presentation_finished_from_chat` | Finish Concept / Finish Session: insert the attempt; if graded, the assessment and decision, and queue a new question; close every presentation it covers; advance the queue. |
| `review_attempt_assessment_failed` | Mark an attempt `assessment_failed`. |
| `assessment_recorded` / `schedule_decided` | Insert an `assessments` or `schedule_decisions` row. |
| `tutor_message_recorded` | Insert `tutor_messages` rows. |
| `tutor_grade_recorded` | Insert a `tutor_grades` row. |
| `concept_chat_created` / `concept_chat_concluded` / `concept_chat_message_recorded` | Maintain the concept chat and its messages. |
| `generation_batch_created` / `generation_batch_completed` | Maintain the question to-do lists. |
| `evaluation_batch_created` / `evaluation_batch_completed` | Legacy evaluation batches (§18). |
| `idempotency_recorded` | Restore an `idempotency_keys` row, so keys still work after a rebuild. |

## 18. Leftovers from earlier designs

These exist so that older databases and event histories still load. New code doesn't use them,
but you'll meet them when reading the schema.

- **Evaluation batches.** `evaluation_batches`, `evaluation_batch_concepts` and
  `generation_batches.session_id` come from a design where grading happened per closed session
  in the worker. Nothing creates them any more; `process_evaluation_batches` (`app/grading.py`)
  still drains any old rows.
- **`stopped` sessions.** The schema allows a `stopped` status, and the `review_session_stopped`
  event still applies, but sessions now only ever end as `completed`.
- **Single-attachment columns.** `attachment_path` and `attachment_media_type` on
  `tutor_messages` and `concept_chat_messages` are no longer written; `message_attachments`
  replaced them. They're kept to avoid a column-drop migration.
- **Pre-FSRS card state.** `Scheduler._card` treats a `stub-fsrs-compatible` state, from before the
  real FSRS library was added, as a new card.
- **One-time roam migrations.** `dedupe_org_backed_concept_files` and
  `migrate_promoted_concepts_to_dropbox` (`app/roam_integration.py`) fixed up data created before
  the current roam rules.
