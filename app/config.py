import os
import shutil
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
RUNTIME = Path(os.environ.get("SSRS_AGENTS_RUNTIME") or BASE)   # where data/ and workspace/ live (tests: a temp dir)
WORKSPACE = RUNTIME / "workspace"       # the ONLY place agents may write
WORKING = WORKSPACE / "working"         # working copies of reports
BACKUPS = WORKSPACE / "backups"         # originals backed up before promotion (agents can't write here)
DATA = RUNTIME / "data"
DB_PATH = DATA / "app.db"

from .site import S as SITE  # noqa: E402  (settings.json: servers, share, companies)

SSRS_ROOT = os.environ.get("SSRS_ROOT", SITE["ssrs_root"])
# On the share: the team's working copies (Working, the ONLY share folder agents may write), the previous version of
# every report it replaced (Replaced) and a kept copy of every new report it delivered (New). Created on first use.
AI_BACKUP = Path(os.environ.get("AI_BACKUP") or Path(SSRS_ROOT) / SITE.get("ai_backup_dir", "Reports_AI_Backup"))
AI_WORKING, AI_REPLACED, AI_NEW = AI_BACKUP / "Working", AI_BACKUP / "Replaced", AI_BACKUP / "New"
REPORT_EXTS = {".rdl", ".rdlc", ".rsd", ".rds"}

CLAUDE_BIN = shutil.which("claude") or "claude"
PYTHON = sys.executable

MAX_PARALLEL = int(os.environ.get("MAX_PARALLEL", "3"))   # concurrent claude processes
MAX_DEPTH = int(os.environ.get("MAX_DEPTH", "7"))         # auto manager<->agent hops per user message
RUN_TIMEOUT = int(os.environ.get("RUN_TIMEOUT", "900"))   # seconds per agent run

# SSRS report servers (native mode, SOAP ReportService2010). Auth = this Windows account, NTLM.
# catalog_sql = the SQL server holding that report server's ReportServer database (used for the execution log).
REPORT_SERVERS = SITE["report_servers"]
SQL_SERVERS = SITE["sql_servers"]
PUBLISH_SERVER = os.environ.get("PUBLISH_SERVER", SITE["publish_server"])   # new All Companies reports go here
WATCH_EVERY = int(os.environ.get("WATCH_EVERY", "600"))         # seconds between test-run checks

# Learning / efficiency
LIBRARY_SRC = BASE / "library"                                   # source, may contain {@KEY} site tokens
LIBRARY_LOCAL = BASE / "library_local"                           # git-ignored site files (reference reports)
LIBRARY = DATA / "library"                                       # rendered copy the agents read (tokens filled)
CONDENSE_AT = int(os.environ.get("CONDENSE_AT", "60000"))        # chat context tokens before it is condensed
KNOWLEDGE_CHARS = int(os.environ.get("KNOWLEDGE_CHARS", "9000"))  # max lesson text put into one agent's instructions
BIG_RDL = int(os.environ.get("BIG_RDL", "40000"))                # bytes: bigger .rdl files must be read in parts
RETRO_DAYS = int(os.environ.get("RETRO_DAYS", "7"))              # weekly retro: manager reviews feedback (0 = off)
TASK_MODELS = ("haiku", "sonnet", "opus")
EFFORTS = ("low", "medium", "high", "xhigh", "max")   # how hard an agent thinks (claude --effort)
AUTONOMY = os.environ.get("AUTONOMY", "autonomous").lower()      # default mode: consultative | balanced | autonomous

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8700"))

for d in (WORKSPACE, WORKING, BACKUPS, DATA, LIBRARY):
    d.mkdir(parents=True, exist_ok=True)
if not any(LIBRARY.iterdir()):          # first run; the app re-renders on every start (main.py)
    from .site import render_library
    render_library([LIBRARY_SRC, LIBRARY_LOCAL], LIBRARY)

