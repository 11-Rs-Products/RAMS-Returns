# How RAMS works

## Layers

```
app.py                 page list and startup
rams/ui/               one file per page; shows data and calls services
rams/ai/               chat, prompts, tools, memory extraction
rams/services/         all rules and storage; knows nothing about the UI or the AI
rams/db.py, schema.sql connections, tables, upgrades
rams/accounts.py       whose data is open, and their private keys and links
start.py, website/     starting on your own computer, and as a website
```

RAMS runs for one student on their own computer, or as a website for many. `accounts.py` hides the difference, so nothing else
should read a key from the environment, open a database by path, or start a thread without `accounts.acting_as`. See [WEBSITE.md](WEBSITE.md).

Calls go downwards only. A rule that matters (a time clash, a deadline, a score) belongs in `services`,
where the UI and the chat both get it and tests can reach it.

| Service | Responsibility |
|---|---|
| `tasks`, `availability` | Tasks, weekly routine, one-off commitments, input validation |
| `habits` | When and how much the student studies. The planner, "what now" and every time check read it from here, so no other code should assume study hours |
| `planning` | Allocates study time, plans, proposals, replanning, "what now", workload simulation |
| `hackathon_feeds` | Reads the public listings of Unstop and Devpost, including Unstop's internships |
| `internships` | Pay, weekly hours and fees in a listing, and whether an internship fits around classes |
| `opportunities` | Search, saving, refreshing, provenance, duplicates. Reads web pages only as a fallback |
| `importer` | Calendar files, and saving rows the student approved (`rams/ai/document_reader.py` reads pictures, PDFs and text) |
| `calendar_sync` | Mirrors online calendars into one-off commitments (`source = 'calendar'`) from a background thread. Read only. Each event name can be busy, study time or ignored (`calendar_choices`) |
| `background` | The loop that runs the small jobs below for every student, twice a minute |
| `reminders` | Notifications on the student's own computer, each sent once |
| `phone` | Phone reminders through ntfy. Hands over three days at a time and moves or cancels them when the plan changes |
| `google_calendar` | Writes the accepted plan into a calendar of its own in Google. One way. Compares with what is there, so it repairs itself |
| `pace` | Real time against estimates. Used by planning when the student turns it on |
| `eligibility`, `ranking` | Rule-based checks and a 100-point score with reasons |
| `pipeline` | "Do I have time?", an opportunity's tasks and its stage |
| `drafts` | Notes and emails: what may be said, a check for untraceable claims, the signature. `rams/ai/writer.py` writes them. Nothing sends |
| `teams` | Members, shared free time, owners, overload |
| `shared_teams` | Teams between accounts, website only. Each is a small RAMS database, so `teams` works on it unchanged; `locate` checks membership first |
| `connections` | Ends everything above that reaches outside, before data is erased |
| `memory`, `profile` | Facts about the student, with history and conflicts |
| `conversations`, `settings`, `data_export`, `calendar_export` | Storage and export |

## Rules worth knowing

**Planning.** `_allocate` is a pure function: tasks, blocked time and the current moment go in, sessions come out.
It is run deadline-first and priority-first, and the result with less priority-weighted unfinished work wins.
Nothing is planned in the past, over blocked time, or after a deadline unless the task is already overdue.
Every task that does not fit is reported. The capacity check runs the same allocator with and without the new
work and compares the two.

**Plans are proposals.** New plans are saved as `draft`. The `active` plan keeps working until the student accepts
the draft. Sessions moved by hand keep their place when replanning.

**Time.** A date without a time means the end of that day in the student's zone (`RAMS_TIMEZONE`, else the
computer's). Always use `rams.timeutil`, never `datetime.now(timezone.utc).date()` for "today".

**Overnight routines** such as sleep are stored as two blocks, one on each side of midnight.

**Opportunity dates** carry their source. Dates the student entered are only replaced by an official source.
Skills never make someone ineligible. Missing facts give "unconfirmed", never a guess.

## What the AI may do

Both providers go through `rams/ai/runtime.py`:

1. Every function in `TOOLS_REGISTRY` is offered to the model, without the parameters in `HIDDEN_PARAMS`.
2. Tools in `CONFIRM_TOOLS` do nothing when called. They save a pending action, and only a click in the app runs it.
3. Every call is written to `action_log`.
4. If the model fails midway or says nothing, `describe_turn` reports what really ran.

RAMS runs the tool loop itself for both providers. The Gemini SDK can do it too, but it ended streams without an answer.

Gemini falls back to another model only if nothing has been said or done yet, so an action can never run twice.
Text from web pages is treated as data. The UI shows it through `escape`, so it cannot add links or images.

To add a tool: write the rule in a service, add a function with type hints and a docstring to `rams/ai/tools.py`,
register it, and add it to `CONFIRM_TOOLS` if it deletes or bulk-changes anything.

## Database

`schema.sql` is the only definition. To add a table or column, edit it: on the next start RAMS compares it with
the file on disk and adds what is missing. It never drops or renames, so do that by hand with a backup.

## Tests

`tests/testing_env.py` must be the first import in a test file; it points RAMS at a temporary database.
`test_ui.py` opens every page empty and with `demo_data.py`. `test_feeds.py` covers hackathon search, `test_internships.py` internships, `test_drafts.py` drafts, `test_calendar_sync.py` calendar sync, `test_accounts.py` keeping students apart, `test_habits.py` study hours, `test_connections.py` phone reminders and Google Calendar against pretend services, `test_shared_teams.py` shared teams, `test_voice.py` voice and `test_assist.py` import,
reminders and pace. `test_mvp.py` and `test_hardening.py` hold regression tests. GitHub runs everything on each push.
