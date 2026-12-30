# Running RAMS as a website

The same RAMS runs in two ways:

| | On a student's own computer | As a website |
|---|---|---|
| Start | Double-click `Start RAMS` | `website/start.py`, usually through Docker |
| Account | None | Sign in with Google |
| Data | One database in the project folder | A private folder for each student |
| AI keys and calendar links | `.env` | Encrypted in the student's folder |
| Reminders | On that computer, and on a phone | On a phone |
| Teams | One student's own view | Shared between accounts, with an invite code |

## What you need

- A server or hosting service that can run a Docker container, with **lasting storage** attached at `/data` and an `https://` address.
- A Google sign-in client (free).

## 1. Create the sign-in client

1. Open [Google Cloud](https://console.cloud.google.com/) and create a project.
2. Under **APIs & Services → OAuth consent screen**, enter the app's name and your contact address. Choose **External**. RAMS asks only for
   the basic profile (`openid email profile`).
3. Under **Credentials**, create an **OAuth client ID** of type **Web application**.
4. Add this redirect address, with your own domain: `https://rams.example.com/oauth2callback`
5. Keep the client ID and secret for the next step. While the consent screen is in "Testing", only the people you list there can sign in.

## 2. Set these on the server

| Name | Value |
|---|---|
| `RAMS_URL` | The address students open, such as `https://rams.example.com` |
| `RAMS_SECRET` | Random text of at least 32 characters. Starting without it prints a fresh one |
| `SIGN_IN_CLIENT_ID` | From Google |
| `SIGN_IN_CLIENT_SECRET` | From Google |
| `PORT` | Optional, 8501 by default |
| `BRAVE_SEARCH_API_KEY` | Optional backup for hackathon search |
| `GOOGLE_CALENDAR` | Optional. `on` lets students put their plan into Google Calendar. Needs the extra steps in [GOOGLE_CALENDAR.md](GOOGLE_CALENDAR.md) |
| `NTFY_SERVER` | Optional. Your own [ntfy](https://docs.ntfy.sh/install/) server for phone reminders. `https://ntfy.sh` by default |

Another OpenID Connect service works too: set `SIGN_IN_METADATA_URL`, and `RAMS_SIGN_IN_NAME` for the button.

Enter these in the hosting service's own settings page. **Never put them in the repository.** Keep a copy of `RAMS_SECRET` somewhere safe. If it
changes, everyone is signed out and has to enter their AI keys and calendar links again.

## 3. Build and run

```bash
docker build -f website/Dockerfile -t rams .
docker run -p 8501:8501 -v rams-data:/data --env-file website.env rams
```

Put it behind the hosting service's HTTPS address, and make sure that supports WebSockets. `/_stcore/health` answers `ok` when RAMS is up.

## How students are kept apart

- `rams/accounts.py` is the only place that decides whose data is open. If it can't tell, it raises `NotSignedIn`. There is no shared database to fall back to.
- The sign-in is checked on every database access, not once per page, so pop-ups and buttons are covered.
- A shared team is a file of its own under `teams/`. `rams/services/shared_teams.py` checks on every page that the student is still a member. Teammates see the hours
  someone is free, never what fills the others. Joining needs a random code that runs out after 7 days.
- Background work must name its student with `accounts.acting_as(...)`. A thread that forgets gets an error, not someone's data.
- The AI cannot see or set which database a tool uses.
- Calendar links may only lead to the public internet, never into the server's own network.
- `tests/test_accounts.py` and `tests/test_shared_teams.py` check each of these.

## Know before you open it to everyone

- **AI costs:** each student adds their own Gemini or NVIDIA key. The website never lends out its own.
- **Your responsibility:** whoever runs the server can open the students' databases. Only keys and calendar links are encrypted. You need a privacy policy, and
  you should back up `/data`.
- **Size:** this is made for one server. Run a single copy, because two copies would not share storage safely. It has not been tested with many students at once.
- **Limits:** there is no limit yet on how many people sign up or how much they store.
- **Phone reminders:** the public ntfy.sh limits how many messages one server may send in a day, and all your students count together. Run your own ntfy server before
  more than a few students use them.
- **Microphone:** browsers only allow it on `https://` addresses.
