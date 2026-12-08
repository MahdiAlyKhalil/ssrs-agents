"""Execution-first decision making: the team resolves gaps itself and only interrupts the human when it must.

- An ASSUMPTION is the team's own pick for a low- or medium-risk gap. It is recorded, the work continues, and it is
  listed for the human in every delivery. It is never team knowledge: only a human confirming it can make it a rule.
- A QUESTION goes to the human only when it blocks progress or carries real business risk. A non-blocking question
  that comes with a recommendation is recorded as an assumption instead (no interruption).
- A human's ANSWER (or confirmation) is a decision, scoped to its topic. Making it a standing team rule is a separate
  human step (it becomes an active lesson).
"""
import difflib
import json
import re

from . import db

RISKS = ("low", "medium", "high")
MAX_OPEN_QUESTIONS = 3       # questions waiting for the human at once; ask them together, not one by one
CONTEXT_CHARS = 2500         # cap on what is injected into the manager's turn


class DecisionError(ValueError):
    pass


def _risk(v):
    v = str(v or "").strip().lower()
    return v if v in RISKS else "medium"


def _text(d, *keys):
    for k in keys:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _norm(t):
    return re.sub(r"\s+", " ", (t or "").strip().lower())


def triage(d, kind="question"):
    """Pure rule: what the platform does with an assumption or question block.
    Returns 'assume' (record it, keep working), 'ask' (show it to the human) or 'refuse' (with a reason)."""
    risk, blocking = _risk(d.get("risk")), bool(d.get("blocking"))
    if kind == "assumption":
        if risk == "high":
            return "refuse", ("A high-risk gap can't be assumed: ask the human with a question block "
                              "(blocking, with options and your recommendation).")
        return "assume", ""
    if risk == "high" or blocking:
        if len(_text(d, "why", "basis")) < 10:
            return "refuse", ("Say why it can't be decided from reports, data or team knowledge ('why'), "
                              "or decide it yourself and record an assumption.")
        return "ask", ""
    if _text(d, "recommend"):
        return "assume", ""
    return "refuse", ("Not blocking and not high-risk: pick the most reasonable option, record it as an assumption "
                      "and continue. Don't interrupt the human for it.")


def _dup(kind, topic, text):
    for r in db.q("select * from decisions where kind=? and status='open' and lower(topic)=lower(?)", (kind, topic)):
        if difflib.SequenceMatcher(None, _norm(text), _norm(r["text"])).ratio() > 0.9:
            return r
    return None


def assume(d, agent_id, task_id=None):
    """Record an assumption. Returns its id; raises DecisionError when it must be a question instead."""
    text = _text(d, "text", "assumption")
    if len(text) < 8:
        raise DecisionError("assumption needs 'text' (what you assumed)")
    action, why = triage(d, "assumption")
    if action == "refuse":
        raise DecisionError(why)
    topic = _text(d, "topic")[:120]
    dup = _dup("assumption", topic, text)
    if dup:
        return dup["id"]
    return db.x("""insert into decisions(kind,topic,text,basis,risk,agent_id,task_id,created)
                   values('assumption',?,?,?,?,?,?,?)""",
                (topic, text[:1000], _text(d, "basis", "why")[:600], _risk(d.get("risk")), agent_id, task_id, db.now()))


