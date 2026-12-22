import contextvars
import sqlite3
import time
from .config import DB_PATH

# The conversation the current work belongs to. orchestrator sets it when a run starts; asyncio tasks and worker threads
# inherit it, so messages, tasks, approvals and notes created along the way go back to the person who asked.
CONV = contextvars.ContextVar("conv", default=None)

SCHEMA = """
create table if not exists agents(
  id integer primary key autoincrement,
  key text unique not null,
  name text not null,
  title text not null default '',
  emoji text not null default '🤖',
  model text not null default 'sonnet',
  tools text not null default '',
  can_delegate integer not null default 0,
  system_prompt text not null default '',
  session_id text,
  enabled integer not null default 1
);
create table if not exists messages(
  id integer primary key autoincrement,
  agent_id integer not null,
  role text not null,            -- user | assistant | tool | system
  content text not null,
  task_id integer,
  ts integer not null
);
create index if not exists ix_msg_agent on messages(agent_id, id);
create table if not exists tasks(
  id integer primary key autoincrement,
  batch text,
  depth integer not null default 0,
  from_agent integer,
  to_agent integer not null,
  title text not null,
  instructions text not null,
  status text not null default 'queued',  -- queued | running | done | error
  result text,
  created integer not null,
  finished integer
);
create table if not exists approvals(
  id integer primary key autoincrement,
  agent_id integer not null,
  kind text not null default 'general',   -- general | report_promote
  title text not null,
  summary text not null default '',
  copy_id integer,
  status text not null default 'pending', -- pending | approved | denied
  note text,
  created integer not null,
  decided integer
);
create table if not exists usage(
  id integer primary key autoincrement,
  ts integer not null,
  agent_id integer not null,
  task_id integer,
  model text,
  input_tokens integer default 0,
  output_tokens integer default 0,
  cache_read integer default 0,
  cache_create integer default 0,
  duration_ms integer default 0,
  notional_usd real default 0           -- what API billing WOULD cost. Not charged: we run on subscription.
);
create table if not exists users(
  id integer primary key autoincrement,
  username text unique not null,
  display text not null default '',
  pw_hash text not null,
  role text not null default 'member',   -- viewer | member | approver | admin
  active integer not null default 1,
  created integer not null,
  last_login integer
);
create table if not exists meta(k text primary key, v text);
create table if not exists report_copies(
  id integer primary key autoincrement,
  original text not null,
  working text not null,
  sha_original text not null,
  requested_by integer,
  status text not null default 'open',  -- open | promoted | discarded
  backup text,
  created integer not null,
  promoted integer
);
"""


def conn():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("pragma journal_mode=wal")
    return c


MIGRATIONS = [  # (table, column, declaration) — added if missing
    ("publications", "smoke", "text"),
    ("publications", "test_params", "text"),
    ("messages", "user", "text"),
    ("approvals", "decided_by", "text"),
    ("report_copies", "requested_by_user", "text"),
    ("approvals", "data", "text"),            # JSON payload (e.g. publication_id, final_folder)
    ("agents", "ctx_tokens", "integer"),      # size of the agent's chat context after its last turn
    ("agents", "effort", "text not null default 'medium'"),   # thinking effort, passed to claude --effort
    ("agents", "handover", "text"),           # condensed summary carried into a fresh chat session
    ("tasks", "model", "text"),               # model actually used for the task
    ("tasks", "rating", "integer"),           # human feedback: 1 = good, -1 = bad
    ("tasks", "rating_note", "text"),
    ("tasks", "rated_by", "text"),
    ("usage", "ctx_last", "integer"),         # context size of the last model call in the turn
    ("lessons", "kind", "text default 'rule'"),  # rule | preference | decision
    ("users", "autonomy", "text"),               # consultative | balanced | autonomous (null = site default)
    ("messages", "attachments", "text"),          # JSON list of screenshot names in data/uploads
    ("publications", "copy_id", "integer"),       # the working copy a fix was published from (share file follows)
    ("messages", "conv_id", "integer"),           # conversation it belongs to (app/chats.py); null = chat with a worker
    ("tasks", "conv_id", "integer"),
    ("approvals", "conv_id", "integer"),
    ("decisions", "conv_id", "integer"),
    ("publications", "conv_id", "integer"),
    ("agent_notes", "conv_id", "integer"),
    ("publications", "export_only", "integer"),   # made for Excel export: page width is advice, not a gate
    ("publications", "page_file", "text"),        # HTML report: the designer's page settings (null = classic SSRS report)
    ("publications", "page_check", "text"),       # JSON: last automatic browser check {problems, warnings, shots, runs}
    ("lessons", "report", "text"),                # only for one report (number or title): given when a task mentions it
    ("lessons", "page", "text"),                  # wiki page a proposal goes to (approved -> merged, status 'merged')
    ("lessons", "section", "text"),
    ("lessons", "action", "text"),                # add | replace | new_section
    ("lessons", "old_text", "text"),              # replace: the exact wording it replaces
    ("lessons", "core", "integer default 0"),     # 1 = always in the prompt (kept small)
    ("lessons", "replaces", "integer"),           # an improved wording of this lesson; approving it retires the old one
    ("decisions", "shown", "integer"),            # when an assumption was last listed to the human in a hand-over
]

