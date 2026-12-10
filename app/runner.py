"""Runs one agent turn by spawning the Claude Code CLI in headless mode.
Auth = your claude.ai subscription login. API-key env vars are stripped so API billing can never be used."""
import asyncio
import json
import os
from collections import defaultdict

from . import db, knowledge, uploads
from .config import (CLAUDE_BIN, WORKSPACE, DATA, SSRS_ROOT, MAX_PARALLEL, RUN_TIMEOUT, PYTHON, BASE, LIBRARY,
                     BIG_RDL, TASK_MODELS, AI_WORKING)

_locks = defaultdict(asyncio.Lock)          # one run at a time per agent (keeps its session consistent)
_sem = None
_procs = {}                                  # agent_id -> process (for Stop)
_state = {}                                  # agent_id -> {"status": ..., "activity": ...}

STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
             "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")


def state(agent_id):
    return _state.get(agent_id, {"status": "idle", "activity": ""})


def _set(agent_id, status, activity=""):
    _state[agent_id] = {"status": status, "activity": activity}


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


def _mcp_file(agent, index_tools, sql_tools):
    script = str(BASE / "app" / "mcp_tools.py")
    env = {"AGENT_KEY": agent["key"]}
    servers = {}
    if index_tools:
        servers["ssrs"] = {"type": "stdio", "command": PYTHON, "args": [script], "env": env}
    if sql_tools:
        servers["sql"] = {"type": "stdio", "command": PYTHON, "args": [script, "--sql"], "env": env}
    p = DATA / f"mcp_{agent['key']}.json"
    p.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return p


def _scoped_read(agent, prompt):
    """An agent without Read gets it for this run only when the prompt carries screenshots (guard confines it)."""
    tools = [t.strip() for t in (agent["tools"] or "").split(",")]
    return "Read" not in tools and uploads.mentions(prompt)


def _build_cmd(agent, prompt_file, fresh=False, model=None, no_tools=False, read_scope=False):
    cmd = [CLAUDE_BIN, "-p", "--output-format", "stream-json", "--verbose",
           "--model", model or agent["model"],
           "--append-system-prompt-file", str(prompt_file),
           "--settings", str(_settings_file()),
           "--add-dir", SSRS_ROOT, "--add-dir", str(LIBRARY), "--add-dir", str(uploads.UPLOADS)]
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
    if ix or sq:   # our read-only MCP servers (report index / SQL)
        cmd += ["--mcp-config", str(_mcp_file(agent, ix, sq)), "--strict-mcp-config"]
        allowed += (["mcp__ssrs"] if ix else []) + (["mcp__sql"] if sq else [])
    if allowed:
        cmd += ["--allowedTools", ",".join(allowed)]
    if agent.get("session_id") and not fresh:
        cmd += ["--resume", agent["session_id"]]
    return cmd


async def run_agent(agent_id, prompt, task_id=None, fresh=False, model=None, no_tools=False):
    """Returns (final_text, is_error).
    fresh=True: a clean, one-off session (delegated tasks, condensing): no chat history is loaded or saved.
    model: per-run override (e.g. haiku for quick lookups). no_tools: plain text answer, no tools at all."""
    global _sem
    if _sem is None:
        _sem = asyncio.Semaphore(MAX_PARALLEL)
    if model not in TASK_MODELS:
        model = None
    _set(agent_id, "queued", "waiting for a free slot")
    async with _locks[agent_id], _sem:
        agent = db.one("select * from agents where id=?", (agent_id,))
        prompt_file = DATA / f"prompt_{agent['key']}{'_t' if fresh else ''}.md"
        prompt_file.write_text(agent["system_prompt"] + ("" if no_tools else knowledge.block(agent["key"])),
                               encoding="utf-8")
        if not fresh and not agent.get("session_id") and agent.get("handover"):
            # chat was condensed: start the new session from the handover summary
            prompt = ("[Handover: summary of your earlier conversation with the humans]\n" + agent["handover"] +
                      "\n[End of handover]\n\n" + prompt)
            db.x("update agents set handover=null where id=?", (agent_id,))
        text, err = await _once(agent, prompt, prompt_file, task_id, fresh, model, no_tools)
        if err and agent.get("session_id") and not fresh and "session" in (text or "").lower():
            # stale session: start fresh once
            db.x("update agents set session_id=null where id=?", (agent_id,))
            agent["session_id"] = None
            text, err = await _once(agent, prompt, prompt_file, task_id, fresh, model, no_tools)
        _set(agent_id, "idle")
        return text, err