def ask(d, agent, task_id=None):
    """Handle a question block. Returns (outcome, id, message for the agent).
    outcome: 'asked' (waiting for the human), 'assumed' (recorded as an assumption instead), 'escalated' (a team
    member's question, passed to the manager), 'refused'."""
    text = _text(d, "text", "question")
    if len(text) < 8:
        return "refused", None, "Question not raised: it needs 'text'."
    action, why = triage(d, "question")
    rec = _text(d, "recommend")
    topic = _text(d, "topic")[:120]
    if action == "assume":
        aid = assume({"topic": topic, "text": f"{text} -> {rec}", "risk": d.get("risk") or "medium",
                      "basis": _text(d, "why", "basis") or "recommended option"}, agent["id"], task_id)
        return "assumed", aid, (f"📝 Question not sent to the human: it isn't blocking and has a recommendation, so it "
                                f"was recorded as assumption #{aid} ({rec}). Carry on with it; the human sees it in "
                                f"the delivery and can correct it.")
    if action == "refuse":
        return "refused", None, f"Question not raised: {why}"
    if not agent.get("can_delegate"):
        return "escalated", None, ""
    dup = _dup("question", topic, text)
    if dup:
        return "asked", dup["id"], f"❓ Question #{dup['id']} is already waiting for the human."
    n = db.one("select count(*) n from decisions where kind='question' and status='open'")["n"]
    if n >= MAX_OPEN_QUESTIONS:
        return "refused", None, (f"Question not raised: {n} questions are already waiting. Build on your recommended "
                                 f"option (record an assumption) or fold it into an open question.")
    opts = d.get("options")
    qid = db.x("""insert into decisions(kind,topic,text,basis,risk,options,recommend,blocking,agent_id,task_id,created)
                  values('question',?,?,?,?,?,?,?,?,?,?)""",
               (topic, text[:1000], _text(d, "why", "basis")[:600], _risk(d.get("risk")),
                json.dumps(opts) if isinstance(opts, list) else None, rec[:300] or None,
                1 if d.get("blocking") else 0, agent["id"], task_id, db.now()))
    return "asked", qid, (f"❓ Question #{qid} is waiting for the human (Approvals page). Keep working on everything "
                          f"that doesn't depend on the answer.")


def _human_words_since(agent_id, ts):
    return db.one("""select content, user from messages where agent_id=? and role='user' and task_id is null
                     and user is not null and ts>=? order by id desc limit 1""", (agent_id, ts))


def record(d, agent_id):
    """A ```decision``` block from the manager: the human answered or confirmed something in chat.
    Only accepted when the human actually wrote in the chat after the item was raised (their words are kept)."""
    if d.get("question_id"):
        r = db.one("select * from decisions where id=? and kind='question'", (int(d["question_id"]),))
        if not r or r["status"] != "open":
            raise DecisionError("no open question with that id")
        said = _human_words_since(agent_id, r["created"])
        if not said:
            raise DecisionError("the human hasn't replied since the question was asked; keep it open")
        ans = _text(d, "answer")
        if not ans:
            raise DecisionError("decision needs 'answer'")
        answer(r["id"], ans, said["user"], said["content"])
        return f"Question #{r['id']} answered: {ans}"
    if d.get("assumption_id"):
        r = db.one("select * from decisions where id=? and kind='assumption'", (int(d["assumption_id"]),))
        if not r or r["status"] != "open":
            raise DecisionError("no open assumption with that id")
        st = str(d.get("status", "")).lower()
        if st not in ("confirmed", "rejected"):
            raise DecisionError("status must be 'confirmed' or 'rejected'")
        said = _human_words_since(agent_id, r["created"])
        if not said:
            raise DecisionError("the human hasn't said anything about it since it was recorded")
        (confirm if st == "confirmed" else reject)(r["id"], said["user"], evidence=said["content"])
        return f"Assumption #{r['id']} {st}."
    raise DecisionError("decision needs 'question_id' + 'answer', or 'assumption_id' + 'status'")


def answer(qid, text, by, evidence=""):
    db.x("""update decisions set status='answered', answer=?, evidence=?, decided=?, decided_by=? where id=?""",
         (text.strip()[:1000], (evidence or "")[:1000], db.now(), by, qid))
    return db.one("select * from decisions where id=?", (qid,))


def confirm(aid, by, note="", as_rule=False, agents="*", evidence=""):
    """Human confirms an assumption. With as_rule it also becomes an active team lesson (kind 'decision')."""
    r = db.one("select * from decisions where id=?", (aid,))
    if not r:
        return None
    lid = None
    if as_rule:
        from . import knowledge
        text = r["text"] + (f" (confirmed for {r['topic']})" if r["topic"] else "")
        try:
            lid = knowledge.propose(text, agents, "decision", "human", r["agent_id"], r["task_id"],
                                    status="active", by=by, kind="decision")
        except ValueError:
            lid = None
    db.x("""update decisions set status='confirmed', answer=?, evidence=?, decided=?, decided_by=?, lesson_id=?
            where id=?""", (note or None, (evidence or "")[:1000] or None, db.now(), by, lid, aid))
    return db.one("select * from decisions where id=?", (aid,))


