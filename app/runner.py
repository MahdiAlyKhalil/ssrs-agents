"""Runs one agent turn by spawning the Claude Code CLI in headless mode.
Auth = your claude.ai subscription login. API-key env vars are stripped so API billing can never be used."""
import asyncio
import json
import os
import uuid
from collections import defaultdict

from . import chats, db, knowledge, uploads
from .config import (CLAUDE_BIN, WORKSPACE, DATA, SSRS_ROOT, MAX_PARALLEL, RUN_TIMEOUT, PYTHON, BASE, LIBRARY,
                     BIG_RDL, TASK_MODELS, EFFORTS, AI_WORKING)

# Everything below is keyed by (agent_id, conversation id or None): different conversations run side by side (up to
# MAX_PARALLEL in total), while one conversation's runs of one agent stay in order.
_locks = defaultdict(asyncio.Lock)
_sem = None
_procs = {}                                  # key -> process (for Stop)
_state = {}                                  # key -> {"status": ..., "activity": ...}
_stops = defaultdict(int)                    # conversation id -> how often it was stopped
STOPPED = "Stopped."                         # result of a run whose conversation was stopped: nothing may follow it

STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
             "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")


IDLE = {"status": "idle", "activity": ""}


def state(agent_id):
    """The agent as a whole: working if any of its runs is."""
    runs = [s for (a, _), s in list(_state.items()) if a == agent_id]
    return next((s for s in runs if s["status"] == "working"), runs[0] if runs else IDLE)


def conv_state(agent_id, conv):
    return _state.get((agent_id, conv), IDLE)


def _set(key, status, activity=""):
    if status == "idle":
        _state.pop(key, None)
    else:
        _state[key] = {"status": status, "activity": activity}


def session(agent_id, conv=None):
    """The agent's memory: of one conversation, or (a worker's direct chat) its own."""
    r = (db.one("select session_id, handover, ctx_tokens from conversations where id=? and agent_id=?", (conv, agent_id))
         if conv else None)
    return r or db.one("select session_id, handover, ctx_tokens from agents where id=?", (agent_id,))


def set_session(agent_id, conv=None, **cols):
    sets, vals = ", ".join(f"{k}=?" for k in cols), tuple(cols.values())
    if conv:
        db.x(f"update conversations set {sets} where id=? and agent_id=?", (*vals, conv, agent_id))
    else:
        db.x(f"update agents set {sets} where id=?", (*vals, agent_id))


def _settings_file():
    guard = str(BASE / "app" / "guard.py").replace("\\", "/")
    py = PYTHON.replace("\\", "/")
    # program + args (no shell: Git Bash isn't installed here); a guard that fails to run still BLOCKS the tool
    hook = [{"type": "command", "command": py, "args": [guard], "onFailure": "block"}]
    cfg = {"hooks": {"PreToolUse": [
        {"matcher": "Write|Edit|MultiEdit|NotebookEdit", "hooks": hook},
        {"matcher": "Read", "hooks": hook}]}}           # big RDL files must be read in parts (token saver)
    p = DATA / "agent_settings.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def _mcp_file(agent, index_tools, sql_tools, run="", files=False):
    script = str(BASE / "app" / "mcp_tools.py")
    env = {"AGENT_KEY": agent["key"], "AGENT_CONV": str(db.CONV.get() or "")}
    servers = {}
    if index_tools:
        servers["ssrs"] = {"type": "stdio", "command": PYTHON, "args": [script], "env": env}
    if sql_tools:
        servers["sql"] = {"type": "stdio", "command": PYTHON, "args": [script, "--sql"], "env": env}
    if files:
        servers["files"] = {"type": "stdio", "command": PYTHON, "args": [script, "--files"],
                            "env": {"UPLOADS_DIR": str(uploads.UPLOADS)}}
    p = DATA / f"mcp_{agent['key']}{run}.json"
    p.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return p


