"""Routes agent output: parses control blocks (delegate / approval), runs sub-tasks,
feeds results back to the manager, and executes approval decisions."""
import asyncio
import json
import re
import time
import uuid

from . import chats, db, decisions, knowledge, rdl, reports, runner
from .config import MAX_DEPTH, CONDENSE_AT, TASK_MODELS

BLOCK = re.compile(r"```(delegate|approval|publish|lesson|assumption|question|decision)[ \t]*\r?\n(.*?)```", re.S)
_bg = set()


def spawn(coro):
    t = asyncio.create_task(coro)
    _bg.add(t)
    t.add_done_callback(_bg.discard)


async def dispatch(agent_id, prompt, depth=0, task_id=None, conv=None):
    """Run an agent in a conversation, store its reply there, and route any control blocks in it."""
    conv = db.resolve_conv(agent_id, conv)
    token = db.CONV.set(conv)
    try:
        return await _dispatch(agent_id, prompt, depth, task_id, conv)
    finally:
        db.CONV.reset(token)


async def _dispatch(agent_id, prompt, depth, task_id, conv):
    notes = db.take_notes(agent_id)
    if notes:
        prompt = "[Platform notes since your last turn]\n" + "\n\n".join(notes) + "\n[End of notes]\n\n" + prompt
    ag = db.one("select can_delegate from agents where id=?", (agent_id,))
    if ag and ag["can_delegate"]:
        prompt = decisions.manager_context() + prompt   # open assumptions/questions + recent human decisions
    text, err = await runner.run_agent(agent_id, prompt, task_id, conv=conv)
    if err and text == runner.STOPPED:
        return text, err       # the human pressed Stop; the chat already says so
    db.add_message(agent_id, "system" if err else "assistant", ("⚠ " + text) if err else text, task_id)
    if not err:
        await route(agent_id, text, depth, task_id=task_id)
    if (runner.session(agent_id, conv)["ctx_tokens"] or 0) > CONDENSE_AT:
        spawn(runner.condense(agent_id, conv))   # chat got big: every later turn would re-read all of it
    return text, err


def _manager_id():
    m = db.one("select id from agents where can_delegate=1 and enabled=1 order by id")
    return m["id"] if m else None


def _route_decision_block(agent, kind, data, task_id):
    items = data if isinstance(data, list) else [data]
    for it in items:
        if not isinstance(it, dict):
            continue
        if kind == "assumption":
            try:
                aid = decisions.assume(it, agent["id"], task_id)
                db.add_message(agent["id"], "system", f"📝 Assumption #{aid} recorded (unconfirmed): {it.get('text', '')}")
            except decisions.DecisionError as e:
                db.add_message(agent["id"], "system", f"Assumption not recorded: {e}")
                mid = _manager_id()
                if not agent["can_delegate"] and mid:   # its run is over: the manager must settle it, not lose it
                    db.note(mid, f"↪ {agent['name']} assumed ({it.get('risk') or 'medium'} risk): {it.get('text', '')}"
                                 f"{' (basis: ' + str(it['basis']) + ')' if it.get('basis') else ''}. "
                                 f"Not accepted as an assumption: {e}")
        elif kind == "question":
            outcome, _id, msg = decisions.ask(it, agent, task_id)
            if outcome == "escalated":   # team members never ask the human: the manager decides or asks
                mid = _manager_id()
                if mid:
                    db.note(mid, f"↪ {agent['name']} needs a decision: {it.get('text', '')}"
                                 f"{' Options: ' + ', '.join(map(str, it['options'])) if isinstance(it.get('options'), list) else ''}"
                                 f"{' Recommended: ' + str(it['recommend']) if it.get('recommend') else ''}"
                                 f" Why: {it.get('why') or it.get('basis') or '?'}. Decide it from evidence (record an "
                                 f"assumption) or ask the human with a question block.")
                db.add_message(agent["id"], "system", "Question passed to the manager.")
            elif msg:
                db.add_message(agent["id"], "system", msg)
        elif kind == "decision":
            if not agent["can_delegate"]:
                db.add_message(agent["id"], "system", "Only the manager records the human's decisions.")
                continue
            try:
                db.add_message(agent["id"], "system", "✔ " + decisions.record(it, agent["id"]))
            except decisions.DecisionError as e:
                db.add_message(agent["id"], "system", f"Decision not recorded: {e}")