LEARN_SCHEMA = """
create table if not exists lessons(               -- team knowledge: approved lessons go into agents' instructions
  id integer primary key autoincrement,
  text text not null,
  agents text not null default '*',               -- '*' = everyone, else comma-separated agent keys
  tags text not null default '',
  status text not null default 'proposed',        -- proposed | active | rejected | retired
  source text not null default 'agent',           -- agent | human | retro | seed
  agent_id integer, task_id integer,
  created integer, decided integer, decided_by text, note text,
  used integer not null default 0);               -- how many runs it was handed to
create table if not exists wiki_pages(            -- team wiki (app/wiki.py): approved lessons are merged into sections
  id integer primary key autoincrement, slug text unique, title text not null, summary text not null default '',
  agents text not null default '*', position integer not null default 0, created integer);
create table if not exists wiki_sections(
  id integer primary key autoincrement, page_id integer not null, title text not null, body text not null default '',
  keywords text not null default '',              -- comma-separated: a task that mentions one gets a pointer here
  position integer not null default 0, reads integer not null default 0, last_read integer,
  updated integer, updated_by text);
create table if not exists wiki_history(          -- every change keeps the text before it (undo, audit)
  id integer primary key autoincrement, section_id integer, page_id integer, title text, before text, after text,
  by text, ts integer, lesson_id integer, note text, old_title text, old_keywords text);
create index if not exists wiki_history_section on wiki_history(section_id);
"""

DECISIONS_SCHEMA = """
create table if not exists decisions(             -- assumptions the team made and questions for the human
  id integer primary key autoincrement,
  kind text not null,                             -- assumption | question
  topic text not null default '',                 -- scope: the report / request it belongs to ('' = general)
  text text not null,
  basis text not null default '',                 -- evidence it rests on (report, table, lesson) / why it blocks
  risk text not null default 'medium',            -- low | medium | high
  options text, recommend text,
  blocking integer not null default 0,
  status text not null default 'open',            -- open | confirmed | rejected | answered
  answer text, evidence text,                     -- the human's answer and their own words
  agent_id integer, task_id integer,
  created integer, decided integer, decided_by text, lesson_id integer);
"""

PUBLISH_SCHEMA = """
create table if not exists publications(
  id integer primary key autoincrement,
  server text not null, file text not null, title text, number text, name text,
  test_path text, final_folder text, final_path text, replaces text,
  status text not null default 'testing',      -- testing | live | removed | failed
  warnings text, agent_id integer, created integer, moved integer, moved_by text,
  runs integer default 0, errors integer default 0, users text, last_run text, last_check integer,
  live_backup text);
create table if not exists agent_notes(          -- platform facts handed to an agent at the start of its next turn
  id integer primary key autoincrement, agent_id integer, text text, ts integer, delivered integer default 0);
create table if not exists report_numbers(        -- numbers handed out by the platform: never reused
  number text primary key, name text, publication_id integer, reserved integer, folder text);
create table if not exists number_shares(         -- a human allowed a different report to share a used number
  id integer primary key autoincrement, number text not null, title_key text not null, title text,
  approval_id integer, by text, created integer);
"""

