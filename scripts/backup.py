#!/usr/bin/env python3
"""Back up the server's plans, feedback and check-ins from Railway to this computer, and put a backup back.

    python3 scripts/backup.py                                  save a backup
    python3 scripts/backup.py restore FILE [--rebind-account]  add the file's rows the database does not have

Run it in the clone that is linked to your Railway project. It needs `HISTORY_SEARCH=on`, Python 3.10 or newer and
the Railway CLI. It runs the server's own export and import (launch.py --export-plans, --import-plans) over
`railway ssh`, in the packed form: compressed, in short lines with a checksum, so a copy that lost something on the
way is refused, never kept (ext/export_file.py). A backup is checked as the import would check it before it is saved.

The file is what deploy.sh saves before a deploy: one JSON line, mode 600, plans-<UTC time>.json in
~/.local/state/coach-mcp/exports (DEPLOY_EXPORT_DIR or --dir changes the folder; never one inside this clone). It holds
health numbers: it is never printed, only counted. It asks the service this clone is linked to; --service or
DEPLOY_SERVICE names another one. The first line it prints names the project and the service it asks.
For the restore drill, BACKUP_DATABASE_URL points both commands at another database than the
server's own (docs/maintenance.md#restore-drill-about-45-minutes); its address goes to the server on stdin, never on a
command line.

Exit code 0: saved, or restored. 1: not, with the reason. 2: usage.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys

if sys.version_info[:2] < (3, 10):  # before the server's modules: they do not import on an older Python
    sys.exit(f"backup.py needs Python 3.10 or newer; this is Python {sys.version_info[0]}.{sys.version_info[1]}")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "ext"))

import export_file  # noqa: E402
import plan_export  # noqa: E402

LAUNCH = "/opt/garmin-ext/launch.py"
TIMEOUT_S = 600
# The server's own messages: fixed texts and counts, never a value (plan_export.py). Nothing else it or the
# terminal prints is repeated: a terminal may echo the file itself.
_MESSAGE = re.compile(r"(plans (export|import|file):|import:|usage: launch\.py) ?.{0,400}", re.ASCII)
_LINK_VARS = ("RAILWAY_TOKEN", "RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT_ID", "RAILWAY_SERVICE_ID")


class Stop(Exception):
    """Why it stops, in words for the owner."""


class Unclear(Stop):
    """The server's answer is missing: a restore may have been done all the same."""


def _name(value):
    return "".join(ch for ch in value if ch.isprintable()) if isinstance(value, str) else ""


class Target:
    """The service it asks: `service` named by `how` (--service, DEPLOY_SERVICE), or, when that is empty, the one the
    Railway CLI takes from its folder links. The names are for the owner to check; a failure to read them stops
    nothing."""

    def __init__(self, service, how):
        self.service, self.how = service, how
        self.folder, link = self._link()
        try:
            done = subprocess.run(["railway", "status", "--json"], capture_output=True, timeout=60)
            project = json.loads(done.stdout)
            nodes = [edge["node"] for edge in project["services"]["edges"]]
            self.project = _name(project["name"])
            names = {node["id"]: _name(node["name"]) for node in nodes}
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            self.project, names = "", {}
        self.names = sorted(names.values())
        self.linked = bool(link.get("service"))
        self.known = service in names or _name(service) in self.names  # by its id or its name
        self.name = names.get(service or link.get("service")) or _name(service)

    @staticmethod
    def _link():
        """(folder, link) the CLI uses here: the closest folder with a link, as deploy.sh reads it (read_link)."""
        env = {"staging": "-staging", "dev": "-dev", "develop": "-dev"}.get(
            os.environ.get("RAILWAY_ENV", "").lower(), ""
        )
        try:
            with open(os.path.expanduser(f"~/.railway/config{env}.json"), encoding="utf-8") as f:
                links = json.load(f).get("projects") or {}
            folder = os.path.realpath(ROOT)
            while not links.get(folder) and os.path.dirname(folder) != folder:
                folder = os.path.dirname(folder)
            link = links.get(folder)
        except (OSError, ValueError, AttributeError):
            link = None
        return (folder, link) if isinstance(link, dict) else ("", {})

    def show(self):
        how = "this clone's link"
        if self.service:
            how = f"named by {self.how}"
        elif not self.folder:
            how = "this clone has no link"
        elif self.folder != os.path.realpath(ROOT):
            how = f"the link of {self.folder}: this clone has none"
        project, name = (f'"{n}"' if n else "not read" for n in (self.project, self.name))
        print(f"Railway project {project}, service {name} ({how})", flush=True)

    def no_answer(self):
        if not self.folder:
            why = "this clone is linked to no Railway project: run `railway link` in it and pick the app's service"
        elif self.service and self.names and not self.known:
            why = f'the project has no service "{self.name}", named by {self.how}: it has {", ".join(self.names)}'
        elif self.service:
            why = f'is "{self.name}", named by {self.how}, the app\'s service? `railway status` shows the project'
        elif not self.linked:
            why = "this clone is linked to a project, but to no service: add --service <the app's service>"
        else:
            name = f' "{self.name}"' if self.name else ""
            why = f"it asked the service{name} this clone is linked to: when that is not the app, add --service <name>"
        return f"railway ssh gave no answer of the server ({why})"