async def route(agent_id, text, depth, from_task=False, task_id=None):
    agent = db.one("select * from agents where id=?", (agent_id,))
    for kind, body in BLOCK.findall(text):
        try:
            data = json.loads(body)
        except Exception as e:
            db.add_message(agent_id, "system", f"Control block ignored (invalid JSON): {e}")
            continue
        if kind in ("assumption", "question", "decision"):
            _route_decision_block(agent, kind, data, task_id)
        elif kind == "delegate":
            if not agent["can_delegate"]:
                db.add_message(agent_id, "system", "Only delegating agents (the manager) may assign tasks.")
                continue
            await _delegate(agent, data if isinstance(data, list) else [data], depth)
        elif kind == "publish":
            if not agent["can_delegate"]:
                db.add_message(agent_id, "system", "Only the manager may publish to the test folder.")
                continue
            wake = await _publish(agent, data)
            if wake:          # refused/failed, or an HTML report: the manager goes on by itself
                spawn(dispatch(agent_id, wake, depth + 1, conv=db.CONV.get()))
        elif kind == "lesson":
            for it in (data if isinstance(data, list) else [data]):
                if not agent["can_delegate"]:
                    suggest_lesson(agent, it.get("text", ""), it.get("report"), it)
                    continue
                try:
                    lid = knowledge.propose(it.get("text", ""), it.get("for") or it.get("agents") or "*",
                                            it.get("tags") or "", "retro" if it.get("retro") else "agent", agent_id,
                                            report=it.get("report"), replaces=it.get("replaces"), page=it.get("page"),
                                            section=it.get("section"), action=it.get("action"),
                                            old_text=it.get("old_text"))
                    where = f" for wiki {it.get('page')} → {it.get('section')}" if it.get("page") else ""
                    db.add_message(agent_id, "system", f"💡 Lesson #{lid} proposed{where} (waiting for a human): {it.get('text')}")
                except ValueError as e:
                    db.add_message(agent_id, "system", f"Lesson not added: {e}")
        elif kind == "approval":
            if from_task and not agent["can_delegate"] and data.get("kind") in ("report_promote", "report_live"):
                # Delegated workers don't ask the human directly: the manager raises it once testing is done.
                db.add_message(agent_id, "system", "Promotion request passed to the manager (raised after QA).")
                continue
            _approval(agent, data)


def suggest_lesson(agent, text, report=None, extra=None):
    """A worker's lesson goes to the manager, who proposes the few that are new and reusable (one voice, no copies)."""
    from . import wiki
    text = (text or "").strip()
    if len(text) < 15:
        return "Lesson not passed on: too short."
    extra = extra or {}
    near = knowledge.related(text, limit=1)
    seen = f" Similar known lesson: #{near[0]['id']} \"{near[0]['text'][:200]}\"." if near else ""
    w = wiki.near(text, 0.35)
    if w:
        seen += f" The wiki already has in {w['page']} → {w['section']}: \"{w['line'][:200]}\"."
    if extra.get("page"):
        seen += f" Suggested place: {extra['page']} → {extra.get('section') or '?'}."
    # the manager has no wiki tool: show it the section the lesson would go into, so a "replace" can copy its lines
    p = wiki.page(extra.get("page") or (w and w["page"]))
    sec = p and wiki.section(p, extra.get("section") or (w and w["section"]))
    if sec:
        seen += f"\nThat section ({p['slug']} → {sec['title']}) now says:\n{sec['body'].strip()[:1500]}\n"
    mid = _manager_id()
    if mid:
        db.note(mid, f"💡 {agent['name']} suggests a lesson{' for report ' + str(report) if report else ''}: {text}{seen} "
                     "At the end of this piece of work, propose it only if it is new and will help future reports "
                     "(give \"page\" and \"section\" of the TEAM WIKI, action \"replace\" with \"old_text\" to improve "
                     "existing wording, \"report\" if it only matters for one report).",
                conv=db.CONV.get())
    db.add_message(agent["id"], "system", "💡 Lesson passed to the manager, who decides whether it goes to the team.")
    return "passed to the manager, who decides whether it goes to the team"