def _history(agent_id, limit=60):
    rows = db.q("""select * from (select id, role, content, user, attachments from messages where agent_id=? and task_id is null
                   and role in ('user','assistant','system') order by id desc limit ?) order by id""", (agent_id, limit))
    out = []
    for r in rows:
        c = r["content"]
        if r["role"] == "system" and len(c) > 400:
            c = c[:400] + " …"
        if r.get("attachments"):
            c += uploads.prompt_note(json.loads(r["attachments"]))
        out.append(f"{(r['user'] or r['role']).upper()}: {c[:2500]}")
    return "\n\n".join(out)


async def condense(agent_id):
    """Chat context got big: summarise it (cheap model, no tools), then start a fresh session from the summary.
    Lessons and platform state persist on their own, so the summary only needs the conversation."""
    a = db.one("select * from agents where id=?", (agent_id,))
    prior = a.get("handover") or ""
    prompt = ("Write a HANDOVER for yourself: you are about to continue this conversation in a fresh session and "
              "will see only this handover. Keep (max ~600 words, bullet points): what the human asked for and decided, "
              "open requests and their status, task/approval/publication/copy numbers and file paths still in play, "
              "agreed rules or preferences, and the next step. Drop finished chatter and anything already reported.\n\n"
              + (f"[Previous handover]\n{prior}\n\n" if prior else "") + "[Conversation]\n" + _history(agent_id))
    text, err = await run_agent(agent_id, prompt, fresh=True, model="haiku", no_tools=True)
    if err or len(text) < 50:
        return False
    db.x("update agents set handover=?, session_id=null, ctx_tokens=0 where id=?", (text.strip(), agent_id))
    db.add_message(agent_id, "system", "🗜 Conversation condensed to save tokens; the next reply starts from this handover:\n"
                   + text.strip())
    return True


async def _once(agent, prompt, prompt_file, task_id, fresh=False, model=None, no_tools=False):
    aid = agent["id"]
    env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
    env["AGENT_WORKSPACE"] = str(WORKSPACE)
    env["AGENT_BIG_RDL"] = str(BIG_RDL)
    env["AGENT_EXTRA_WRITE"] = str(AI_WORKING)
    scoped = not no_tools and _scoped_read(agent, prompt)
    env.pop("AGENT_READ_SCOPE", None)
    if scoped:
        env["AGENT_READ_SCOPE"] = str(uploads.UPLOADS)
    _set(aid, "working", "starting")
    final, is_err, usage_logged = "", False, False
    ctx_last = 0
    try:
        proc = await asyncio.create_subprocess_exec(
            *_build_cmd(agent, prompt_file, fresh, model, no_tools, scoped), cwd=str(WORKSPACE), env=env, limit=1 << 25,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except Exception as e:
        return f"Could not start Claude CLI: {e}", True
    _procs[aid] = proc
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
                    db.x("update agents set session_id=? where id=?", (ev["session_id"], aid))
            elif t == "assistant":
                mu = ev.get("message", {}).get("usage") or {}
                if mu:   # context size of this model call = what the next call has to re-read
                    ctx_last = (mu.get("input_tokens", 0) + mu.get("cache_read_input_tokens", 0) +
                                mu.get("cache_creation_input_tokens", 0))
                for b in (ev.get("message", {}).get("content") or []):
                    if b.get("type") == "tool_use":
                        desc = _describe(b)
                        _set(aid, "working", desc)
                        db.add_message(aid, "tool", desc, task_id)
                    elif b.get("type") == "text" and b.get("text", "").strip():
                        _set(aid, "working", "writing reply")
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
                    db.x("update agents set session_id=?, ctx_tokens=? where id=?", (ev["session_id"], ctx_last, aid))

    try:
        await asyncio.wait_for(pump(), timeout=RUN_TIMEOUT)
        await proc.wait()
    except asyncio.TimeoutError:
        proc.kill()
        return f"Timed out after {RUN_TIMEOUT}s.", True
    finally:
        _procs.pop(aid, None)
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
    return f"{name.replace('mcp__ssrs__', '📚 ').replace('mcp__sql__', '🛢 ')} {str(detail)[:140]}".strip()


def stop(agent_id):
    p = _procs.get(agent_id)
    if p and p.returncode is None:
        p.kill()
        return True
    return False
