# Putting the plan into Google Calendar

RAMS can keep your accepted plan in a Google calendar called **RAMS study plan**. Google only allows that for registered apps, so RAMS
needs a *Google client*: an ID and a secret that say "this is RAMS". It is free and is created once.

- **On your own computer:** follow the steps below, then paste both values under **Settings → Calendar**.
- **As a website:** whoever runs it does this once for everyone. See the last section.

RAMS asks for one permission, `calendar.app.created`. It covers only calendars RAMS made itself, so RAMS cannot see or change your others.

## Create the client for your own computer

1. Open [Google Cloud](https://console.cloud.google.com/) and create a project. Any name will do.
2. Search for **Google Calendar API** and press **Enable**.
3. Open **Google Auth platform** (also called **OAuth consent screen**). Enter an app name and your email address, and choose **External**.
4. Under **Audience**, add your own Google address as a **test user**.
5. Under **Clients**, create a client of type **Desktop app**.
6. Copy the **client ID** and **client secret** into RAMS, under **Settings → Calendar → Set up the Google client**.
7. Press **Connect Google Calendar**. Google warns that it has not checked the app. It is your own client, so continue, and leave the calendar box ticked.

While the app's status is **Testing**, Google ends the permission after 7 days, and RAMS then asks you to connect again. Publishing the app under
**Audience** avoids that.

## What to expect

- The calendar follows your accepted plan within a minute, while RAMS is running. Proposals you have not accepted stay out.
- Changes go one way. A session you move or delete in Google comes back; change it in RAMS instead.
- Sessions that have begun or passed are left as they are. Events you add to that calendar yourself are not touched.
- **Disconnect** gives the permission back to Google. The calendar stays until you delete it there.
- The permission is kept with your AI keys, never in the database or an export.

## For the website

The sign-in client from [WEBSITE.md](WEBSITE.md) does this too:

1. Enable the **Google Calendar API** in the same project.
2. Under **Data Access**, add the scope `https://www.googleapis.com/auth/calendar.app.created`.
3. Add a second redirect address to the client: your `RAMS_URL` followed by one slash, such as `https://rams.example.com/`
4. Set `GOOGLE_CALENDAR` to `on`.

Google may want to verify the app before people outside your list of test users can connect. Sign-in works without it, so leave this off until then.
