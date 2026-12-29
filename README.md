# agent-core

An always-on agent. You leave one process running. It waits, and when a job is due it wakes Gemini, does the work, prints the answer, and goes back to waiting. A message you type is the same kind of turn: one wake-up, then it stops.

The easiest way to use it is the chat site in `web/`. Start it once, then talk in one conversation. Ask it to schedule something and it will. Every chat is saved in the sidebar.

Everyday turns use `gemini-3.5-flash`. Heavy work uses `gemini-3.1-pro-preview`. When either model's free-tier daily quota is finished, that call is retried on `gemini-3.5-flash-lite`. The names are in `.env` as `LLM_MODEL_FAST`, `LLM_MODEL_HEAVY`, and `LLM_MODEL_BACKUP`.

## How a turn works

1. `run_turn` in `agent/turn/run.py` opens or continues a session.
2. The system text comes from `prompts/assistant.md` and `prompts/instructions.md`. A Task uses `prompts/task.md`.
3. LangChain's `create_agent` calls Gemini. `ModelChoice` in `agent/llm/gemini.py` picks the light, heavy, or backup model.
4. If the model asks for a tool, `agent/tools/` runs it and the result goes back. That repeats until the model returns the structured reply, or it hits 30 rounds.
5. The structured reply is an `AgentReply` in `agent/turn/reply.py`: `answer`, `sources`, and `tools_used`. The chat prints `answer`. The answer is saved in `run/agent.db`. The turn ends.

A turn does not stay in memory between jobs. Each scheduled job is a new session, so the prompt has to say the whole task. Anything worth keeping goes in a file under `work/`.

## Where to change things

| You want to… | Open this |
|---|---|
| Change how a conversation runs | `agent/turn/run.py` |
| Change the structured reply fields | `agent/turn/reply.py` |
| Add or edit a file or shell tool | `agent/tools/files.py` |
| Add or edit a web tool | `agent/tools/web.py` |
| Add or edit a timer tool | `agent/tools/timers.py` |
| Change which files or commands are allowed | `agent/tools/rules.py` |
| Change Gemini models, retries, or quota fallback | `agent/llm/gemini.py` and `.env` |
| Change the assistant's instructions | `prompts/assistant.md`, `prompts/instructions.md` |
| Add a skill | `prompts/skills/<name>/SKILL.md` |
| Change timers | `agent/schedule/jobs.py` |
| Change Telegram | `agent/channels/telegram.py` |
| Change saved chats, sessions, or the database | `agent/db/store.py` |
| Change the chat page | `web/site.py`, `web/templates/`, `web/static/` |
| Change the chat API | `web/api.py`, `web/runtime.py` |
| Change CLI flags | `agent/__main__.py` |

## Tools

| Tool | What it does |
|---|---|
| Read, Write, Edit | Files under `work/`. The code in `agent/` is not writable from a turn. |
| Bash | A shell command, started in `work/`. `git reset`, `git rebase`, and `git commit --amend` are blocked. `git push` is refused because this chat cannot ask you first. |
| Grep | Search inside files for a text pattern. |
| Glob | List file names that match a pattern, such as `*.md`. |
| duckduckgo_search, duckduckgo_fetch | Search the web with DuckDuckGo, or read one URL. |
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
    __main__.py     CLI: one message, timers, watch, Telegram
    turn/           one conversation: open it, run tools, save the reply
    tools/          files.py, web.py, timers.py, rules.py
    llm/            Gemini client, and which model a call uses
    prompts/        load assistant.md, instructions, skills, task.md
    schedule/       save a job and run it when it is due
    channels/       Telegram in, replies out
    db/             SQLite: sessions, chats, timers, inbox
    config/         folders, .env, blocked commands
    utils/          colored logs
  prompts/
    assistant.md    system text for a normal turn
    instructions.md extra rules added to every turn
    task.md         brief for the heavy model
    skills/         one folder per skill
  web/              chat site: one conversation, saved history
    app.py          wires the page and the API together
    site.py         the HTML page and static files
    api.py          JSON routes the browser calls
    runtime.py      chat turns, saved chats, watcher, Telegram
    templates/      the page
    static/         style and browser script
  work/             created on the first turn; the model reads and writes here
  run/agent.db      created on the first turn; sessions and timers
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
python -m agent --watch
```

Set jobs from another window. Each answer is printed in the watcher window.

## Telegram

Leave this process open. A message to the bot is inserted into `events`. The turn's reply is inserted into `outbox`, and the same process sends it back to Telegram.

```powershell
python -m agent --telegram
```

`TELEGRAM_BOT_TOKEN` is the bot token from BotFather. Leave `TELEGRAM_CHAT_ID` empty and message the bot once: that chat is saved and later chats are ignored.

## Ask it something now

With no message after the command, the terminal stays in a chat. Each reply can be followed by another question in the same conversation. Type `exit` or `quit`, or press Ctrl+C, to leave.

```powershell
python -m agent
```

This runs one turn and exits:

```powershell
python -m agent "your message"
```

The same thing through uv:

```powershell
uv run python -m agent
uv run python -m agent "your message"
uv run python -m web
```

`python agent/__main__.py` still works if you prefer that path.

## Schedule a job

A job is a prompt saved in `run/agent.db`. It runs when `--watch` is open and the time has come.

Run once, in 20 minutes. With no `--model`, the job uses `gemini-3.5-flash`.

```powershell
python -m agent --in 20 "check whether the file is there"
python -m agent --model gemini-3.1-pro-preview --in 20 "check whether the file is there"
```

Run once at a local time (`YYYY-MM-DD HH:MM`):

```powershell
python -m agent --at "2026-12-12 18:00" "remind me to send the note"
python -m agent --model gemini-3.1-pro-preview --at "2026-12-12 18:00" "remind me to send the note"
```

Repeat on a cron schedule, in your local time. The five fields are minute, hour, day of month, month, and day of week. `0 8 * * *` is every day at 08:00. `0 9 * * 1` is every Monday at 09:00.

```powershell
python -m agent --cron "0 8 * * *" "morning summary"
python -m agent --model gemini-3.1-pro-preview --cron "0 8 * * *" "morning summary"
```

See what is waiting, or stop one by the number from the list:

```powershell
python -m agent --list
python -m agent --cancel 1
```

If the watcher is not open, due jobs sit in the database. This runs whatever is already due, then exits:

```powershell
python -m agent --run-due
```

During a turn the model can schedule work too, with `set_followup` and `create_schedule`. Those jobs also fire only while `--watch` is running. `--model` is `gemini-3.5-flash` when you leave it out, and `gemini-3.1-pro-preview` when the job needs the heavy model.
