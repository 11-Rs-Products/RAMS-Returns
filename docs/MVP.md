# RAMS MVP plan

**Promise:** the planner that knows whether you actually have time for that hackathon.

## The one workflow that must work
1. A student adds tasks, classes and commitments, and gets a usable weekly plan.
2. RAMS finds a hackathon and checks eligibility.
3. RAMS simulates the workload: does it fit, and which existing tasks would slip?
4. The student approves. RAMS adds the hackathon's tasks.
5. The week is replanned, and replanned again when sessions are missed.
6. Teammates see shared free time, task owners and overload.

## In scope
| Area | MVP behaviour |
|---|---|
| Planner | This week or next week; never in the past; short, split and overdue tasks handled |
| Replanning | Missed sessions detected, remaining work redistributed, student approves the new plan |
| Today | One recommended thing to do now, with the reason |
| Opportunities | Unstop and Devpost discovery, eligibility, ranking, capacity check, pipeline stages |
| Teams | Members, weekly availability, shared windows, task owners, dependencies, overload |
| Trust | Confirm button for destructive or bulk actions, action log, no false success messages |
| Calendar | `.ics` export, and reading Google, Apple or Outlook calendars through a private link (optional). The student chooses which events to plan around, study during or ignore |
| Your data | Edit everything RAMS knows, export it all, erase it all |

## Out of scope for now
Voice, automatic email or WhatsApp sending, writing to an online calendar, linked team accounts and scholarships.

## Decisions (change these if you disagree)
- **Platform:** Streamlit with SQLite, on one student's computer or as a website for many. Usable on a phone.
- **Teams:** one student enters teammates' availability. Linking teammates' own accounts comes later.
- **Study hours:** 07:00 to 23:00 and at most 8 hours a day until the student says otherwise. The first-time setup suggests 09:00 to 22:00 and 4 hours. Hours past midnight belong to the evening before.
- **Scheduling objective:** leave the least priority-weighted work undone; on a tie, earliest deadline first.
- **Time zone:** `RAMS_TIMEZONE`, otherwise the computer's own time zone.
- **Hackathon effort:** 20 hours unless the student changes it, always labelled an assumption.
- **Internships:** 3 hours to apply, done within a week. Weekly hours come from the listing, or 40 (full time) and 20 (part time) as a labelled assumption.
- **Name:** "RAMS" is not expanded in the product.

## Done when
- A new student gets a weekly plan within 3 minutes of opening the app.
- No plan contains an overlap, a session in the past, or work after its deadline (unless already overdue).
- Every task is either fully scheduled or listed as not fitting.
- Nothing is deleted from chat without a click on Confirm.
- The full test suite passes offline: `python3 -m pytest`.
- 5 to 10 students use it for two weeks, and at least half replan in week two.

## After the MVP
Done: timetable and syllabus import, reminders, learned time estimates, internships, application and email drafts, calendar reading.

RAMS runs on a student's own computer or as a [website](WEBSITE.md) with sign-in. Before a public launch the website needs hosting, a privacy policy and a trial with real students.

Next: voice. Writing study sessions into Google Calendar needs a Google sign-in key. Scholarships need a source: Unstop lists almost none.
