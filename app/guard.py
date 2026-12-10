"""PreToolUse hook: agents may only write inside the workspace (never backups, never the SSRS share).
Allowlist-based. Exit code 2 = block, message goes back to the agent."""
import json
import os
import sys
from pathlib import Path

try:
    ev = json.load(sys.stdin)
except Exception:
    sys.exit(0)

ws = Path(os.environ.get("AGENT_WORKSPACE", "")).resolve()
backups = ws / "backups"
# other folders agents may write in (the team's working-copy folder on the share), os.pathsep-separated
extra = [Path(os.path.realpath(x)) for x in os.environ.get("AGENT_EXTRA_WRITE", "").split(os.pathsep) if x.strip()]
ti = ev.get("tool_input") or {}
target = ti.get("file_path") or ti.get("notebook_path") or ti.get("path")
if not target:
    sys.exit(0)

p = Path(target)
if not p.is_absolute():
    p = Path(ev.get("cwd") or ws) / p
p = Path(os.path.realpath(p))

def inside(child, parent):
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


if ev.get("tool_name") == "Read":
    # An agent that has no Read of its own (the manager) gets it only to look at attached screenshots.
    scope = os.environ.get("AGENT_READ_SCOPE", "")
    if scope and not inside(p, Path(os.path.realpath(scope))):
        sys.stderr.write(f"BLOCKED: in this run you may only Read the attached screenshots in {scope}. "
                         "Ask a teammate to look at anything else.")
        sys.exit(2)
    # Token saver: a whole big RDL costs tens of thousands of tokens and is then re-read on every later step.
    big = int(os.environ.get("AGENT_BIG_RDL", "40000") or 40000)
    try:
        size = p.stat().st_size
    except OSError:
        sys.exit(0)
    if p.suffix.lower() in (".rdl", ".rdlc") and size > big and not ti.get("limit"):
        sys.stderr.write(
            f"BLOCKED (token saver): {p.name} is {size // 1024} KB. Don't read whole RDL files. Use "
            "mcp__ssrs__rdl_outline (structure + line numbers), mcp__ssrs__rdl_dataset (one dataset's SQL/fields), "
            "or mcp__ssrs__rdl_find (lines containing a text), then Read with offset/limit (<= 200 lines) for the "
            "part you need. report_details also gives the full parsed summary.")
        sys.exit(2)
    sys.exit(0)


if inside(p, backups) or not (inside(p, ws) or any(inside(p, e) for e in extra)):
    where = " or ".join([str(ws)] + [str(e) for e in extra])
    sys.stderr.write(
        f"BLOCKED: you may only write inside {where} (not backups, not the rest of the SSRS share). "
        "Edit the working copy the system made for you; ask the human to approve promotion.")
    sys.exit(2)
sys.exit(0)
