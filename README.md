# Drewfx Copy Trading

Private Telegram onboarding for [DrewFXHub](https://t.me/DrewFXHub). This bot explains how to join the channel and opens a draft to [@drewFxx](https://t.me/drewFxx). It does not place trades, handle funds or promise returns.

## Run one background worker

1. Register a separate bot with [BotFather](https://t.me/BotFather). New [bot usernames](https://core.telegram.org/bots/features#creating-a-new-bot) must end in bot. Try `@Drewfxcopytraing_bot` if available. The repo name stays `Drewfxcopytraing`. The token determines the actual username. The worker registers commands at startup. Manage the display name, bio and description in BotFather. For one-time removal of the old default profile, CLEAR_PROFILE_COMMIT must equal the target Render commit SHA. Leave it unset or disabled otherwise.
2. Upload five JPG or PNG files [to images/](https://github.com/drewproject64-tech/Drewfxcopytraing/upload/main/images). See [photo instructions](images/README.md). Redeploy after changing images.
3. Use a new Python background worker connected to this repository's main branch. For Render use one instance, Python 3.12, build command `pip install -r requirements.txt` and start command `python bot.py`. No public port or webhook is needed. Keep Drew Academy and its token separate.
4. Save the three values below as private environment variables on the worker. Never commit tokens or database credentials. Deploy the worker, then open the bot in a private chat and send /admin from the administrator's Telegram account.

| Variable | Value |
| --- | --- |
| BOT_TOKEN | New bot token from BotFather |
| ADMIN_ID | Positive numeric Telegram user ID for the owner. If the same person runs Drew Academy, use that account's ADMIN_ID. This setting controls access independently of the contact link. |
| DATABASE_URL | PostgreSQL connection string, e.g. Neon with TLS enabled. Use a database where the worker can create its own tables. |

A dedicated database is recommended. The app creates drewcopy_users and drewcopy_jobs and doesn't read or modify Academy records. Missing settings stop startup. If you need the numeric ID, /id returns only the sender's ID on a running bot. Keep any existing Academy service running separately.

## User flow

- /start generates a fresh addition question with three distinct choices. Wrong answers leave the question open. Older questions and repeated taps cannot advance another step.
- A correct answer sends the introduction, the five-photo album if available, then the invitation with **Join Channel**. Telegram's [album API](https://core.telegram.org/bots/api#sendmediagroup) has no keyboard parameter, so the button sits directly below the photos in a separate message. Missing or rejected albums fall back to a text invitation.
- Five seconds after sending the invitation, the bot adds a Yes/No question. The introduction, album and Join Channel button stay visible while the user decides. Opening the channel alone never starts deletion. **No** sends only the channel link and repeats the question after five seconds. **Yes** accepts the answer without checking channel membership.
- **Message @drewFxx** opens a [draft](https://core.telegram.org/api/links#public-username-links) saying “Hello, I want to start my $5,000 signals trading journey.” The user reviews it and presses Send. The text is also shown for manual copying.
- After a correct answer, No, Yes or a restart, the bot waits until Telegram accepts the next message before starting a ten-second countdown for the replaced messages. On Yes, the last two messages stay without a timer, even on a later restart. The answered question retains a channel link and the final message opens the admin chat. Scheduled jobs survive restarts. Telegram limits and downtime can delay or prevent deletion. /start resets the flow at any time.

## Private dashboard

The configured numeric ID can use /admin or /start in private to show a persistent keyboard. Other users cannot retrieve the reports, including through copied button data.

| Button | Command | Result |
| --- | --- | --- |
| Users & Stats | /stats | Current user count, starts, new today (UTC), active during the last 24 hours, verification passes, wrong attempts, repeat requests and self-reported joins |
| View Users | /users | Eight users per page, most recent first, with Telegram ID, name, handle, language, first and last activity, step and counters |
| Preview Flow | /preview | Try the complete flow as admin, excluded from reports |

Reports refresh on request. Starts and wrong answers count attempts. Verified users, repeat-link requesters and self-reported joins count distinct saved users. The percentage divides users who ever answered Yes by total saved users. Link clicks, actual memberships, sent DMs and trading results are not measured.

The database keeps basic Telegram profile fields, interaction times, counters, current verification state and message IDs. No chat text, phone numbers or trading credentials are collected. /privacy explains this. /forget removes the sender's record, cancels pending tasks and attempts to delete tracked messages. Previously completed pairs from earlier sessions may remain in Telegram. Totals reflect retained records.

## Testing

Run `python -m unittest -v` after installing requirements. The two standalone tests run without credentials. Set TEST_DATABASE_URL to a separate disposable PostgreSQL database whose name ends with _test to also run the Telegram simulations, including the timed cleanup test. Integration tests truncate the two bot tables in that test database. Never point them at a live database. No Telegram token is used in tests.