def _held_key(agent_id, conv=None):
    conv = conv or db.CONV.get()
    return f"held_{agent_id}_{conv}" if conv else f"held_{agent_id}"


def held(agent_id, conv=None):
    v = db.one("select v from meta where k=?", (_held_key(agent_id, conv),))
    return json.loads(v["v"]) if v else None


def drop_held(agent_id, conv=None):
    db.x("delete from meta where k=?", (_held_key(agent_id, conv),))


async def continue_held(agent_id, by, conv=None):
    token = db.CONV.set(conv)
    try:
        items = held(agent_id)
        drop_held(agent_id)
        manager = db.one("select * from agents where id=?", (agent_id,))
        if items and manager:
            db.add_message(agent_id, "system", f"▶ {by} said continue.")
            await _delegate(manager, items, 0)
    finally:
        db.CONV.reset(token)


async def _delegate(manager, items, depth):
    if depth >= MAX_DEPTH:
        # hold the next step instead of dropping it; the human resumes it with one click (Continue button)
        db.x("insert or replace into meta values(?,?)", (_held_key(manager["id"]), json.dumps(items)))
        steps = "; ".join(str(it.get("title", "next step")) for it in items if isinstance(it, dict))
        db.add_message(manager["id"], "system",
                       f"⏸ Paused for your OK. The team has done {MAX_DEPTH} rounds of work since your last message, "
                       f"so I'm checking before going further. Next step: {steps}. "
                       "Press ▶ Continue to carry on, or reply to change direction.")
        return
    batch = uuid.uuid4().hex[:8]
    created = []
    for it in items:
        target = db.one("select * from agents where key=? and enabled=1", (str(it.get("agent", "")),))
        if not target or target["id"] == manager["id"]:
            db.add_message(manager["id"], "system", f"Delegation skipped: unknown/disabled agent '{it.get('agent')}'")
            continue
        instr = str(it.get("instructions", ""))
        # COPY-FIRST: any task touching an existing report gets a fresh working copy made by the system.
        orig = it.get("edit_report")
        if orig:
            try:
                c = reports.make_copy(orig, manager["id"])
                who = chats.requester(db.CONV.get())
                if who:
                    db.x("update report_copies set requested_by_user=? where id=?", (who["username"], c["id"]))
                instr += (f"\n\n--- SYSTEM ---\nWorking copy #{c['id']} created. EDIT ONLY: {c['working']}\n"
                          f"Original (read-only, never touch): {c['original']}\n"
                          f"When done, report back to the manager. Do NOT raise an approval yourself: the manager has "
                          f"the copy tested, publishes it to the test folder and then asks the human.")
                db.add_message(manager["id"], "system", f"📄 Copy #{c['id']} made of {c['original']} → {c['working']}")
            except reports.ReportError as e:
                db.add_message(manager["id"], "system", f"Delegation to {target['name']} blocked: {e}")
                continue
        model = str(it.get("model") or "").lower()
        model = model if model in TASK_MODELS else target["model"]
        tid = db.x("""insert into tasks(batch,depth,from_agent,to_agent,title,instructions,created,model,conv_id)
                      values(?,?,?,?,?,?,?,?,?)""",
                   (batch, depth, manager["id"], target["id"], str(it.get("title", "Task"))[:200], instr, db.now(), model, db.CONV.get()))
        created.append(tid)
        db.add_message(manager["id"], "system", f"➡ Task #{tid} assigned to {target['name']}"
                       f"{' (' + model + ')' if model != target['model'] else ''}: {it.get('title', '')}")
    for tid in created:
        spawn(_run_task(tid))


async def _run_task(tid):
    t = db.one("select * from tasks where id=?", (tid,))
    if t["status"] != "queued":      # its conversation was stopped before it began
        return
    db.CONV.set(t["conv_id"])        # (each task runs in its own asyncio task, so nothing to reset)
    db.x("update tasks set status='running' where id=?", (tid,))
    prompt = f"TASK #{tid} — {t['title']}\n\n{t['instructions']}\n\n{decisions.mode_line(for_manager=False)}"
    db.add_message(t["to_agent"], "user", prompt, tid)
    text, err = await _task_turn(t, prompt)
    if err and text == runner.STOPPED:
        return                       # stopped by the human: don't wake the manager with a half-done batch
    db.x("update tasks set status=?, result=?, finished=? where id=?",
         ("error" if err else "done", text, db.now(), tid))
    await _batch_check(t)


