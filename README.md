# SSRS Analytics Team

[![tests](https://github.com/MahdiAlyKhalil/ssrs-agents/actions/workflows/tests.yml/badge.svg)](https://github.com/MahdiAlyKhalil/ssrs-agents/actions/workflows/tests.yml)

**A self-hosted team of AI agents that builds, fixes, tests and publishes SQL Server Reporting Services reports, with a human approving every change that reaches production.**

You talk to one manager agent in plain English ("we need a stock ageing report by brand for every company"). It plans the work, hands it to specialist agents, and comes back with a test link. It also asks for your sign-off before anything goes live.

It runs entirely on a Claude subscription through the headless Claude Code CLI (`claude -p`), with no API billing. Everything sits on one Windows server: FastAPI, HTMX and SQLite, no build step and no external services.

![The team office on the dashboard: each desk shows what that agent is doing](docs/screenshot-office.png)

| Chat with the manager agent | Approvals inbox |
|---|---|
| ![Chat with Marcus, the manager agent](docs/screenshot-chat.png) | ![Approvals inbox](docs/screenshot-approvals.png) |

**[Open a sample report](https://mahdialykhalil.github.io/ssrs-agents/sample-report.html)**: an interactive HTML report made by the platform's page builder, with invented data. Try the filters, the measure switch, dark mode, or click a row.

[![Sample HTML report: sales year against year by category](docs/screenshot-report.png)](https://mahdialykhalil.github.io/ssrs-agents/sample-report.html)

<sub>Screenshots from a demo instance with fictional data (`settings.example.json`).</sub>

## How it works

```mermaid
flowchart LR
    H["Human (browser)"] -->|chat| UI["FastAPI + HTMX app"]
    UI --> O["Orchestrator"]
    O -->|"claude -p, one run per task"| A["Agents: Marcus, Skye, Quinn, Dana, Tess, Nora"]
    A -->|MCP tools| T["mcp_tools.py"]
    A -.->|"PreToolUse hook"| G["guard.py: writes only to the workspace"]
    T --> SQL[("SQL Server, SELECT-only gateway")]
    T --> IDX[("RDL share + FTS5 index")]
    T --> RS["SSRS test folder: publish, smoke render, preview"]
    A -->|"request go-live / promotion"| AP["Approvals inbox"]
    H -->|approve| AP
    AP --> P["publish.py state machine"]
    P -->|"backup, then move or replace"| LIVE["Live report"]
```

Agents never touch production directly: they work in a workspace and on test copies, and only a human approval lets `publish.py` change a live report.

---

## The team

| Agent | Role | What it can touch |
|---|---|---|
| 🧭 **Marcus**, Team Manager | Talks to the human, plans, delegates, raises approvals, publishes test copies | No file tools at all; works only through the team |
| 🔎 **Skye**, Report Scout | Finds existing reports, datasets and tables across ~40,000 RDL files | Read-only |
| 🛢️ **Quinn**, SQL Developer | Writes and tunes T-SQL for report datasets | Read-only SQL; writes drafts in the workspace |
| 🎨 **Dana**, Report Designer | Builds and edits RDL layouts to a house design standard, and checks rendered previews | Workspace only |
| 🧪 **Tess**, QA Tester | Reviews SQL and RDL, verifies numbers against real data, gives PASS/FAIL | Read-only |
| 📈 **Nora**, Data Analyst | Answers business questions with real data and report-usage statistics | Read-only SQL |

Admins can add more agents from the UI.

## What makes it safe to point at production

- **Copy first, always.** An existing report is never edited in place. The platform makes a working copy in `Reports_AI_Backup/Working` on the share (the only share folder agents may write), and only a human-approved go-live replaces the original. The original is backed up first, and the go-live is refused before anything changes if the original has changed since the copy was made.
- **A test link for everything.** New reports and fixes alike are published to `/AI_Test` on the report server they belong to; the platform picks the server from the live report or the final folder.
- **One approval, server and share.** Going live with a fix keeps the previous live version (server definition and share file) in `Reports_AI_Backup/Replaced`, replaces the live report (subscriptions kept) and puts the working copy over the share file. A new report moves to its final folder; its source is kept in `Reports_AI_Backup/New` and added to its project folder on the share (never overwriting).
- **Hard guards, not prompts.**
  - A PreToolUse hook (`app/guard.py`) blocks any file write outside the workspace.
  - Each agent gets an explicit tool list: no shell, no web.
  - SQL goes through a SELECT-only gateway: READ UNCOMMITTED, lock and query timeouts, a row cap, always rolled back, and every query audited.
- **Publishing is a state machine.** Agents can only request publishing; `app/publish.py` enforces the rules:
  - test folder (`/AI_Test`) only, never overwriting;
  - a validated RDL;
  - report numbers that are never reused;
  - go-live only through a human `report_live` approval, which moves the report or backs up and replaces the live one.
- **Two report types.** *Classic SSRS* is the default. *HTML Report* is optional: the same report plus an interactive page (filters, headline, key figures, charts, table) hosted on the report server beside it and reading live data with each reader's own permissions. Agents never write HTML: they fill in a small settings file (`library/HTML_REPORTS.md`) for one fixed, dependency-free page engine, and the platform opens every test page in a headless browser to catch script errors, wrong totals and cut-off texts. The report server must accept HTML files; the platform deletes the test copy and says so if it doesn't.
- **Automatic smoke render.** Every test publish is actually rendered on the report server with realistic parameter sets. The human only gets the link if every run passes. This catches runtime-only errors that static checks can't, such as `decimal(38,20)` sums overflowing .NET decimal.
- **No secrets in code.**
  - The SQL password is DPAPI-encrypted for one Windows account.
  - Report-server calls use that account's NTLM identity.
  - Site details live in a git-ignored `settings.json`.

## Features

- **Chat UI (HTMX).** The manager speaks plain business English; delegation and plumbing are hidden from the human. Auto-delegation depth is capped and pauses with a ▶ Continue button.
- **Private conversations:** everyone has their own chats with the manager, each with its own agent memory, so requests never mix.
  - New chat, search, rename, share with the team (read-only for others), and delete with undo: a deleted chat is erased after `CHAT_TRASH_DAYS`.
  - Admins can open any chat, and the page says so. The other agents' logs and the SQL audit log are admin-only.
  - Test links, finished tasks and approval results go back to the chat that asked. Approvals and publications stay visible to the team and show who asked.
  - Different chats run in parallel (up to `MAX_PARALLEL` agent runs in total).
- **See the team at work:** a panel beside the chat shows what the manager is doing and which teammates are on your request. Approval requests and test links appear as cards with their current status.
  - The manager is drawn and animated, and reacts to what is happening. It is inline SVG and CSS: no GPU and no tokens, and movement can be turned off.
- **Screenshots in chat:** attach up to 4 images per message with the 📎 button, Ctrl+V or drag-and-drop. Show the team a wrong total, a layout you want or an error dialog.
  - The agent opens them with its Read tool, so this stays on the subscription.
  - The manager has no file tools; for a message with screenshots it gets Read for that run only, and `guard.py` confines it to the uploads folder.
  - Images are checked by their content (PNG, JPG, GIF and WebP only; never SVG), kept in git-ignored `data/uploads` and deleted after `UPLOAD_DAYS`.
- **Excel in chat:** attach the exported report (.xlsx) with the right figures typed beside the wrong ones.
  - `app/excel.py` (standard library only) turns it into a summary of a few hundred words: filters used, columns somebody added or coloured, which rows differ and what those rows have in common. The file itself never goes to the model; agents look up single rows with the `excel_rows` tool.
  - The manager says what it understood and has the human confirm which figure is right before the team starts; those rows become the test for the fix.
  - No file? **Fix a report** in a new chat opens a short form: report, filters, one example, what it shows and what it should show.
- **Approvals inbox** with the validator result and a full diff against the original.
- **Report index:** an SQLite FTS5 index of every RDL on the share (names, parameters, tables, fields, SQL, duplicate detection), refreshed incrementally every night.
- **Usage analytics:** SSRS execution logs (kept for 60 days on the server) are aggregated locally, so history builds up. It shows unused, slow and failing reports and links deployed reports back to share files.
- **RDL tooling for agents (MCP):**
  - outline, dataset and find views of large RDL files, with a guard that blocks token-expensive whole-file reads;
  - a static validator that checks references, parameters, schema mixing and page overflow;
  - templates and snippets.
- **Rendered previews:** `preview_report` renders any page of a test copy to PNG, so the designer can actually look at the layout.
- **House design standard** (`library/STYLE.md`): A4 landscape, typography, a colour system, a column-width rule, number formats and a checklist.
- **Numbering and naming rules:** folder-range numbering that is never reused, and title checks.
- **Execution-first decisions:** a minimal request comes back as a tested draft with few questions.
  - The team investigates first: similar reports, data and earlier decisions.
  - Low- and medium-risk gaps are decided and recorded as assumptions (`app/decisions.py`).
  - The human is asked only about blocking or high-risk gaps. The platform turns a non-blocking question that has a recommendation into an assumption, and caps open questions at 3.
  - Work continues while a question is open.
  - Every delivery, and every go-live approval, lists the unconfirmed assumptions and open questions. Answers are recorded only after the human actually replies, and their own words are kept.
  - An unconfirmed assumption can never become team knowledge; a human can confirm it as a scoped decision or as a standing rule.
- **Autonomy setting, per user** (on the manager's chat page and My account). It applies to work started by that user's messages:
  - **Consultative:** asks before making significant decisions. Medium-risk choices go to the human, with a recommendation, and work continues on that recommendation.
  - **Balanced:** resolves routine decisions independently. Medium-risk choices are decided only when a precedent settles them (an existing report, a lesson or an earlier decision); otherwise the team asks.
  - **Autonomous:** delivers a tested draft with minimal interruptions.
  - In every mode, low-risk gaps are decided by the team, high-risk ones are always asked, and the publishing approvals are unchanged.
- **Team wiki (knowledge):** the team's knowledge is organised as wiki pages and sections, stored in the database (site-specific, never in the repo).
  - Agents receive a short index plus pointers to the sections related to their task, and read sections on demand (`read_wiki`, `search_knowledge`), so prompts stay the same size as knowledge grows. Agents without tools receive the relevant sections inline.
  - Only a few **core** rules and **report notes** (given when a task mentions that report) are always injected.
  - The manager proposes lessons aimed at a page and section (`add`, `replace` whole lines, or `new_section`). A human approves each one on the Knowledge page with a before/after preview, and it is merged into the section.
  - Every change is kept in history. Undo steps back one change at a time (an undone merge returns the lesson to the queue), and deleted sections can be restored.
  - Read counts flag sections nobody uses, and oversized pages are flagged; the weekly retro receives the whole wiki and proposes tidy-ups and instruction changes.
- **Scorecard:** tokens, time, ratings and approvals per week and per agent.

## How a new report flows

```
Human ──► Marcus ──► Skye (similar reports, final folder)
                 ──► Quinn (dataset SQL, tested on 2 companies)
                 ──► Dana  (RDL from the template, house style)
                 ──► Tess  (review + real-data checks: PASS/FAIL)
                 ──► publish to the TEST folder ──► automatic smoke render ──► test link to the human
Human: "looks good" ──► report_live approval ──► moved to its final folder with a reserved number
```

## Setup

Requirements: Windows, Python 3.11+, the Claude Code CLI signed in to a Claude subscription, SQL Server, and SSRS (native mode).

```powershell
pip install -r requirements.txt
copy settings.example.json settings.json   # then edit: servers, share path, companies, terms
.\run.ps1                                  # http://127.0.0.1:8700
```

1. On the first visit from the server itself, `/setup` creates the admin account.
2. Store the read-only SQL login password (it is DPAPI-encrypted under `data/`).
3. Optional: `.\autostart.ps1 -Install` starts the platform in the background 30 seconds after this Windows account signs in (`-Remove` undoes it). The log is `data/server.log`. Signing out stops it; disconnecting a remote desktop session does not.

### Site settings

`settings.json` holds everything specific to one environment:
- the SQL servers;
- the report servers and their test folders;
- the report share;
- the company codes;
- `terms`, which fill `{@KEY}` tokens in agent instructions, tool descriptions and the `library/`.

The rendered library (tokens filled in) is written to `data/library` on every start. The committed `settings.example.json` describes a fictional demo site.

### Configuration knobs (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `MAX_PARALLEL` | 3 | concurrent agent runs |
| `MAX_DEPTH` | 7 | auto manager↔agent hops per message |
| `RUN_TIMEOUT` | 900 | seconds per agent run |
| `CONDENSE_AT` | 60000 | chat tokens before a handover summary |
| `KNOWLEDGE_CHARS` | 9000 | cap on the core rules and report notes injected per agent (the wiki itself is read on demand) |
| `BIG_RDL` | 40000 | RDL bytes above which whole-file reads are blocked |
| `RETRO_DAYS` | 7 | weekly retro (0 = off) |
| `AUTONOMY` | autonomous | default autonomy mode for users who haven't chosen one (consultative / balanced / autonomous) |
| `UPLOAD_DAYS` / `UPLOAD_MAX_MB` | 30 / 5 | how long chat attachments are kept (0 = forever) / size limit per image |
| `UPLOAD_XLSX_MB` | 10 | size limit per Excel file |
| `CHAT_TRASH_DAYS` | 30 | days until a deleted chat is erased for good |
| `HOST` / `PORT` | 127.0.0.1 / 8700 | bind address |

## Code map

| Path | What it does |
|---|---|
| `app/main.py` | FastAPI routes and pages |
| `app/orchestrator.py` | Delegation, approvals and publish routing between agents |
| `app/runner.py` | Runs `claude -p` per agent with its tools, MCP config and hooks |
| `app/mcp_tools.py` | Stdio MCP server: report, RDL, SQL, preview and Excel row tools |
| `app/guard.py` | PreToolUse hook: write allowlist, big-RDL read guard, screenshot-only reads for the manager |
| `app/chats.py` | Conversations: who may see and write what, sharing, delete and erase, migration of the old shared chat |
| `app/uploads.py` | Chat attachments: type check, storage, cleanup |
| `app/excel.py` | Reads an attached .xlsx: short summary and row lookup |
| `app/reports.py` | Copy-first working copies and promotion |
| `app/publish.py`, `app/ssrs.py` | Report-server publishing, smoke renders and previews (SOAP and URL access) |
| `app/rdl.py`, `app/rdlparts.py` | RDL validator and targeted RDL readers |
| `app/sqldata.py` | Read-only SQL gateway |
| `app/index.py`, `app/usage.py` | Report index and usage analytics |
| `app/knowledge.py` | Lesson proposals and approvals, core rules, report notes, and the knowledge block given to each agent |
| `app/wiki.py` | Team wiki: pages, sections, search, pointers, merge of approved lessons, history, undo and restore |
| `app/decisions.py` | Assumptions, questions for the human, and recorded human decisions |
| `app/numbering.py` | Report numbering and naming rules |
| `app/seed.py` | Default agents and their instructions |
| `app/site.py` | Site settings and `{@KEY}` tokens |
| `library/` | Design standard, recipes, report template, SQL snippets |
| `app/htmlreport.py`, `app/report_page/`, `app/pagecheck.py` | HTML reports: settings check and page builder, the page engine, the headless-browser check |
| `tests/` | pytest suite for the safety-critical rules (guard, SQL filter, validator, numbering, publishing, decision-making); SQL Server, SSRS and the network are mocked |

## Roles

viewer (read) < member (own chats, working copies) < approver (+ approve promotions and go-lives) < admin (+ agents, users, reindex, everyone's chats, agent and SQL logs)