def _scoped_read(agent, prompt):
    """An agent without Read gets it for this run only when the prompt carries screenshots (guard confines it)."""
    tools = [t.strip() for t in (agent["tools"] or "").split(",")]
    return "Read" not in tools and uploads.has_image(prompt)


def _build_cmd(agent, prompt_file, fresh=False, model=None, no_tools=False, read_scope=False, run="", files=False):
    cmd = [CLAUDE_BIN, "-p", "--output-format", "stream-json", "--verbose",
           "--model", model or agent["model"],
           "--append-system-prompt-file", str(prompt_file),
           "--settings", str(_settings_file()),
           "--add-dir", SSRS_ROOT, "--add-dir", str(LIBRARY), "--add-dir", str(uploads.UPLOADS)]
    # set explicitly, so a Claude Code update can't change it; quick jobs handed to haiku stay at medium
    effort = agent.get("effort") if agent.get("effort") in EFFORTS else "medium"
    cmd += ["--effort", "medium" if model == "haiku" else effort]
    if no_tools:
        return cmd + ["--tools", ""]
    tools = [t.strip() for t in agent["tools"].split(",") if t.strip()]
    if read_scope and "Read" not in tools:
        tools.append("Read")
    builtins = [t for t in tools if t not in ("ReportIndex", "SqlReadOnly")]
    # --tools = the ONLY built-in tools that exist for this agent ("" = none). This also removes the
    # built-in Agent/Task sub-agent tool so the manager can't bypass the team.
    cmd += ["--tools", ",".join(builtins)]
    allowed = list(builtins)
    ix, sq = "ReportIndex" in tools, "SqlReadOnly" in tools
    if ix or sq or files:   # our read-only MCP servers (report index / SQL / rows of attached Excel files)
        cmd += ["--mcp-config", str(_mcp_file(agent, ix, sq, run, files)), "--strict-mcp-config"]
        allowed += (["mcp__ssrs"] if ix else []) + (["mcp__sql"] if sq else []) + (["mcp__files"] if files else [])
    if allowed:
        cmd += ["--allowedTools", ",".join(allowed)]
    if agent.get("session_id") and not fresh:
        cmd += ["--resume", agent["session_id"]]
    return cmd


async def run_agent(agent_id, prompt, task_id=None, fresh=False, model=None, no_tools=False, conv=None):
    """Returns (final_text, is_error).
    conv: the conversation it runs for (default: the current one).
    fresh=True: a clean, one-off session (delegated tasks, condensing): no chat history is loaded or saved.
    model: per-run override (e.g. haiku for quick lookups). no_tools: plain text answer, no tools at all."""
    global _sem
    if _sem is None:
        _sem = asyncio.Semaphore(MAX_PARALLEL)
    if model not in TASK_MODELS:
        model = None
    conv = conv or db.CONV.get()
    key, run, stops = (agent_id, conv), f"_{uuid.uuid4().hex[:8]}", _stops[conv]
    if conv_state(*key)["status"] != "working":
        _set(key, "queued", "waiting for a free slot")
    try:
        async with _locks[key], _sem:
            if conv and _stops[conv] != stops:      # stopped while it waited for its turn
                return STOPPED, True
            agent = db.one("select * from agents where id=?", (agent_id,))
            agent.update(session(agent_id, conv))
            prompt_file = DATA / f"prompt_{agent['key']}{run}.md"      # per run: runs of one agent may overlap
            prompt_file.write_text(agent["system_prompt"] + ("" if no_tools else knowledge.block(agent["key"], prompt)),
                                   encoding="utf-8")
            ask = prompt
            if not fresh and not agent.get("session_id"):
                ask = _carry(agent, conv) + prompt
                if agent.get("handover"):
                    set_session(agent_id, conv, handover=None)
            text, err = await _once(agent, ask, prompt_file, task_id, fresh, model, no_tools, conv, run)
            if (err and agent.get("session_id") and not fresh and "session" in (text or "").lower()
                    and not (conv and _stops[conv] != stops)):
                # stale session (e.g. an old chat reopened after the CLI dropped it): start fresh once, with the history
                set_session(agent_id, conv, session_id=None)
                agent["session_id"] = None
                text, err = await _once(agent, _carry(agent, conv) + prompt, prompt_file, task_id, fresh, model,
                                        no_tools, conv, run)
            if conv and _stops[conv] != stops:
                return STOPPED, True
            return text, err
    finally:
        if not _locks[key].locked():      # otherwise the next run in line has already set its own state
            _set(key, "idle")
        for f in DATA.glob(f"*{run}.*"):      # this run's prompt and MCP files
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass


def _carry(agent, conv):
    """What a new session is told about the conversation so far: the condensed handover, or else the messages."""
    prior = agent.get("handover")
    if not prior and conv and db.one("""select 1 from messages where conv_id=? and agent_id=? and role='assistant'
                                        and task_id is null limit 1""", (conv, agent["id"])):
        prior = _history(agent["id"], conv, 30)
    return f"[Handover: summary of your earlier conversation with the human]\n{prior}\n[End of handover]\n\n" if prior else ""


def _history(agent_id, conv=None, limit=60):
    rows = db.q("""select * from (select id, role, content, user, attachments from messages where agent_id=? and task_id is null
                   and conv_id is ? and role in ('user','assistant','system') order by id desc limit ?) order by id""",
                (agent_id, conv, limit))
    out = []
    for r in rows:
        c = r["content"]
        if r["role"] == "system" and len(c) > 400:
            c = c[:400] + " …"
        if r.get("attachments"):
            c += uploads.prompt_note(json.loads(r["attachments"]), brief=True)
        out.append(f"{(r['user'] or r['role']).upper()}: {c[:2500]}")
    return "\n\n".join(out)


async def condense(agent_id, conv=None):
    """Chat context got big: summarise it (cheap model, no tools), then start a fresh session from the summary.
    Lessons and platform state persist on their own, so the summary only needs the conversation."""
    prior = session(agent_id, conv).get("handover") or ""
    prompt = ("Write a HANDOVER for yourself: you are about to continue this conversation in a fresh session and "
              "will see only this handover. Keep (max ~600 words, bullet points): what the human asked for and decided, "
              "open requests and their status, task/approval/publication/copy numbers and file paths still in play, "
              "agreed rules or preferences, and the next step. Drop finished chatter and anything already reported.\n\n"
              + (f"[Previous handover]\n{prior}\n\n" if prior else "") + "[Conversation]\n" + _history(agent_id, conv))
    text, err = await run_agent(agent_id, prompt, fresh=True, model="haiku", no_tools=True, conv=conv)
    if err or len(text) < 50:
        return False
    set_session(agent_id, conv, handover=text.strip(), session_id=None, ctx_tokens=0)
    db.add_message(agent_id, "system", "🗜 Conversation condensed to save tokens; the next reply starts from this handover:\n"
                   + text.strip(), conv=conv)
    return True