def reject(aid, by, note="", evidence=""):
    db.x("""update decisions set status='rejected', answer=?, evidence=?, decided=?, decided_by=? where id=?""",
         (note or None, (evidence or "")[:1000] or None, db.now(), by, aid))
    return db.one("select * from decisions where id=?", (aid,))


def open_items(topic=None):
    sql = "select * from decisions where status='open'"
    args = ()
    if topic:
        sql += " and (lower(topic)=lower(?) or topic='')"
        args = (topic,)
    return db.q(sql + " order by kind desc, id", args)


def open_assumption_like(text):
    """An open (unconfirmed) assumption that says the same thing: such text must not become team knowledge."""
    n = _norm(text)
    for r in db.q("select * from decisions where kind='assumption' and status='open'"):
        t = _norm(r["text"])
        if difflib.SequenceMatcher(None, n, t).ratio() > 0.75 or (len(t) > 20 and t in n):
            return r
    return None


def _line(r):
    topic = f"[{r['topic']}] " if r["topic"] else ""
    if r["kind"] == "question":
        rec = f" (recommended: {r['recommend']})" if r["recommend"] else ""
        return f"- Q{r['id']} {topic}{r['text']}{rec}"
    return f"- A{r['id']} {topic}({r['risk']}) {r['text']}"


def delivery_text(topic=None):
    """What every handover to the human must mention."""
    rows = open_items(topic)
    if not rows:
        return ""
    qs = [_line(r) for r in rows if r["kind"] == "question"]
    asm = [_line(r) for r in rows if r["kind"] == "assumption"]
    out = []
    if asm:
        out.append("UNCONFIRMED ASSUMPTIONS (the team's own picks, not approved rules):\n" + "\n".join(asm[:15]))
    if qs:
        out.append("QUESTIONS STILL WAITING FOR THE HUMAN:\n" + "\n".join(qs))
    return "\n".join(out)


def manager_context():
    """Injected at the start of each manager turn: open items plus recent human decisions (scoped by topic)."""
    parts = []
    d = delivery_text()
    if d:
        parts.append(d)
    rec = db.q("""select * from decisions where status in ('answered','confirmed','rejected') and decided>=?
                  order by decided desc limit 8""", (db.now() - 30 * 86400,))
    if rec:
        parts.append("RECENT HUMAN DECISIONS (apply them within their topic):\n" + "\n".join(
            f"- {('Q' if r['kind'] == 'question' else 'A')}{r['id']} [{r['topic'] or 'general'}] {r['text']}"
            f" => {r['status'].upper()}{(': ' + r['answer']) if r['answer'] else ''}" for r in rec))
    if not parts:
        return ""
    text = "\n".join(parts)
    if len(text) > CONTEXT_CHARS:
        text = text[:CONTEXT_CHARS] + " …"
    return "[Decisions and assumptions]\n" + text + "\n[End]\n\n"


def search(query, limit=10):
    """Human decisions (answered questions, confirmed/rejected assumptions) matching a query. Open assumptions are
    left out on purpose: they are not knowledge."""
    words = [w for w in re.findall(r"\w+", (query or "").lower()) if len(w) > 2]
    scored = []
    for r in db.q("select * from decisions where status in ('answered','confirmed','rejected')"):
        hay = f"{r['topic']} {r['text']} {r['answer'] or ''}".lower()
        s = sum(hay.count(w) for w in words)
        if s:
            scored.append((s, r))
    scored.sort(key=lambda t: -t[0])
    return [{"id": r["id"], "topic": r["topic"], "kind": r["kind"], "text": r["text"], "status": r["status"],
             "answer": r["answer"], "decided_by": r["decided_by"]} for _, r in scored[:limit]]