def recover():
    """At startup: tasks a restart cut off would look busy forever. Close them and say so where they were asked."""
    cut = db.q("select * from tasks where status in ('queued','running')")
    groups = {}
    for t in cut:
        db.x("update tasks set status='error', result='Interrupted: the server restarted.', finished=? where id=?",
             (db.now(), t["id"]))
        groups.setdefault((t["from_agent"], t["conv_id"]), []).append(f"#{t['id']} {t['title']}")
    for (mgr, conv), titles in groups.items():
        if mgr:
            db.note(mgr, f"⚠ The server restarted while the team was working on: {'; '.join(titles)}. "
                         "That work stopped. Reply \"continue\" to pick it up again.", conv=conv)
    return len(cut)


async def _task_turn(t, prompt):
    # Fresh, one-off session per task: the brief + team knowledge is all it needs, and it doesn't drag (or grow)
    # the agent's chat history. Saves most of the re-read context tokens.
    text, err = await runner.run_agent(t["to_agent"], prompt, t["id"], fresh=True, model=t.get("model"))
    if err and text == runner.STOPPED:
        db.add_message(t["to_agent"], "system", "⏹ Stopped.", t["id"])
        return text, err
    db.add_message(t["to_agent"], "system" if err else "assistant", ("⚠ " + text) if err else text, t["id"])
    if not err:
        await route(t["to_agent"], text, t["depth"] + 1, from_task=True, task_id=t["id"])
    return text, err


async def _batch_check(t):
    left = db.one("select count(*) n from tasks where batch=? and status in ('queued','running')", (t["batch"],))["n"]
    if left:
        return
    rows = db.q("""select t.*, a.name aname from tasks t join agents a on a.id=t.to_agent
                   where batch=? order by t.id""", (t["batch"],))
    parts = [f"### Task #{r['id']} — {r['title']} ({r['aname']}, {r['status']})\n{(r['result'] or '')[:6000]}" for r in rows]
    report = "Your delegated tasks have finished. Results:\n\n" + "\n\n".join(parts) + \
             "\n\nIf more work is needed, delegate again (don't stop to ask about anything you can decide or assume). " \
             "If something needs sign-off, raise an approval. When you report to the human, end with 'Assumptions I " \
             "made' and 'Still open' (see the decisions list at the top of this turn)."
    mgr = t["from_agent"]
    db.add_message(mgr, "system", f"✅ Batch finished ({len(rows)} task(s)) — reporting to manager")
    spawn(dispatch(mgr, report, t["depth"] + 1, conv=t["conv_id"]))


_LOOK = ("The HTML report is in test and passed the platform's checks (see the platform note). The human does NOT have the "
         "link from you yet. Now have the designer look at the page with preview_page (give the publication_id, both files and "
         "the test parameters), fix every ⚠ and anything unclear, empty or crowded, make sure it shows three different kinds of "
         "chart (library/HTML_REPORTS.md, \"Blocks\"), and then publish once more with the "
         "publication_id, \"file\" and \"page\". Tell the human in one sentence that the design is being polished.")
_HAND_OVER = ("The polished HTML report is in test and passed the platform's checks (see the platform note). Give the human the "
              "link now: what the page answers, in one or two sentences, then the assumptions and what is still open. "
              "Do NOT raise a go-live approval yet: wait until the human has tried the page and says it is fine.")
_REFUSED = ("The publish was refused (see the platform note just above). Read the reason, then fix it: have the team "
            "change the file, correct the title/number/folder/server, or ask the human if only they can decide.")
_FAILED = ("The automatic test run failed (see the platform note just above). Read the error, have the team fix the "
           "workspace file, and publish it again with the publication_id.")
_REPAIR = "The HTML report did not pass the platform's checks (see the platform note). Have the team fix it and publish again."


