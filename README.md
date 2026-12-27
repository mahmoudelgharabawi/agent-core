# agent-core

An always-on agent. You leave one process running. It waits, and when a job is due it wakes Gemini, does the work, prints the answer, and goes back to waiting. A message you type is the same kind of turn: one wake-up, then it stops.

The easiest way to use it is the chat site in `web/`. Start it once, then talk in one conversation. Ask it to schedule something and it will. Every chat is saved in the sidebar.

Everyday turns use `gemini-3.5-flash`. Heavy work uses `gemini-3.1-pro-preview`. When either model's free-tier daily quota is finished, that call is retried on `gemini-3.5-flash-lite`. The names are in `.env` as `LLM_MODEL_FAST`, `LLM_MODEL_HEAVY`, and `LLM_MODEL_BACKUP`.

## How it works

`--watch` is the process that stays open. About once a second it looks in `run/agent.db` for a timer whose time has come.

A due job starts a turn:

1. The instructions in `prompts/instructions.md` are added to the system prompt. `prompts/task.md` is used only when the Task tool hands work to the heavy model.
2. `create_agent` runs the turn. Its middleware, `ModelChoice`, picks the model before each Gemini call. A normal turn uses the light model. A Task uses the heavy model. If that model's free tier is finished, the middleware retries the call on the backup model.
3. If the model asks for a tool, the program runs it and sends the result back. That repeats until the model answers in text, or it hits 30 rounds.
4. The answer is printed. The conversation is stored in `run/agent.db`. The turn ends. `--watch` keeps waiting for the next job.

A turn does not stay in memory between jobs. Each job is a new session, so a scheduled prompt has to say the whole task. Anything worth keeping goes in a file under `work/`.

Tools the model can call:

| Tool | What it does |
|---|---|
| Read, Write, Edit | Files under `work/`. The code in `agent/` is not writable from a turn. |
| Bash | A shell command, started in `work/`. `git reset`, `git rebase`, and `git commit --amend` are blocked. `git push` is refused because this chat cannot ask you first. |
| Grep | Search inside files for a text pattern. |
| Glob | List file names that match a pattern, such as `*.md`. |
| WebSearch, WebFetch | Search the web, or read one URL. |
| Skill | Open a skill from `prompts/skills/` and follow its instructions. |
| Task | A separate turn on `gemini-3.1-pro-preview`. It does not see this chat, so the brief has to be complete. |
| set_followup | Run a prompt once, after a number of minutes or at a local time. |
| create_schedule | Run a prompt on a cron schedule, in local time. |
| list_timers, cancel_timer | Show waiting jobs, or stop one. |

On the screen, a green `INFO` line from `agent` such as `Glob *.md` means the model called that tool. The first word is the tool name. Warnings are yellow and errors are red. The model's answer is printed as plain text.

A repeating job stays pending and its next time is counted from now, so a long sleep fires once, not once for every missed time. A one-shot job is marked fired after it runs.

## Folders

```
agent-core/
  agent/
    config/          paths.py          where files live, and which shell commands are blocked
    turn/            loop.py           one conversation: open it, save it, print the answer
                     build.py          create_agent for that conversation
    middleware/      model.py          ModelChoice, passed to create_agent
    model/           gemini.py         the Gemini client LangChain calls
    tools/           normal.py         files, shell, skills, and Task
                     mcp.py            the web, and timers: set, list, and cancel jobs
                     access.py         which paths and shell commands are allowed
    db/              store.py          SQLite: sessions, transcripts, tasks, timers
    schedule/        jobs.py           save a job and run it when it is due
    channels/        telegram.py       Telegram in to events, replies out of outbox
    utils/           logger.py         colored logs for the agent and the scheduler
    __main__.py                        the command you run
  prompts/
    instructions.md                    text added to every turn
    task.md                            brief for the heavy model
  web/                                 ChatGPT-style site: one chat, saved history
    app.py                             routes
    runtime.py                         chat turns, saved chats, watcher, Telegram
    templates/                         the page
    static/                            style and browser script
  work/                                created on the first turn; the model reads and writes here
  run/agent.db                         created on the first turn; sessions and timers
```

## Setup

Put a Gemini API key in `.env`:

```
LLM_API_KEY=your-key
LLM_MODEL_FAST=gemini-3.5-flash
LLM_MODEL_HEAVY=gemini-3.1-pro-preview
LLM_MODEL_BACKUP=gemini-3.5-flash-lite
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

A key comes from https://aistudio.google.com/apikey.

From the project folder, with the virtual environment activated:

```powershell
python -m web
```

Then open http://127.0.0.1:5050. You get one chat, a sidebar of saved conversations, and a timer loop that stays on. Ask in plain language, including “remind me in 20 minutes” or “what is scheduled?”. Type `/` for commands: `/debug` shows the log box, `/telegram` starts the bot, `/skills` and `/add-skill` manage skills, and `/model` picks the model.

The same features are still available from the terminal. Leave this window open for the always-on agent:

```powershell
python agent/__main__.py --watch
```

Set jobs from another window. Each answer is printed in the watcher window.

## Telegram

Leave this process open. A message to the bot is inserted into `events`. The turn's reply is inserted into `outbox`, and the same process sends it back to Telegram.

```powershell
python agent/__main__.py --telegram
```

`TELEGRAM_BOT_TOKEN` is the bot token from BotFather. Leave `TELEGRAM_CHAT_ID` empty and message the bot once: that chat is saved and later chats are ignored.

## Ask it something now

This runs one turn and exits. It does not stay on.

```powershell
python agent/__main__.py "your message"
```

The same thing through uv:

```powershell
uv run python -m agent "your message"
uv run python -m web
```

With no message after the file, it waits and asks you to type one.

## Schedule a job

A job is a prompt saved in `run/agent.db`. It runs when `--watch` is open and the time has come.

Run once, in 20 minutes. With no `--model`, the job uses `gemini-3.5-flash`.

```powershell
python agent/__main__.py --in 20 "check whether the file is there"
python agent/__main__.py --model gemini-3.1-pro-preview --in 20 "check whether the file is there"
```

Run once at a local time (`YYYY-MM-DD HH:MM`):

```powershell
python agent/__main__.py --at "2026-12-12 18:00" "remind me to send the note"
python agent/__main__.py --model gemini-3.1-pro-preview --at "2026-12-12 18:00" "remind me to send the note"
```

Repeat on a cron schedule, in your local time. The five fields are minute, hour, day of month, month, and day of week. `0 8 * * *` is every day at 08:00. `0 9 * * 1` is every Monday at 09:00.

```powershell
python agent/__main__.py --cron "0 8 * * *" "morning summary"
python agent/__main__.py --model gemini-3.1-pro-preview --cron "0 8 * * *" "morning summary"
```

See what is waiting, or stop one by the number from the list:

```powershell
python agent/__main__.py --list
python agent/__main__.py --cancel 1
```

If the watcher is not open, due jobs sit in the database. This runs whatever is already due, then exits:

```powershell
python agent/__main__.py --run-due
```

During a turn the model can schedule work too, with `set_followup` and `create_schedule`. Those jobs also fire only while `--watch` is running. `--model` is `gemini-3.5-flash` when you leave it out, and `gemini-3.1-pro-preview` when the job needs the heavy model.