def server(service, *args, text=None):
    """launch.py ARGS on the running server over `railway ssh`, `text` on its stdin: (stdout, its messages)."""
    remote, text = ["python", LAUNCH, *args], text or ""
    url = os.environ.get("BACKUP_DATABASE_URL")
    if url is not None:
        if not url.strip():  # a drill whose address was not found must not reach the live database
            raise Stop("BACKUP_DATABASE_URL is set but empty: unset it to use the server's own database")
        remote.append("--database-url-stdin")
        text = url.strip() + "\n" + text
    try:
        done = subprocess.run(
            ["railway", "ssh", *(["--service", service] if service else []), "--", *remote],
            input=text.encode("ascii"),
            env={k: v for k, v in os.environ.items() if k != "BACKUP_DATABASE_URL"},
            capture_output=True,
            timeout=TIMEOUT_S,
        )
    except FileNotFoundError:
        raise Stop("the Railway CLI is not installed (docs/deploy-railway.md)") from None
    except subprocess.TimeoutExpired:
        raise Unclear(f"the server did not finish in {TIMEOUT_S // 60} minutes") from None
    out = done.stdout.decode("utf-8", "replace").replace("\r", "")
    both = out + "\n" + done.stderr.decode("utf-8", "replace").replace("\r", "")
    return out, [line.strip() for line in both.split("\n") if _MESSAGE.fullmatch(line.strip())]


def said(messages, otherwise):
    return messages[-1] if messages else otherwise


def fetch(target):
    """The server's export, whole, as its document."""
    out, messages = server(target.service, "--export-plans", "-", "--packed")
    text = export_file.unpack(out)
    if text is not None:
        return json.loads(text)
    if not any(m.startswith("usage: launch.py") for m in messages):
        raise Stop(said(messages, target.no_answer()))
    print("The server is older than 1.4.5: this backup has no check-ins.")
    out, messages = server(target.service, "--export-plans", "-")
    found = [doc for doc in map(export_file._json_line, out.split("\n")) if doc is not None]
    if len(found) != 1:
        raise Stop(said(messages, target.no_answer()))
    return found[0]


def private_folder(path):
    """The folder, made with mode 700 when it is new; never inside this clone, where git could commit the file."""
    path = os.path.realpath(os.path.expanduser(path))
    if os.path.commonpath([path, os.path.realpath(ROOT)]) == os.path.realpath(ROOT):
        raise Stop("the backup folder is inside this clone, where git could commit the file: choose another")
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
    except OSError as exc:
        raise Stop(f"cannot create the backup folder ({type(exc).__name__})") from None
    return path