async def _publish(agent, d):
    """Returns the manager's next instruction for an HTML report; None for a classic one (the human tests the link)."""
    from . import publish
    upd = d.get("publication_id")
    try:
        if upd:   # replace the TEST copy of an existing publication with a fixed file
            r = await asyncio.to_thread(publish.update_test, int(upd), d.get("file", ""), None, d.get("page"))
        else:
            r = await asyncio.to_thread(publish.publish_test, d.get("file", ""), d.get("title"), d.get("final_folder"),
                                        d.get("replaces"), agent["id"], d.get("server"), d.get("page"),
                                        d.get("number"), bool(d.get("export_only")))
    except publish.NumberTaken as e:
        return _share_number_approval(agent, e)
    except Exception as e:
        db.note(agent["id"], f"❌ Publish to test folder refused/failed: {e}")
        return _REFUSED
    pid = r["publication_id"]
    # automatic test run of the test copy, BEFORE the human gets the link
    try:
        results = await asyncio.to_thread(publish.smoke, pid, d.get("test_params"))
    except Exception as e:
        results = [{"params": {}, "ok": False, "detail": f"test run could not start: {e}", "secs": 0}]
    tested, good = publish.smoke_text(results), all(x["ok"] for x in results)
    html = bool((publish.get(pid) or {}).get("page_file"))
    if html and good:       # HTML report: also open the page in a real browser
        try:
            page = await asyncio.to_thread(publish.check_page, pid, results[0]["params"])
            tested, good = f"{tested}\n{publish.page_text(page)}", page["ok"]
        except Exception as e:
            tested, good = f"{tested}\n❌ The page check could not start: {e}", False
    w = ("\n⚠ " + "\n⚠ ".join(r["warnings"])) if r["warnings"] else ""
    page_key = '"page": "...page.json", ' if html else ""
    if not good:
        db.note(agent["id"], f"🔧 Publication #{pid}: the automatic test run on the report server FAILED, so the "
                             f"human has NOT been given the link yet.\n{tested}\n"
                             f"Have the team fix the workspace file, then send a publish block with "
                             f'{{"publication_id": {pid}, "file": "...", {page_key}"test_params": [...]}} to replace the test copy '
                             f"(it is re-tested automatically). If a parameter value was missing, pass test_params.{w}")
        return _REPAIR if html else _FAILED
    db.note(agent["id"], f"🚀 Publication #{pid} {'was updated' if upd else 'is on the test server'}: {r['test_path']}\n"
                         f"Test link: {r['test_link']}\n"
                         f"Automatic test run passed:\n{tested}\n"
                         + (f"Number reserved: {r['number']} → final name {r['final_name']} in {r['final_folder']}\n"
                            if r.get("number") else "")
                         + (f"Next: {r['next']}" if r.get("next") else "Next: the human re-tests the same link.") + w
                         + _open_list(d.get("title") or (publish.get(pid) or {}).get("title")))
    return (_LOOK if publish.first_look(pid) else _HAND_OVER) if html else None


def _share_number_approval(agent, e):
    """Number clash on a human-chosen number: refuse, and give the HUMAN (only) a button to allow the share.
    Agents never raise or decide this approval; approving records the exception in numbering.number_shares."""
    from . import numbering
    key = numbering.title_key(e.title)
    same = [a for a in db.q("select id, status, data from approvals where kind='share_number' and status in ('pending','denied')")
            if json.loads(a["data"] or "{}").get("number") == e.number and json.loads(a["data"] or "{}").get("key") == key]
    pending = next((a for a in same if a["status"] == "pending"), None)
    denied = next((a for a in same if a["status"] == "denied"), None)
    if pending:
        db.note(agent["id"], f"❌ Publish to test folder refused: {e}\nApproval #{pending['id']} (share the number) is already "
                             f"waiting for the human. Do not publish again until it is decided.")
        return None
    if denied:
        db.note(agent["id"], f"❌ Publish to test folder refused: {e}\nThe human already DENIED sharing number {e.number} "
                             f"(approval #{denied['id']}). Ask the human for another number.")
        return None
    used = "\n".join(f"- {u.split(':', 1)[1]}" for u in e.used_by[:10])
    summary = (f"Number **{e.number}** is already used by different report(s):\n{used}\n\n"
               f"The team wants to publish **{e.number}_{e.title}** with the same number. Normally only versions of the same "
               f"report (other companies) may share a number.\n\nApprove to allow this one report to share {e.number}. "
               f"The existing reports are not touched. Deny to keep the number unique (the team then asks you for another).")
    aid = db.x("insert into approvals(agent_id,kind,title,summary,data,created,conv_id) values(?,?,?,?,?,?,?)",
               (agent["id"], "share_number", f"Share number {e.number} with '{e.title}'"[:200], summary,
                json.dumps({"number": e.number, "title": e.title, "key": key}), db.now(), db.CONV.get()))
    db.note(agent["id"], f"❌ Publish to test folder refused: {e}\nApproval #{aid} was raised so the human can allow this report "
                         f"to share number {e.number} (only a human can). Do not publish again until they decide; if approved, "
                         f"you are told and send the same publish block again. If they give another number, use it.")
    db.add_message(agent["id"], "system", f"🔔 Approval #{aid} raised: share number {e.number} with '{e.title}'", notify=True)
    return None


