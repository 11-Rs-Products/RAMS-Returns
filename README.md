# RAMS

**Know the context. Plan the next move. Help get it done.**

RAMS is a planner for students that knows whether you actually have time. It fits study around your
classes, tells you what to do now, and shows what would slip before you say yes to a hackathon or internship.

Use it on your own computer, with no account and your data in one file there. Or run it as a
[website](docs/WEBSITE.md), where every student signs in and has private storage.

## Start on your own computer

1. Install [Python](https://www.python.org/downloads/) 3.9 or newer (3.11+ recommended).
2. Download this folder, then double-click **Start RAMS.command** on a Mac or **Start RAMS.bat** on Windows. On Linux run `python3 start.py`.

The first start takes a few minutes, because it installs what RAMS needs into a `.venv` folder here. After that it opens in seconds.
If a Mac refuses to open the file, right-click it and choose **Open**.

RAMS asks three short questions the first time and then makes your first plan. You can skip them.

Planning, tasks, routine and teams work without any API key. For chat, add a
[Gemini](https://aistudio.google.com/apikey) or [NVIDIA](https://build.nvidia.com) key under **Settings**.
Hackathon and internship search needs no key.

To look around with sample data first, without touching your own:

```bash
python3 tests/demo_data.py demo.db
DATABASE_PATH=demo.db python3 -m streamlit run app.py
```

## What it does

| Page | Use it to |
|---|---|
| **Today** | See the one thing to do now, today's schedule and what is due |
| **Chat** | Add tasks, plan and ask questions in your own words, typed or spoken. RAMS can read its answers aloud |
| **Tasks** | Add work with a deadline and a rough number of hours |
| **Week plan** | Say when and how long you like to study (late nights and days off too), get sessions fitted around classes, replan after missing some, export to a calendar |
| **Routine** | Enter classes, sleep, gym and appointments |
| **Import** | Read a timetable photo, syllabus PDF or calendar file into your routine and tasks |
| **Opportunities** | Find hackathons and internships that are still open, see how well they match, check "Do I have time?" and track applications |
| **Drafts** | Application notes, follow-ups and emails written from your profile. You check, edit and send them |
| **Team** | Share out work, spot overload, find meeting times. On the website, teammates join with their own accounts |
| **About me** | See and correct everything RAMS knows about you |
| **Settings** | Choose the AI, connect Google Calendar and choose which events count, put your plan into it, get reminders on your phone, export or erase your data, see what RAMS did |

## What to trust

- Ordinary code makes the schedules, eligibility checks and scores. The AI only chooses which of them to run and explains the result.
- Chat cannot delete anything or add a batch of tasks by itself. It asks, and you click **Confirm**.
- A new plan is a proposal until you accept it.
- When you chat, your message goes to the AI provider you chose. Unless you turn it off in Settings, your
  tasks, schedule and profile go with it. API keys stay in `.env` (encrypted in your private storage on the website) and are never saved in the database.
- RAMS never sends email. It points out claims in a draft that it can't find in your profile, but it can miss some, so read every draft.
  Writing one sends your profile, the listing and your request to the AI provider you chose.
- Hackathon and internship details come from the public listings of Unstop and Devpost. Check them on the official page before you rely on them.
- RAMS warns when an internship's text asks for a fee, but it cannot tell whether a company is genuine. Look it up before you share documents or money.
- Google Calendar is read through its private iCal link, every 15 minutes while RAMS runs. RAMS cannot change your calendar. The link works
  like a password, so it is kept with your API keys and never saved in the database or an export.
- Pictures, PDFs and text you import are read by Google Gemini, or by NVIDIA for text if you have no Gemini key. Calendar files are
  read on your computer. Nothing is saved until you approve it.
- Phone reminders go through [ntfy](https://ntfy.sh), a free service, up to three days ahead, so they arrive while RAMS is closed. Anyone who knows your channel's
  name could read them, so RAMS makes it long and random, and you can leave task names out. Reminders on the computer itself need RAMS to be running.
- Putting your plan into Google Calendar is separate and optional. RAMS may only touch the calendar it makes for that. It needs a [one-time setup](docs/GOOGLE_CALENDAR.md).
- What you say is turned into text by Google Gemini. RAMS does not keep the recording.
- In a shared team, teammates see your name, role, skills, team tasks and the hours you are free. They don't see why you are busy.

## Develop

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
python3 -m pytest
python3 -m streamlit run app.py
```

Tests run offline against temporary databases. `RAMS_LIVE_TESTS=1` also tries memory extraction against Gemini.
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains how the code fits together, and [docs/MVP.md](docs/MVP.md)
the scope and decisions.