def save(service, how, folder):
    folder = private_folder(folder)
    target = Target(service, how)
    target.show()
    doc = fetch(target)
    try:
        plan_export.check_document(doc)
    except plan_export.ImportRefused as exc:
        raise Stop(
            f"the server's export would not import with this clone's version, so it is not saved: {exc}"
        ) from None
    path = os.path.join(folder, f"plans-{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}.json")
    part = path + ".part"  # its final name comes last, so a file with that name is whole
    try:
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.rename(part, path)
        except BaseException:  # Ctrl-C too
            os.unlink(part)
            raise
    except OSError as exc:
        raise Stop(f"cannot write the backup ({type(exc).__name__})") from None
    counts = ", ".join(f"{t} {len(doc[t])}" for t in plan_export.COLUMNS if t in doc)
    print(f"Saved: {counts}\n  to {path}")
    if not any(doc.get(table) for table in plan_export.COLUMNS):
        print("This backup holds no plans, no feedback and no check-ins. Is that the right project and service?")


def restore(service, how, path, rebind):
    try:
        doc = export_file._read(os.path.expanduser(path), None)
    except export_file._FileProblem as exc:
        raise Stop(f"cannot read the file ({exc})") from None
    plan_export.check_document(doc)
    text = export_file.pack(json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n")
    flags = ["--rebind-account"] if rebind else []
    target = Target(service, how)
    target.show()
    _out, messages = server(service, "--import-plans", "-", *flags, text=text)
    if not messages:
        raise Unclear(target.no_answer())
    last = messages[-1]
    if last.startswith("plans import: failed"):  # the connection can break after the database took the rows
        raise Unclear(last)
    if not last.startswith("plans import: added"):
        if last == "plans file: not JSON":
            last += " (a server older than 1.4.5 cannot read the packed form: deploy 1.4.5 or later first)"
        raise Stop(last)
    print(last)


def main(argv=None):
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    state = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    folder = os.environ.get("DEPLOY_EXPORT_DIR") or f"{state}/coach-mcp/exports"
    parser.add_argument("--dir", default=folder, help="the folder to keep a backup in")
    parser.add_argument("--service", help="the app's service (default: the linked one)")
    sub = parser.add_subparsers(dest="command")
    one = sub.add_parser("save", help="save a backup (the default)")
    one.add_argument("--dir", default=argparse.SUPPRESS, help="the folder to keep it in")
    two = sub.add_parser("restore", help="add a backup's rows the database does not have")
    two.add_argument("file")
    two.add_argument("--rebind-account", action="store_true", help="docs/maintenance.md says when")
    args = parser.parse_args(argv)
    how = "--service" if args.service else "DEPLOY_SERVICE"
    service = args.service or os.environ.get("DEPLOY_SERVICE") or ""  # empty: the service this clone is linked to
    try:
        if service.startswith("-"):
            raise Stop("that is not a service name")
        for name in _LINK_VARS:
            if os.environ.get(name):
                raise Stop(f"{name} is set, so the Railway CLI ignores this folder's link: unset it")
        os.chdir(ROOT)  # the link of this clone, wherever the command was started (a schedule starts it in /)
        if args.command == "restore":
            restore(service, how, os.path.join(CALLED_FROM, os.path.expanduser(args.file)), args.rebind_account)
        else:
            save(service, how, os.path.join(CALLED_FROM, os.path.expanduser(args.dir)))
        return 0
    except (Stop, plan_export.ImportRefused, KeyboardInterrupt) as exc:
        exc = Unclear("interrupted") if isinstance(exc, KeyboardInterrupt) else exc
        end = "Nothing was saved."
        if args.command == "restore":
            end = "Nothing was restored."
            if isinstance(exc, Unclear):
                end = "It is not known whether the rows were restored: run it again, it adds nothing twice."
        print(f"backup: {exc}. {end}", file=sys.stderr)
        return 1


CALLED_FROM = os.getcwd()

if __name__ == "__main__":
    sys.exit(main())