def _open_list(topic):
    t = decisions.delivery_text(topic, mark=True)
    return ("\n\nTell the human together with the link (plain English):\n" + t) if t else ""


def _live_approval(agent, d):
    from . import publish
    pid = d.get("publication_id")
    p = publish.get(pid) if pid else None
    if not p or p["status"] != "testing":
        db.add_message(agent["id"], "system", "Approval not raised: report_live needs a publication_id that is in test.")
        return
    if db.one("select id from approvals where kind='report_live' and status='pending' and data like ?",
              (f'%"publication_id": {int(pid)},%',)):
        db.add_message(agent["id"], "system", f"Approval not raised: one is already waiting for publication #{pid}.")
        return
    folder = d.get("final_folder") or p["final_folder"]
    if not p["replaces"] and not folder:
        db.add_message(agent["id"], "system", "Approval not raised: it needs final_folder. Pick the best fit (scout's list_report_folders), record "
                       "it as an assumption and raise the approval with it; the human sees the folder before approving.")
        return
    tested = (f"🧪 Test link run {p['runs']}× by {p['users'] or '?'}, {p['errors']} error(s), last {p['last_run']}."
              if p["runs"] else "⚠ The test link has NOT been run yet (as of the last check).")
    where = (f"REPLACES the live report {p['replaces']} (live version backed up first)." if p["replaces"]
             else f"Moves {p['test_path']} → {folder}/" + (p["name"] or "<number assigned on approval>_" + p["title"]))
    summary = f"{tested}\n{where}\nTest link: {publish.link(p)}\n\n{d.get('summary', '')}"
    open_ = decisions.delivery_text(p["title"])
    if open_:
        summary += ("\n\n⚠ Approving go-live does NOT confirm these (confirm or correct them above):\n" + open_)
    data = json.dumps({"publication_id": int(pid), "final_folder": folder, "_": 0})
    aid = db.x("insert into approvals(agent_id,kind,title,summary,data,created,conv_id) values(?,?,?,?,?,?,?)",
               (agent["id"], "report_live", str(d.get("title", f"Go live: {p['title']}"))[:200], summary, data, db.now(), db.CONV.get()))
    db.add_message(agent["id"], "system", f"🔔 Approval #{aid} raised: go live with publication #{pid}")


def _prompt_change_approval(agent, d):
    """Manager proposes adding a standing instruction to one agent (usually from the weekly retro)."""
    if not agent["can_delegate"]:
        db.add_message(agent["id"], "system", "Only the manager may propose instruction changes.")
        return
    target = db.one("select * from agents where key=?", (str(d.get("agent", "")),))
    add = str(d.get("append", "")).strip()
    if not target or len(add) < 20:
        db.add_message(agent["id"], "system", "prompt_change needs 'agent' (a team key) and 'append' (the new instruction).")
        return
    if len(add) > 1500:
        db.add_message(agent["id"], "system", "prompt_change refused: keep 'append' under 1500 characters.")
        return
    summary = (f"Add to {target['name']}'s instructions:\n\n{add}\n\nWhy: {d.get('summary', '')}")
    aid = db.x("insert into approvals(agent_id,kind,title,summary,data,created,conv_id) values(?,?,?,?,?,?,?)",
               (agent["id"], "prompt_change", str(d.get("title", f"Instruction change for {target['name']}"))[:200],
                summary, json.dumps({"agent": target["key"], "append": add}), db.now(), db.CONV.get()))
    db.add_message(agent["id"], "system", f"🔔 Approval #{aid} raised: instruction change for {target['name']}")