CHATS_SCHEMA = """
create table if not exists conversations(        -- see app/chats.py
  id integer primary key autoincrement,
  user_id integer,                                -- owner (null for team / archive)
  agent_id integer not null,
  kind text not null default 'chat',              -- chat | team | archive
  title text not null default '',
  shared integer not null default 0,
  session_id text, handover text, ctx_tokens integer not null default 0,   -- the agent's memory of THIS conversation
  last_msg integer not null default 0, seen_msg integer not null default 0,  -- unread marker for the owner
  created integer, updated integer, deleted integer, purged integer not null default 0);
create index if not exists ix_conv_user on conversations(user_id, updated);
"""


def init():
    with conn() as c:
        c.executescript(SCHEMA)
        c.executescript(PUBLISH_SCHEMA)
        c.executescript(LEARN_SCHEMA)
        c.executescript(DECISIONS_SCHEMA)
        c.executescript(CHATS_SCHEMA)
        for table, col, decl in MIGRATIONS:
            cols = {r[1] for r in c.execute(f"pragma table_info({table})")}
            if col not in cols:
                c.execute(f"alter table {table} add column {col} {decl}")
        c.execute("create index if not exists ix_msg_conv on messages(conv_id, id)")


def q(sql, args=()):
    c = conn()
    try:
        return [dict(r) for r in c.execute(sql, args).fetchall()]
    finally:
        c.close()


def one(sql, args=()):
    r = q(sql, args)
    return r[0] if r else None


def x(sql, args=(), rowcount=False):
    c = conn()
    try:
        cur = c.execute(sql, args)
        c.commit()
        return cur.rowcount if rowcount else cur.lastrowid
    finally:
        c.close()


def now():
    return int(time.time())


def team_conv(agent_id):
    """The manager's "Team updates" conversation (None for every other agent)."""
    r = one("select id from conversations where kind='team' and agent_id=?", (agent_id,))
    return r["id"] if r else None


def resolve_conv(agent_id, conv=None):
    """Where something for this agent goes: the given (or current) conversation. The manager has no chat outside a
    conversation, so anything without one, or whose conversation was deleted, goes to Team updates."""
    conv = conv or CONV.get()
    if conv and not one("select 1 from conversations where id=? and (deleted is not null or purged=1)", (conv,)):
        return conv
    return team_conv(agent_id) or conv


def note(agent_id, text, conv=None):
    """Show `text` in the agent's chat now AND give it to the agent at the start of its next turn there."""
    conv = resolve_conv(agent_id, conv)
    add_message(agent_id, "system", text, conv=conv, notify=True)
    x("insert into agent_notes(agent_id,text,ts,conv_id) values(?,?,?,?)", (agent_id, text, now(), conv))


def take_notes(agent_id, conv=None):
    sql, args = "select id, text from agent_notes where agent_id=? and delivered=0", (agent_id,)
    if team_conv(agent_id):       # the manager: only this conversation's notes
        sql, args = sql + " and conv_id is ?", (agent_id, resolve_conv(agent_id, conv))
    rows = q(sql + " order by id", args)
    if rows:
        x(f"update agent_notes set delivered=1 where id in ({','.join(str(r['id']) for r in rows)})")
    return [r["text"] for r in rows]


def add_message(agent_id, role, content, task_id=None, user=None, attachments=None, conv=None, notify=False):
    import json
    conv = resolve_conv(agent_id, conv)
    mid = x("insert into messages(agent_id,role,content,task_id,ts,user,attachments,conv_id) values(?,?,?,?,?,?,?,?)",
            (agent_id, role, content, task_id, now(), user, json.dumps(attachments) if attachments else None, conv))
    if conv and role in ("user", "assistant", "system"):
        x("update conversations set updated=?, last_msg=case when ? then ? else last_msg end where id=? and agent_id=?",
          (now(), 1 if notify or role == "assistant" else 0, mid, conv, agent_id))
    return mid
