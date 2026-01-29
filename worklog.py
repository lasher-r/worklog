#!/usr/bin/env python3
import argparse
import json
import os
import sys
import uuid
from datetime import datetime, date, time, timezone
from pathlib import Path

APP = "worklog"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / APP
SESSIONS_PATH = DATA_DIR / "sessions.jsonl"

def now_local() -> datetime:
    return datetime.now().astimezone()

def ensure_storage():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not SESSIONS_PATH.exists():
        SESSIONS_PATH.write_text("", encoding="utf-8")

def load_sessions():
    ensure_storage()
    sessions = []
    with SESSIONS_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                sessions.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return sessions

def save_all_sessions(sessions):
    ensure_storage()
    with SESSIONS_PATH.open("w", encoding="utf-8") as f:
        for s in sessions:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")

def append_session(sess: dict):
    ensure_storage()
    with SESSIONS_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(sess, ensure_ascii=False) + "\n")

def find_open_session(sessions):
    for s in reversed(sessions):
        if s.get("end") is None:
            return s
    return None

def parse_iso(dt_str: str) -> datetime:
    return datetime.fromisoformat(dt_str)

def fmt_duration(seconds: int) -> str:
    if seconds < 0:
        seconds = 0
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h > 0:
        return f"{h}h {m:02d}m"
    if m > 0:
        return f"{m}m"
    return f"{s}s"

def auto_stop_if_running(sessions):
    """
    If there's a running session, stop it (end = now) and return a tuple:
    (stopped_session_dict, duration_seconds). Otherwise return (None, None).
    """
    open_sess = find_open_session(sessions)
    if not open_sess:
        return None, None

    end_dt = now_local()
    start_dt = parse_iso(open_sess["start"]).astimezone()
    open_sess["end"] = end_dt.isoformat()
    dur = int((end_dt - start_dt).total_seconds())
    return open_sess, dur

def cmd_start(args):
    sessions = load_sessions()

    stopped, dur = auto_stop_if_running(sessions)
    if stopped:
        # Persist the stop before starting a new one
        save_all_sessions(sessions)
        stopped_desc = stopped.get("desc") or "(no description)"
        print(f"Auto-stopped: {stopped_desc}  ({fmt_duration(dur)})")

    # Start a new session
    sess_id = str(uuid.uuid4())
    sess = {
        "id": sess_id,
        "start": now_local().isoformat(),
        "end": None,
        "desc": args.desc or "",
        "project": args.project or "",
        "tags": args.tags or [],
    }
    append_session(sess)
    print(f"Started: {sess['desc'] or '(no description)'}")

def cmd_stop(args):
    sessions = load_sessions()
    open_sess = find_open_session(sessions)
    if not open_sess:
        print("No running session.")
        sys.exit(1)

    end_dt = now_local()
    open_sess["end"] = end_dt.isoformat()

    # Optional overrides at stop time
    if args.desc is not None:
        open_sess["desc"] = args.desc
    if args.project is not None:
        open_sess["project"] = args.project
    if args.tags is not None:
        open_sess["tags"] = args.tags

    save_all_sessions(sessions)

    start_dt = parse_iso(open_sess["start"]).astimezone()
    dur = int((end_dt - start_dt).total_seconds())
    print(f"Stopped: {open_sess.get('desc') or '(no description)'}  ({fmt_duration(dur)})")

def cmd_status(_args):
    sessions = load_sessions()
    open_sess = find_open_session(sessions)
    if not open_sess:
        print("Idle.")
        return
    start_dt = parse_iso(open_sess["start"]).astimezone()
    dur = int((now_local() - start_dt).total_seconds())
    desc = open_sess.get("desc") or "(no description)"
    proj = open_sess.get("project") or ""
    tags = open_sess.get("tags") or []
    meta = []
    if proj:
        meta.append(f"project={proj}")
    if tags:
        meta.append("tags=" + ",".join(tags))
    meta_str = (" [" + " ".join(meta) + "]") if meta else ""
    print(f"Running: {desc}{meta_str}")
    print(f"Since:   {start_dt.strftime('%Y-%m-%d %H:%M:%S %Z')}")
    print(f"Elapsed: {fmt_duration(dur)}")

def date_range_from_args(args):
    # Default: today
    if args.from_date:
        start_d = date.fromisoformat(args.from_date)
    else:
        start_d = date.today()

    if args.to_date:
        end_d = date.fromisoformat(args.to_date)
    else:
        end_d = start_d

    if end_d < start_d:
        start_d, end_d = end_d, start_d

    return start_d, end_d

def filter_sessions_in_date_range(sessions, start_d: date, end_d: date):
    # Overlap with [start_d 00:00, end_d 23:59:59] window in local time
    tz = now_local().tzinfo
    window_start = datetime.combine(start_d, time.min).replace(tzinfo=tz)
    window_end = datetime.combine(end_d, time.max).replace(tzinfo=tz)

    out = []
    for s in sessions:
        s_start = parse_iso(s["start"]).astimezone()
        s_end = parse_iso(s["end"]).astimezone() if s.get("end") else None
        if s_end is None:
            # running session: treat as ending now for reporting/export
            s_end = now_local()

        if s_end < window_start or s_start > window_end:
            continue
        out.append((s, s_start, s_end))
    return out