def _approval(agent, d):
    kind = d.get("kind", "general")
    if kind == "share_number":
        db.add_message(agent["id"], "system", "Approval not raised: the system raises share_number itself when a publish "
                       "is refused for a used number; only the human decides it.")
        return
    if kind == "report_live":
        return _live_approval(agent, d)
    if kind == "prompt_change":
        return _prompt_change_approval(agent, d)
    copy_id = d.get("copy_id")
    if kind == "report_promote":
        c = reports.get(copy_id) if copy_id else None
        if not c:
            db.add_message(agent["id"], "system", "Approval ignored: report_promote needs a valid copy_id.")
            return
        try:
            reports.check_promotable(c)
        except reports.ReportError as e:
            db.add_message(agent["id"], "system", f"Approval not raised: {e}")
            return
        dup = db.one("select id from approvals where copy_id=? and status='pending'", (copy_id,))
        if dup:
            db.add_message(agent["id"], "system",
                           f"Approval not raised: approval #{dup['id']} for copy #{copy_id} is already waiting.")
            return
    summary = str(d.get("summary", ""))
    if kind == "report_promote":
        # automatic validation: tell the human if the copy introduces issues the original didn't have
        try:
            cmp = rdl.compare(c["original"], c["working"])
            new_err = [i for i in cmp.get("new_issues", []) if i["level"] == "error"]
            if new_err:
                summary = (f"⚠ VALIDATOR: this copy introduces {len(new_err)} new error(s):\n" +
                           "\n".join(f"- {i['msg']}" for i in new_err[:10]) + "\n\n" + summary)
            else:
                summary = "✔ Validator: no new errors introduced vs the original.\n\n" + summary
        except Exception as e:
            summary = f"⚠ Validator could not run: {e}\n\n" + summary
    aid = db.x("insert into approvals(agent_id,kind,title,summary,copy_id,created,conv_id) values(?,?,?,?,?,?,?)",
               (agent["id"], kind, str(d.get("title", "Approval needed"))[:200], summary, copy_id, db.now(), db.CONV.get()))
    db.add_message(agent["id"], "system", f"🔔 Approval #{aid} raised: {d.get('title', '')}")


async def decide(approval_id, approve, note="", by=None):
    a = db.one("select * from approvals where id=?", (approval_id,))
    if not a or a["status"] != "pending":
        return "Already decided or not found."
    result = ""
    if approve and a["kind"] == "report_promote":
        try:
            backup = reports.promote(a["copy_id"])
            result = f"Promoted copy #{a['copy_id']} over the original. Backup of original: {backup}"
        except reports.ReportError as e:
            db.add_message(a["agent_id"], "system", f"Promotion failed: {e}", conv=a["conv_id"], notify=True)
            return f"Promotion failed: {e}"
    elif not approve and a["kind"] == "report_promote":
        reports.discard(a["copy_id"])
        result = "Working copy discarded; original untouched."
    elif a["kind"] == "prompt_change" and approve:
        d = json.loads(a["data"] or "{}")
        t = db.one("select * from agents where key=?", (d.get("agent"),))
        if t:
            stamp = time.strftime("%Y-%m-%d")
            db.x("update agents set system_prompt=? where id=?",
                 (t["system_prompt"].rstrip() + f"\n\n# Added {stamp} (approval #{approval_id})\n" + d["append"] + "\n",
                  t["id"]))
            result = f"{t['name']}'s instructions updated."
    elif a["kind"] == "share_number":
        d = json.loads(a["data"] or "{}")
        if approve:
            from . import numbering
            numbering.allow_share(d["number"], d["title"], approval_id, by)
            result = (f"Number {d['number']} may now be shared by '{d['title']}'. Send the same publish block again "
                      f"(same number and title).")
        else:
            result = f"Number {d['number']} stays unique: ask the human for another number."
    elif a["kind"] == "report_live":
        from . import publish
        d = json.loads(a["data"] or "{}")
        if approve:
            try:
                result = await asyncio.to_thread(publish.go_live, d["publication_id"], d.get("final_folder"), by)
            except Exception as e:
                db.add_message(a["agent_id"], "system", f"Go-live failed: {e}", conv=a["conv_id"], notify=True)
                return f"Go-live failed: {e}"
        else:
            result = "Nothing changed on the server; the test copy stays in the test folder."
        db.x("""update approvals set status='superseded', decided=?, decided_by=?, note='Closed: another approval decided it.'
                where kind='report_live' and status='pending' and id<>? and data like ?""",
             (db.now(), by, approval_id, f'%"publication_id": {d["publication_id"]},%'))
    db.x("update approvals set status=?, note=?, decided=?, decided_by=? where id=?",
         ("approved" if approve else "denied", note, db.now(), by, approval_id))
    if a["copy_id"]:  # any other pending request for the same copy is now moot
        db.x("""update approvals set status='superseded', decided=?, decided_by=?,
                note='Closed automatically: approval #' || ? || ' already decided this copy.'
                where copy_id=? and status='pending'""", (db.now(), by, approval_id, a["copy_id"]))
    msg = (f"Approval #{approval_id} '{a['title']}' was {'APPROVED' if approve else 'DENIED'} by {by or 'the human'}."
           f"{(' ' + result) if result else ''}{(' Human note: ' + note) if note else ''}")
    db.add_message(a["agent_id"], "system", msg, conv=a["conv_id"], notify=True)
    hint = ("\n(If the human's note contains a rule or correction that applies beyond this one item, propose it as a "
            "lesson so the whole team keeps it.)" if note else "")
    spawn(dispatch(a["agent_id"], msg + hint, 0, conv=a["conv_id"]))
    return msg


