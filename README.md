# zettelkasten-trainer

**Zettelkasten meets spaced repetition meets an LLM coach.**

Flashcards are good at keeping facts in your head, but they test whether you recognize a fixed
wording, not whether you understand the idea. Review the Bellman equation as a card for a month and
you can recite it, yet still freeze when asked to use it on a small problem. zettelkasten-trainer keeps
the part of spaced repetition that works, a scheduler that brings each idea back just before you'd
forget it, and replaces the static card with a coach. You write down the ideas you want to keep as
notes. An LLM asks you about them from a different angle every time, talks your answers through with
you, and grades how well you actually understood. Your notes stay plain files that you own.

The Zettelkasten part is optional. If you keep your notes in [org-roam](https://www.orgroam.com/),
where each idea is a small note linked to the ideas it builds on, the trainer reads those links
too. Questions about a note are written with its linked notes in view, and when you change a note,
the questions that depend on it are checked and replaced if needed. Without org-roam everything
else works the same, and each concept is a standalone Markdown note.

![The tutor coaching a review answer](docs/images/05-tutor.png)

- **Set it up and use it:** this file.
- **Connect it to your org-roam Zettelkasten (optional):** [section 4](#your-org-roam-zettelkasten-optional).
- **How it's built:** [`ARCHITECTURE.md`](ARCHITECTURE.md).
- **Run it on your own server:** [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

---

## 1. How it works, from your side

You put **concepts** into the app: a definition, a proof idea, a paragraph from a paper, a
screenshot of a diagram you talked through with the tutor. A concept is a Markdown note, and it is
the thing you edit when you realize something in it is wrong. You never write questions.

In the background, the app's **worker** reads each new concept and asks the model for one focused
question about it, with a hidden reference answer. Questions are prepared ahead of time, so a review
never waits for the model.

When you press **Review** on a deck, the app shows you the questions that are due. For each one you
can do one of two things:

- **Answer it in your head, reveal the answer, and rate yourself**: Again, Hard, Good or Easy.
  Fast, like Anki.
- **Talk it through with the tutor.** Type your answer, ask for a hint, attach a photo of your
  handwritten working. When you finish, an evaluator grades the whole conversation.

Either way, the grade goes to a standard spaced-repetition scheduler (FSRS) that decides when the
concept is due again. When you pass a question, the next time that concept comes up you get a
**different** question about it, so you can't just memorize the wording. When you fail one, the same
question comes back later in the session.

If you use org-roam, your notes can be concepts too: you pick which notes to study, and each one
keeps its links to the rest of your Zettelkasten. See
[Your org-roam Zettelkasten](#your-org-roam-zettelkasten-optional).

Everything you do is saved as plain files in a local Git repository on your machine (or your
server). Nothing is locked into a database you can't read, and nothing is ever rewritten.

| Word | Meaning |
|---|---|
| **Deck** | A collection you study together, e.g. "Linear algebra". Each concept belongs to one deck, and scheduling is per deck. |
| **Concept** | A Markdown note you want to retain. Stable; you edit it, you don't answer it. |
| **Question** | Written by the model from a concept. Disposable: replaced after you pass it, or after you edit the concept. |
| **Review session** | One run through a deck's due questions. It stays open if you walk away, so you can resume it. |
| **Roam note** | Optional. A note in your org-roam folder. It becomes a concept once you give it a deck; its links to other notes feed into its questions. |

It is a **single-user, self-hosted** app: you run it on your laptop or on a small server, and you
bring your own model API key (Anthropic or OpenAI). There are no accounts beyond an optional
password.

---

## 2. Setup

### The fastest way: let a coding agent do it

Setup is a handful of ordinary commands, but a coding agent (Claude Code, Codex, Cursor and the like)
gets through it much faster and fixes anything that differs on your machine. Clone the repo, open
your agent in it, and ask:

> Set up zettelkasten-trainer locally following README.md section 2. Start the server and the worker,
> and tell me the URL to open.

Put your API key into `.env` yourself (see "Configure" below) rather than pasting it into a chat.
The rest of this section is what the agent will do.

### What you need

- Python 3.10 or newer
- Node.js 20 or newer (only to build the web app)
- Git
- An API key for [Anthropic](https://console.anthropic.com/) (the default) or OpenAI

### Install

```bash
git clone https://github.com/alexander-karaev/zettelkasten-trainer.git
cd zettelkasten-trainer
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
npm --prefix apps/web install
npm --prefix apps/web run build      # the server serves the built app from apps/web/dist
```

### Configure

All settings live in a `.env` file in the project root. It is ignored by Git, so your key, your
paths and your server details never end up in the repository. Start from the example:

```bash
cp .env.example .env
```

Then open `.env` and set `ANTHROPIC_API_KEY`. The model defaults to `claude-sonnet-5`; change
`TRAINER_ANTHROPIC_MODEL` to use another. By default your data is kept in `data/` and
`learning_repo_dev/` inside the project folder, both ignored by Git; set `TRAINER_DB_PATH` and
`TRAINER_LEARNING_REPO` to keep it elsewhere. The full list of settings is in
[section 6](#6-settings).

### Run

The app has two processes: the server, and the worker that writes questions. Run each in its own
terminal, with the virtual environment active:

```bash
python services/api/run_api.py
```

```bash
while true; do python services/worker/run_worker.py; sleep 60; done
```

Open <http://127.0.0.1:8000> and continue with [Getting started](#3-getting-started-your-first-session).

On a server, a systemd timer runs the worker every minute instead of the loop above:
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) covers that, plus HTTPS and a password.

### Trying it without an API key

Set `TRAINER_MODEL_GATEWAY=stub` to swap the model for a deterministic offline stand-in that gives
canned replies and makes no network calls. It's what the tests use, and it's enough to click
through the app, but not to study with. Point it at its own `TRAINER_DB_PATH` and
`TRAINER_LEARNING_REPO` so its canned cards don't mix with your real ones.

---

## 3. Getting started: your first session

The screenshots below follow one real session, with Claude as the model.

### Create a deck

The home screen has your **decks** on the left and the **concept** editor on the right. Type a deck
title, click **Create**, and the new deck becomes the one new concepts go into. Each deck shows, in
red, how many questions are due.

![The home screen with three decks](docs/images/01-home.png)

### Add a concept

The quickest way is the **Manual** tab: a title and a Markdown note, with a live preview next to it.
LaTeX works (`$…$`, `$$…$$`).

If you'd rather think out loud first, use the **Chat** tab. Ask the tutor about whatever you're
learning, attach a screenshot or a PDF if it helps, and keep going until it makes sense.

![Asking the tutor about SARSA and Q-learning in the concept chat](docs/images/02-concept-chat.png)

Then click **Draft Concept**. The tutor turns the conversation into a note in the Manual tab. Edit it
as much as you like (or go back to Chat and ask for changes), then click **Save Concept**. Nothing
is saved until you do.

![The drafted concept in the Manual tab, ready to edit and save](docs/images/03-draft.png)

### Wait a minute for the first question

The worker picks up new concepts within a minute and writes a question for each. The deck's due
count goes up when it's done; press **Refresh** if you're impatient.

### Review

Click **Review** on the deck. Each question is written from one of your notes, and it is rarely a
"recite the note" question. Here the note was the Bellman equation itself, and the question is a
small problem that needs it.

![A review question generated from a note about the Bellman equation](docs/images/04-question.png)

### Talk it through with the tutor

Below the question is a chat with the tutor. Write your answer, or where you're stuck. The tutor
won't just hand over the solution if you ask for a hint. The coloured badge is its running guess at
your grade.

![The tutor giving a hint, with a live grade badge](docs/images/05-tutor.png)

When you're done, click **Finish Concept**. The evaluator reads the whole conversation, grades it,
and the scheduler decides when this concept comes back. The next question appears.

![The concept graded from the chat, and the next question shown](docs/images/06-graded.png)

### Or the quick way: reveal and rate

When you know the answer, skip the chat: click **Show Answer**, compare, and rate yourself
**Again**, **Hard**, **Good** or **Easy**. **Again** brings the same question back later in the
session.

![The reference answer and the four rating buttons](docs/images/07-answer.png)

### Next time

When a concept you passed comes up again, the worker has written a new question about it from a
different angle. Keep adding concepts as you learn; the scheduler takes care of when to see them.

### On your phone

The same app works on a narrow screen, with **Decks** and **Concepts** as tabs. It keeps a copy of
your open sessions on the device, so you can review with the rating buttons even without a
connection; see [Offline](#offline).

<img src="docs/images/08-mobile.png" alt="The home screen on a phone" width="300">

---

## 4. Features in detail

### Decks

- **Create** a deck by typing a title and clicking **Create**.
- Each deck shows how many cards are **due** in red.
- **Review** opens the deck's session: a new one, or the one you left open.
- **Delete** a deck by pressing and holding its row, then typing `delete`. Only empty decks can be
  deleted.

### Adding concepts

The **Deck** dropdown chooses where new concepts go. There are four ways to add one:

- **Manual:** type a title and a Markdown body, click **Save Concept**.
- **From Files:** pick one or more `.md`, `.txt` or other text files. Each becomes a concept with the
  file's full text. The title is the one you typed, else a `#+title:` line in the file, else the
  filename.
- **Choose Folder:** imports every file with a given extension directly inside a folder. With the
  `org` extension it indexes org-roam notes instead; see
  [Your org-roam Zettelkasten](#your-org-roam-zettelkasten-optional).
- **Chat:** talk to the tutor about something, attach screenshots or PDFs (up to 6 per message, 15
  MB each), then click **Draft Concept**. The tutor writes a draft into the Manual tab for you to
  check and edit; nothing is saved until you click Save. You can switch between Chat and Manual
  freely, and ask the tutor to revise what's in the Manual fields ("make it shorter"). **Discard
  draft** throws the chat away. There is only ever one draft chat at a time.

LaTeX works everywhere: `$…$`, `$$…$$`, `\(…\)`, `\[…\]`.

### Reviewing

1. Read the question.
2. Optionally discuss it with the tutor. You can type, or attach a photo or PDF.
3. **Show Answer** reveals the reference answer.
4. Rate yourself **Again / Hard / Good / Easy**, which moves on to the next question. **Next** skips
   without rating.

**Again** brings the exact same question back later in the session, and into the next session if
you never get it right. A retry starts blank: you won't see your earlier answer.

If you discussed a question with the tutor instead of rating it, there are two ways to get it
graded:

| You... | It's graded... |
|---|---|
| clicked a rating button | immediately, with the grade you chose |
| clicked **Finish Concept** after a chat | immediately, by the evaluator, from the whole conversation |
| chatted but never rated or finished it | in the background, right after you click **Finish Session** |

If your last reply was obviously cut off, the evaluator marks it *ungraded* rather than guessing:
nothing is scored and the question stays as it was.

A session ends by itself when you've been through every question. If you walk away in the middle, it
stays open and **Review** resumes it, chat history included. **Finish Session** closes it at any
time.

The **Active Questions** panel lists the questions in play; click one to go back to its chat. The
badge on each shows the tutor's live guess at your grade. It's informational; the real grade comes
from your rating or the evaluator.

### Fixing a concept mid-review

If you realize the note itself is wrong, not your answer, click **Edit Concept**. It opens a chat
seeded with the discussion you were having, with the concept's saved text in the Manual tab. Fix it
by chatting or by hand, then save: the concept is updated in place and its question is replaced. The
whole app is locked to this edit until you save or discard it, even across a page reload.

### Offline

The app keeps a copy of every deck's open session and every concept on your device, refreshed in the
background (**Sync** forces it). With no connection you can still review synced decks with the
rating buttons, and add or edit concepts; everything is sent when you're back online. The tutor
needs the server, so chat doesn't work offline. If a card you rated offline was reviewed on another
device in the meantime, the server's version wins and the app tells you which ratings were dropped.

### Your org-roam Zettelkasten (optional)

A Zettelkasten is a collection of small notes, one idea each, linked to the ideas they build on.
Over time the links matter as much as the notes: they are how one idea explains another.
[org-roam](https://www.orgroam.com/) is a Zettelkasten for Emacs that keeps each note as a plain
`.org` file with an `:ID:` and `[[id:...]]` links to other notes.

The trainer works without it. If you use it, connecting the two gives you:

- **Your notes as study material.** Your notes are indexed, but none of them is scheduled until
  you choose it: open **All Cards** and pick a deck for a note to turn it into a concept. The
  rest of your Zettelkasten stays as context.
- **Questions that know the neighbourhood.** When the worker writes a question for a concept that
  comes from a note, it also gets the notes that note links to (up to five), for example a
  definition the idea assumes. Concepts you add in the app don't have links and are asked about
  on their own.
- **Questions that follow your edits.** Your notes stay in charge. A concept that comes from a note
  is read-only in the app: you edit the note in Emacs, and the next sync brings the change in. When
  a note or one of its linked notes changes, the model decides whether the change matters for the
  current question. If it does, the question is replaced; a typo fix doesn't use one up.
- **A view of the links.** **Open in Roam** shows a note and a graph of its links, which you can
  expand a step at a time.
- **Ideas from the tutor back into your notes.** If your org-roam folder lives in Dropbox, a
  concept's **Promote to Roam** button writes it into the folder as a new `.org` note, so an idea
  you worked out with the tutor joins your Zettelkasten. Setup is below.

To connect it:

1. On the Concept panel, enter `org` as the file extension, click **Choose Folder** and pick your
   org-roam folder. This indexes the notes and their links; it doesn't create concepts. It reads
   only the notes directly in that folder, not in subfolders; the watcher below reads them all.
2. Open **All Cards** and give a deck to the notes you want to study.
3. Choose Folder again whenever you've changed notes, or let the watcher below do it for you.

### Optional integrations

None of these is needed; each one does nothing until you configure it.

- **Backing up your data to a Git remote.** Set `TRAINER_LEARNING_REPO_REMOTE` (and a token or SSH
  key) and every worker run pushes your learning repo there. Any Git host works.
- **Keeping org-roam in sync automatically.** `services/worker/roam_sync_watch.py` watches your
  roam folder and sends changes to the server. Give it the folder and server on the command line
  (`--folder`, `--server-url`, or `TRAINER_SERVER_URL`), and the password through
  `TRAINER_AUTH_USERNAME` / `TRAINER_AUTH_PASSWORD` in its environment rather than as flags, which
  other processes could read. It doesn't read `.env`. To run it at login on macOS,
  wrap it in a `launchd` agent.
- **Promote to Roam via Dropbox.** If your org-roam folder lives in Dropbox, set the
  `TRAINER_DROPBOX_*` settings and a concept's **Promote to Roam** button writes it into that
  folder as a real `.org` note. You need to register your own Dropbox app (Full Dropbox access) at
  [dropbox.com/developers/apps](https://www.dropbox.com/developers/apps) and complete its OAuth
  consent once to get a refresh token. A failed upload is retried by the worker.

---

## 5. Where your data lives

The **learning repository** (`TRAINER_LEARNING_REPO`) is the permanent record: plain files and
ordinary Git commits, never rewritten.

```
decks/<deck-id>/deck.yaml
concepts/<concept-id>.md          # your Markdown, with YAML front matter
events/YYYY/MM/DD/<event-id>.json # one file per change, append-only
generated/questions/<concept-id>/<question-id>.json
assets/<sha256>.<ext>             # attached images and PDFs
```

The SQLite database (`TRAINER_DB_PATH`) is only a fast copy of that repository and can be rebuilt
from it at any time with `python services/worker/run_worker.py --rebuild-projection`. Back up the
learning repository; the database is disposable.

---

## 6. Settings

Set these in `.env` (see [`.env.example`](.env.example)). Variables already exported in your shell
take precedence.

| Variable | Default | Purpose |
|---|---|---|
| `TRAINER_DB_PATH` | `data/trainer.sqlite3` | SQLite database file |
| `TRAINER_LEARNING_REPO` | `learning_repo_dev` | Folder of the Git learning repository; created if missing |
| `TRAINER_WEB_ROOT` | `apps/web/dist` | Built web app the server serves |
| `TRAINER_HOST` | `127.0.0.1` | Address the server listens on |
| `TRAINER_PORT` | `8000` | Server port |
| `TRAINER_LOG_DIR` | unset | Folder for JSON Lines diagnostics (`trainer.jsonl`) |
| `TRAINER_MODEL_GATEWAY` | `anthropic` | `anthropic`, `openai`, or `stub` (canned replies, no network) |
| `TRAINER_ANTHROPIC_MODEL` | `claude-sonnet-5` | Claude model id |
| `ANTHROPIC_API_KEY` | — | Required with the `anthropic` gateway |
| `TRAINER_OPENAI_MODEL` | — | OpenAI model id, e.g. `gpt-5`; required with the `openai` gateway |
| `OPENAI_API_KEY` | — | Required with the `openai` gateway |
| `TRAINER_SCHEDULER_DESIRED_RETENTION` | `0.9` | FSRS target retention, between 0 and 1 |
| `TRAINER_SCHEDULER_ENABLE_FUZZ` | `false` | Must stay `false`: fuzzing would break deterministic replay |
| `TRAINER_AUTH_USERNAME` / `TRAINER_AUTH_PASSWORD` | unset | Turn on password protection (HTTP Basic Auth) when both are set |
| `TRAINER_LEARNING_REPO_REMOTE` | unset | Git URL to push the learning repo to after every worker run |
| `TRAINER_LEARNING_REPO_REMOTE_TOKEN` | unset | Access token for an `https://` remote |
| `TRAINER_LEARNING_REPO_REMOTE_USERNAME` | `x-token-auth` | Username sent with that token (Bitbucket needs `x-token-auth`; GitLab e.g. `oauth2`) |
| `TRAINER_LEARNING_REPO_REMOTE_SSH_KEY` | unset | Private key file for an SSH remote, instead of a token |
| `TRAINER_DROPBOX_REFRESH_TOKEN` / `_CLIENT_ID` / `_CLIENT_SECRET` | unset | Turn on Promote to Roam via Dropbox |
| `TRAINER_DROPBOX_ROAM_FOLDER` | unset | Your org-roam folder's path inside Dropbox, e.g. `/notes/roam` |

The OpenAI gateway uses the same prompts, which were written and tuned for Claude.

---

## 7. The worker

The worker does the slow model work: writing questions and grading sessions you finished. One run
does everything pending and exits. Other modes:

```bash
python services/worker/run_worker.py --evaluate-only
python services/worker/run_worker.py --generate-only
python services/worker/run_worker.py --rebuild-projection   # rebuild SQLite from the learning repo
python services/worker/run_worker.py --clear-db             # wipe the database, keep the learning repo
python services/worker/run_worker.py --clear-dev-state      # wipe database AND learning repo (destructive)
python services/worker/run_worker.py --clear-logs           # empty TRAINER_LOG_DIR
python services/worker/run_worker.py --sync-roam-dropbox    # retry pending Dropbox uploads now
```

---

## 8. Development and tests

```bash
python -m unittest discover -s tests -v     # Python tests
npm --prefix apps/web test                  # web unit tests and static checks
npm --prefix apps/web run build             # type-check and production build
```

Browser end-to-end tests (Playwright) start a real server per test with its own database, learning
repo and the stub model:

```bash
npm --prefix apps/web run test:e2e:install
npm --prefix apps/web run test:e2e
npm --prefix apps/web run test:e2e -- --project=chromium   # one browser, faster
```

With `TRAINER_MODEL_GATEWAY=stub`, the evaluator grades only from your last reply: empty means
ungraded; containing `again` or `wrong` means Again; `hard` means Hard; `easy` means Easy; anything
else means Good. The tutor streams fixed text using the same convention.

`ARCHITECTURE.md` is the place to start before changing anything.

---

## 9. Troubleshooting

- **The whole app is replaced by "… is failing".** A call to the model provider, the Git backup
  remote or Dropbox failed and hasn't succeeded since. The screen names the setting to fix. Fix it
  in `.env`, restart the server, and press **Retry now**. Your data is safe meanwhile.
- **"API key is invalid".** Update the key in `.env` and restart the server. On a deployed server,
  it's the server's own `.env` that counts, not the one on your laptop.
- **"Failed to fetch".** The request never reached the server, often a flaky connection. Press
  **Refresh** and try again. An empty list after this usually means the fetch failed, not that data
  is gone.
- **No questions in a new deck, or an old question after editing a concept.** The worker hasn't run
  since. Wait a minute (or run it by hand), then **Refresh**.
- **Review resumes an old session.** You left it open. **Finish Session**, go **Back**, and press
  **Review** again for a fresh one.

---

## License

Copyright (c) 2026 Alexander Karaev. Released under the MIT License; see [`LICENSE`](LICENSE).
Third-party components and their licenses are listed
in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