def ics_escape(text: str) -> str:
    return (text or "").replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")

def dt_to_utc_z(dt: datetime) -> str:
    dt_utc = dt.astimezone(timezone.utc)
    return dt_utc.strftime("%Y%m%dT%H%M%SZ")

def make_ics(sessions_triplets, cal_name: str):
    lines = []
    lines.append("BEGIN:VCALENDAR")
    lines.append("VERSION:2.0")
    lines.append("PRODID:-//worklog//EN")
    lines.append("CALSCALE:GREGORIAN")
    lines.append(f"X-WR-CALNAME:{ics_escape(cal_name)}")

    stamp = dt_to_utc_z(now_local())

    for s, s_start, s_end in sessions_triplets:
        uid = s.get("id") or str(uuid.uuid4())
        desc = s.get("desc") or "Work"
        proj = s.get("project") or ""
        tags = s.get("tags") or []

        summary = desc
        if proj:
            summary = f"{proj}: {desc}"

        body_parts = []
        if proj:
            body_parts.append(f"Project: {proj}")
        if tags:
            body_parts.append("Tags: " + ", ".join(tags))
        body = "\n".join(body_parts)

        lines.append("BEGIN:VEVENT")
        lines.append(f"UID:{ics_escape(uid)}")
        lines.append(f"DTSTAMP:{stamp}")
        lines.append(f"DTSTART:{dt_to_utc_z(s_start)}")
        lines.append(f"DTEND:{dt_to_utc_z(s_end)}")
        lines.append(f"SUMMARY:{ics_escape(summary)}")
        if body:
            lines.append(f"DESCRIPTION:{ics_escape(body)}")
        lines.append("END:VEVENT")

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"

def cmd_export_ics(args):
    sessions = load_sessions()
    start_d, end_d = date_range_from_args(args)
    triplets = filter_sessions_in_date_range(sessions, start_d, end_d)

    if not triplets:
        print("No sessions in range.")
        return

    if args.out:
        out_path = Path(args.out).expanduser()
    else:
        label = f"{start_d.isoformat()}_{end_d.isoformat()}" if start_d != end_d else start_d.isoformat()
        out_path = Path.cwd() / f"worklog_{label}.ics"

    cal_name = args.calname or "Work Log"
    ics_text = make_ics(triplets, cal_name)
    out_path.write_text(ics_text, encoding="utf-8")

    total_seconds = 0
    for _s, s_start, s_end in triplets:
        total_seconds += int((s_end - s_start).total_seconds())

    print(f"Wrote: {out_path}")
    print(f"Sessions: {len(triplets)}  Total: {fmt_duration(total_seconds)}")

def cmd_report(args):
    sessions = load_sessions()
    start_d, end_d = date_range_from_args(args)
    triplets = filter_sessions_in_date_range(sessions, start_d, end_d)

    if not triplets:
        print("No sessions in range.")
        return

    total_seconds = 0
    for s, s_start, s_end in triplets:
        dur = int((s_end - s_start).total_seconds())
        total_seconds += dur
        desc = s.get("desc") or "(no description)"
        proj = s.get("project") or ""
        prefix = f"{proj}: " if proj else ""
        print(f"{s_start.strftime('%Y-%m-%d %H:%M')} - {s_end.strftime('%H:%M')}  {fmt_duration(dur):>8}  {prefix}{desc}")

    print(f"Total: {fmt_duration(total_seconds)}")

def build_parser():
    p = argparse.ArgumentParser(prog="worklog", description="Tiny terminal work-time logger")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_start = sub.add_parser("start", help="Start a session (auto-stops a running one)")
    p_start.add_argument("desc", nargs="?", default="", help="Description")
    p_start.add_argument("-p", "--project", default="", help="Project name")
    p_start.add_argument("-t", "--tags", nargs="*", default=[], help="Tags")
    p_start.set_defaults(func=cmd_start)

    p_stop = sub.add_parser("stop", help="Stop the running session")
    p_stop.add_argument("desc", nargs="?", default=None, help="Optional override description at stop")
    p_stop.add_argument("-p", "--project", default=None, help="Optional override project at stop")
    p_stop.add_argument("-t", "--tags", nargs="*", default=None, help="Optional override tags at stop")
    p_stop.set_defaults(func=cmd_stop)

    p_status = sub.add_parser("status", help="Show current session status")
    p_status.set_defaults(func=cmd_status)

    p_report = sub.add_parser("report", help="Print sessions in a date range (default: today)")
    p_report.add_argument("--from", dest="from_date", help="YYYY-MM-DD")
    p_report.add_argument("--to", dest="to_date", help="YYYY-MM-DD")
    p_report.set_defaults(func=cmd_report)

    p_ics = sub.add_parser("export-ics", help="Export sessions to an .ics file (default: today)")
    p_ics.add_argument("--from", dest="from_date", help="YYYY-MM-DD")
    p_ics.add_argument("--to", dest="to_date", help="YYYY-MM-DD")
    p_ics.add_argument("-o", "--out", help="Output .ics path (default: ./worklog_YYYY-MM-DD.ics)")
    p_ics.add_argument("--calname", help="Calendar name inside the ICS")
    p_ics.set_defaults(func=cmd_export_ics)

    return p

def main():
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)

if __name__ == "__main__":
    main()