def rate_task(tid, rating, note, by):
    """Human 👍/👎 on a finished task. A 👎 with a note becomes a proposed lesson draft for that agent."""
    t = db.one("select t.*, a.key akey, a.name aname from tasks t join agents a on a.id=t.to_agent where t.id=?", (tid,))
    if not t:
        return None
    db.x("update tasks set rating=?, rating_note=?, rated_by=? where id=?", (rating, note, by, tid))
    lid = None
    if rating < 0 and note and len(note.strip()) >= 15:
        try:
            lid = knowledge.propose(f"{note.strip()} (feedback on task #{tid})", t["akey"], "feedback", "human",
                                    t["to_agent"], tid, by=by)
        except ValueError:
            pass
    if t["from_agent"]:
        db.note(t["from_agent"], f"{'👍' if rating > 0 else '👎'} {by} rated task #{tid} ({t['aname']}: {t['title']})"
                                 f"{': ' + note if note else ''}", conv=t["conv_id"])
    return lid


RETRO_PROMPT = """WEEKLY RETRO (automatic). Below is this week's feedback and cost data. Your job: make the team better
and cheaper next week. Do NOT delegate work and do NOT redo tasks. Output only:
1. A short summary for the human (what went well, what went wrong, the biggest token sinks).
2. Up to 5 ```lesson``` blocks: concrete reusable rules learned from the 👎 notes, denials, failures and repeated
   questions, each {"text": "...", "page": "<wiki page>", "section": "...", "action": "add", "retro": true}.
   Skip anything the wiki already says (the whole wiki is at the end of the digest). Tidy the wiki too: where a section repeats
   itself or holds outdated wording, propose ONE "replace" lesson with the merged wording ("old_text" = the exact
   lines it replaces). For an oversized page or stale section listed below, say what you'd split or remove.
3. At most 2 ```approval``` blocks of kind "prompt_change" ({"kind":"prompt_change","agent":"designer","title":"...",
   "append":"the new standing instruction","summary":"why, with task numbers"}) only when a lesson isn't enough
   (a workflow change). The human approves everything.

"""


async def run_retro(by="schedule"):
    digest = knowledge.retro_digest()
    if not digest:
        return "Nothing to review this week."
    mgr = db.one("select id from agents where can_delegate=1 and enabled=1 order by id")
    if not mgr:
        return "No manager agent."
    db.x("insert or replace into meta values('last_retro', ?)", (str(db.now()),))
    db.add_message(mgr["id"], "system", f"🔁 Weekly retro started ({by}).", conv=db.team_conv(mgr["id"]))
    from . import wiki
    digest += "\n\n" + wiki.full_text()            # the manager has no wiki tool: it tidies what it is shown
    spawn(dispatch(mgr["id"], RETRO_PROMPT + digest, MAX_DEPTH, conv=db.team_conv(mgr["id"])))   # depth = MAX: it can't start delegations
    return "Retro started: Marcus will post a summary, proposed lessons and instruction changes."
