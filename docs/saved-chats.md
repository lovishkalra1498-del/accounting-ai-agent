# Saved chats

Signed-in users find their chats with Mira again after a refresh, a
restart or on another device. Demo visitors are never saved.

## Set it up

1. In the Neon console, open the project, press **Connect** and copy the
   connection string, with the password showing.
2. In Streamlit, open the app's **Settings**, then **Secrets**, and add:

   ```toml
   [database]
   url = "paste the connection string here"
   ```

   Keep everything that is already there. On another host, set
   `DATABASE_URL` in its environment settings instead.
3. Save, then reboot the app.
4. Sign in and send Mira a message. Refresh the page and press **Ask
   Mira**: the message should still be there.

Mira creates its own tables. The connection string is a password: never
put it in this repository, a chat, an email or a screenshot.

If chats are not being saved, the bottom of the left menu says why.

## What is saved, and where

| Saved in Neon | Not saved |
| --- | --- |
| Name, email and sign-in ID | Attached files |
| Text of typed and recorded messages, and Mira's replies | Live calls with Mira |
| Number of questions per day | Anything from demo visitors |

- Every read, change and delete names the signed-in user, so one user
  cannot open another user's chat.
- Anyone who can open the Neon project can read the chats.
- A chat stays until the user deletes it. Neon may keep deleted data in
  its restore history for a while, depending on the plan.

## Tests

The tests need an empty Postgres that may be wiped, never the live one:

```
MIRA_TEST_DATABASE_URL=postgresql://postgres@localhost/mira_test \
    python -m pytest tests/test_chat_history.py tests/test_chat_history_app.py
```