async def _once(agent, prompt, prompt_file, task_id, fresh=False, model=None, no_tools=False, conv=None, run=""):
    aid = agent["id"]
    key = (aid, conv)
    env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
    env["AGENT_WORKSPACE"] = str(WORKSPACE)
    env["AGENT_BIG_RDL"] = str(BIG_RDL)
    env["AGENT_EXTRA_WRITE"] = str(AI_WORKING)
    scoped = not no_tools and _scoped_read(agent, prompt)
    env.pop("AGENT_READ_SCOPE", None)
    if scoped:
        env["AGENT_READ_SCOPE"] = str(uploads.UPLOADS)
    files = not no_tools and (uploads.has_excel(prompt) or chats.has_excel(conv))
    _set(key, "working", "starting")
    final, is_err, usage_logged = "", False, False
    ctx_last = 0
    try:
        proc = await asyncio.create_subprocess_exec(
            *_build_cmd(agent, prompt_file, fresh, model, no_tools, scoped, run, files), cwd=str(WORKSPACE), env=env, limit=1 << 25,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except Exception as e:
        return f"Could not start Claude CLI: {e}", True
    _procs[key] = proc
    proc.stdin.write(prompt.encode("utf-8"))
    await proc.stdin.drain()
    proc.stdin.close()
    stderr_task = asyncio.create_task(proc.stderr.read())

    async def pump():
        nonlocal final, is_err, usage_logged, ctx_last
        async for raw in proc.stdout:
            try:
                ev = json.loads(raw)
            except Exception:
                continue
            t = ev.get("type")
            if t == "system" and ev.get("session_id"):
                if not fresh:
                    set_session(aid, conv, session_id=ev["session_id"])
            elif t == "assistant":
                mu = ev.get("message", {}).get("usage") or {}
                if mu:   # context size of this model call = what the next call has to re-read
                    ctx_last = (mu.get("input_tokens", 0) + mu.get("cache_read_input_tokens", 0) +
                                mu.get("cache_creation_input_tokens", 0))
                for b in (ev.get("message", {}).get("content") or []):
                    if b.get("type") == "tool_use":
                        desc = _describe(b)
                        _set(key, "working", desc)
                        db.add_message(aid, "tool", desc, task_id, conv=conv)
                    elif b.get("type") == "text" and b.get("text", "").strip():
                        _set(key, "working", "writing reply")
            elif t == "result":
                final = ev.get("result") or ""
                is_err = bool(ev.get("is_error"))
                u = ev.get("usage") or {}
                db.x("""insert into usage(ts,agent_id,task_id,model,input_tokens,output_tokens,cache_read,cache_create,
                        duration_ms,notional_usd,ctx_last) values(?,?,?,?,?,?,?,?,?,?,?)""",
                     (db.now(), aid, task_id, model or agent["model"], u.get("input_tokens", 0), u.get("output_tokens", 0),
                      u.get("cache_read_input_tokens", 0), u.get("cache_creation_input_tokens", 0),
                      ev.get("duration_ms", 0), ev.get("total_cost_usd", 0) or 0, ctx_last))
                usage_logged = True
                if ev.get("session_id") and not fresh:
                    set_session(aid, conv, session_id=ev["session_id"], ctx_tokens=ctx_last)

    try:
        await asyncio.wait_for(pump(), timeout=RUN_TIMEOUT)
        await proc.wait()
    except asyncio.TimeoutError:
        proc.kill()
        return f"Timed out after {RUN_TIMEOUT}s.", True
    finally:
        _procs.pop(key, None)
    err_out = (await stderr_task).decode("utf-8", "replace").strip()
    if not final:
        return (err_out or "Agent produced no output (stopped or failed).")[:3000], True
    return final, is_err


def _describe(block):
    name, inp = block.get("name", "tool"), block.get("input") or {}
    detail = (inp.get("file_path") or inp.get("pattern") or inp.get("path") or inp.get("query") or
              inp.get("table") or inp.get("command") or "")
    if name == "mcp__sql__run_query":
        detail = f"{inp.get('server')}/{inp.get('database')}: {' '.join(str(inp.get('sql', '')).split())}"
    elif name.startswith("mcp__sql__"):
        detail = " ".join(str(inp.get(k)) for k in ("server", "database", "table", "filter", "name") if inp.get(k))
    return f"{name.replace('mcp__ssrs__', '📚 ').replace('mcp__sql__', '🛢 ').replace('mcp__files__', '📗 ')} {str(detail)[:140]}".strip()


def _kill(match):
    n = 0
    for key, p in list(_procs.items()):
        if match(key) and p.returncode is None:
            p.kill()
            n += 1
    return n


def stop(agent_id):
    """Stop whatever this agent is running (admins, from the agent's own page)."""
    return _kill(lambda k: k[0] == agent_id) > 0


def stop_conv(conv):
    """Stop all work of one conversation: the manager's reply and every teammate's task, running or waiting."""
    _stops[conv] += 1
    db.x("update tasks set status='error', result=?, finished=? where conv_id=? and status in ('queued','running')",
         (STOPPED, db.now(), conv))
    return _kill(lambda k: k[1] == conv)
