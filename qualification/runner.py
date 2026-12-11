"""Execute and retain comparable live production qualification campaigns."""
import argparse
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import time

from qualification.audit import audit_run, require, resume_snapshot, verify_resume
from qualification.faults import remote_outage
from qualification.spec import ROOT, HERE, MANIFEST, load_suite
from qualification.timeline import event_for, measure, verify_failover
from rendering.references import digest, file_digest, read, save

OUTPUT = ROOT / "data" / "qualification"
CRASH_EXIT = 75


def utc():
    return datetime.now(timezone.utc).isoformat()


def campaign_path(name):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise ValueError("Campaign name must be a simple directory name")
    return OUTPUT / name


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def source_identity(managed):
    assets = {str(path.relative_to(HERE)): file_digest(path)
              for path in sorted((HERE / "fixtures").iterdir()) if path.is_file()}
    return {"revision": git("rev-parse", "HEAD").decode().strip(),
            "tracked_diff_sha256": hashlib.sha256(git("diff", "--binary", "HEAD")).hexdigest(),
            "suite_sha256": digest([file_digest(MANIFEST), assets]),
            "settings_sha256": file_digest(ROOT / "settings.json"),
            "environment_sha256": digest({k: v for k, v in os.environ.items() if k.startswith("MINIMAX_")}),
            "managed": managed, "python": platform.python_version(),
            "platform": platform.platform()}


def prepare_campaign(name, managed):
    root = campaign_path(name)
    root.mkdir(parents=True, exist_ok=True)
    source = source_identity(managed)
    manifest = root / "campaign.json"
    if manifest.exists():
        require(read(manifest)["source"] == source,
                "Campaign source/configuration changed; start a new campaign")
    else:
        save(manifest, {"version": 1, "created_at": utc(), "source": source})
    return root, source


def run_process(command, directory, phase, events):
    log = directory / f"invocation_{phase}.log"
    timeline = directory / "timeline.jsonl"
    with log.open("w", encoding="utf-8") as out, timeline.open("a", encoding="utf-8") as trace:
        child = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                 errors="replace", bufsize=1)
        try:
            for line in child.stdout:
                out.write(line)
                out.flush()
                print(line, end="", flush=True)
                event = event_for(line, phase, time.monotonic())
                if event:
                    events.append(event)
                    trace.write(json.dumps(event) + "\n")
                    trace.flush()
            return child.wait()
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            child.stdout.close()


def next_attempt(root, case, mode):
    attempts = root / "attempts"
    attempts.mkdir(exist_ok=True)
    number = max((int(p.name.split("-", 1)[0]) for p in attempts.iterdir()
                  if p.is_dir() and p.name.split("-", 1)[0].isdigit()), default=0) + 1
    path = attempts / f"{number:04d}-{case['id']}-{mode}"
    path.mkdir()
    return path


def single_run(directory):
    roots = [p for p in (directory / "runs").iterdir() if p.is_dir() and (p / "inputs.json").is_file()]
    require(len(roots) == 1, "Expected exactly one fresh production run")
    return roots[0]


def upstream_url(settings):
    config = settings.get("ai_runtime", {})
    host = (os.environ.get("MINIMAX_LLM_HOST_URL") or os.environ.get("MINIMAX_LM_STUDIO_URL")
            or settings["llm"]["defaults"]["host_url"])
    return config.get("remote_url") or host.rstrip("/") + "/v1/chat/completions"


def attempt(root, source, case, mode, settings, fault_request):
    directory = next_attempt(root, case, mode)
    report = {"version": 1, "case": case["id"], "mode": mode, "source": source,
              "started_at": utc(), "status": "running", "exit_codes": [],
              "review": case["review"], "errors": []}
    save(directory / "report.json", report)
    start = time.monotonic()
    events = []
    proxy = []
    command = [sys.executable, "-u", "-m", "qualification.worker", "--case", case["id"],
               "--runs", str(directory / "runs")]
    if source["managed"]:
        command.append("--managed")
    try:
        if mode == "failover":
            require(source["managed"] and settings.get("ai_runtime", {}).get("provider", "remote") == "remote",
                    "Failover qualification requires managed remote provider")
            require(2 <= fault_request < 4 + 2 * case["count"], "Fault request must leave room for recovery")
        context = remote_outage(upstream_url(settings), fault_request) if mode == "failover" else nullcontext((None, []))
        with context as (proxy_url, proxy):
            first = list(command)
            if proxy_url:
                first.extend(["--remote-override", proxy_url])
            if mode == "resume":
                first.extend(["--crash-after", "1"])
            report["exit_codes"].append(run_process(first, directory, 1, events))
        report["run_dir"] = str(single_run(directory).relative_to(directory))
        production = directory / report["run_dir"]
        if mode == "resume":
            require(report["exit_codes"] == [CRASH_EXIT]
                    and any(e["event"] == "intentional_crash" for e in events),
                    "Expected intentional process loss at durable checkpoint")
            before = resume_snapshot(production)
            save(directory / "resume.before.json", before)
            report["exit_codes"].append(run_process(command + ["--resume", str(production)], directory, 2, events))
            require(report["exit_codes"][-1] == 0, "Resumed production failed")
            report["resume"] = verify_resume(production, before, events)
        else:
            require(report["exit_codes"] == [0], "Production process exited unsuccessfully")
        report["audit"] = audit_run(production, case)
        report["runtime"] = measure(events)
        require(report["runtime"]["tracebacks"] == 0, "Unhandled traceback in production output")
        if mode == "failover":
            report["failover"] = verify_failover(events, proxy)
        if mode == "normal" and case["id"] == "Q5":
            require(report["runtime"]["overlaps"], "No concurrent direction/render collection observed")
        report["status"] = "pass"
    except Exception as error:
        report["status"] = "fail"
        report["errors"].append(f"{type(error).__name__}: {error}")
    except KeyboardInterrupt:
        report["status"] = "fail"
        report["errors"].append("Qualification interrupted by operator")
        raise
    finally:
        report["elapsed_seconds"] = round(time.monotonic() - start, 3)
        report["finished_at"] = utc()
        report.setdefault("runtime", measure(events))
        if mode == "failover":
            save(directory / "proxy.json", proxy)
        save(directory / "report.json", report)
        print(f"{case['id']} {mode}: {report['status']} — {directory / 'report.json'}", flush=True)
        for error in report["errors"]:
            print(error, file=sys.stderr)
    return report


def gate(root, cases):
    campaign = read(root / "campaign.json")
    reports = []
    for path in sorted((root / "attempts").glob("*/report.json")):
        report = read(path)
        if report["source"] != campaign["source"]:
            raise ValueError(f"Report does not belong to campaign: {path}")
        if report["status"] == "pass":
            try:
                production = path.parent / report["run_dir"]
                current = audit_run(production, cases[report["case"]], decode=False)
                require(report["audit"]["decoded"] and current["final_sha256"] == report["audit"]["final_sha256"],
                        "Final artifact or original decode evidence changed")
                events = [json.loads(line) for line in (path.parent / "timeline.jsonl").read_text(encoding="utf-8").splitlines()]
                require(measure(events) == report["runtime"] and report["runtime"]["tracebacks"] == 0,
                        "Runtime evidence changed")
                if report["mode"] == "resume":
                    require(verify_resume(production, read(path.parent / "resume.before.json"), events)
                            == report["resume"], "Resume evidence changed")
                elif report["mode"] == "failover":
                    require(verify_failover(events, read(path.parent / "proxy.json")) == report["failover"],
                            "Failover evidence changed")
            except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError) as error:
                report["status"] = "fail"
                report.setdefault("errors", []).append(f"Gate re-audit: {error}")
        reports.append(report)
    normal = [row for row in reports if row["mode"] == "normal"]
    latest = {row["case"]: row["status"] for row in normal}
    long_runs = [row for row in normal if row["case"] == "Q5"]
    fault_latest = {row["mode"]: row["status"] for row in reports if row["mode"] != "normal"}
    checks = {"five_cases": all(latest.get(case) == "pass" for case in cases),
              "three_consecutive_sixty_second_runs": len(long_runs) >= 3
                  and all(row["status"] == "pass" for row in long_runs[-3:]),
              "concurrent_direction_and_render": bool(long_runs[-3:])
                  and all(row["status"] == "pass" and row["runtime"]["overlaps"] for row in long_runs[-3:]),
              "managed_failover_and_gpu_handoff": campaign["source"]["managed"]
                  and fault_latest.get("failover") == "pass",
              "durable_resume_without_regeneration": fault_latest.get("resume") == "pass"}
    result = {"version": 1, "evaluated_at": utc(), "status": "pass" if all(checks.values()) else "incomplete",
              "checks": checks, "latest_normal": latest, "fault_modes": fault_latest,
              "attempts": len(reports),
              "results": [{"case": r["case"], "mode": r["mode"], "status": r["status"],
                           "elapsed_seconds": r.get("elapsed_seconds"), "errors": r.get("errors", [])}
                          for r in reports]}
    save(root / "gate.json", result)
    return result


def main(argv=None):
    cases = load_suite()
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="Show immutable fixtures; no live services needed")
    run = commands.add_parser("run", help="Run live qualification cases")
    run.add_argument("--campaign", required=True)
    run.add_argument("--case", action="append", choices=cases)
    run.add_argument("--repeat", type=int, default=1)
    run.add_argument("--mode", choices=("normal", "failover", "resume"), default="normal")
    run.add_argument("--managed", action="store_true", help="Enable actual local GPU handoff")
    run.add_argument("--fault-request", type=int, default=7)
    status = commands.add_parser("gate", help="Evaluate accumulated qualification evidence")
    status.add_argument("--campaign", required=True)
    audit = commands.add_parser("audit", help="Re-audit a completed production directory")
    audit.add_argument("--case", required=True, choices=cases)
    audit.add_argument("--run", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "list":
        for case in cases.values():
            print(f"{case['id']}: {case['title']} — {case['count']} × {case['duration']}s = {case['count'] * case['duration']}s")
        return 0
    if args.command == "audit":
        print(json.dumps(audit_run(args.run, cases[args.case]), indent=2))
        return 0
    if args.command == "gate":
        result = gate(campaign_path(args.campaign), cases)
        print(json.dumps(result, indent=2))
        return 0 if result["status"] == "pass" else 1
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    settings = read(ROOT / "settings.json")
    managed = args.managed or args.mode == "failover" or bool(settings.get("ai_runtime", {}).get("enabled"))
    if managed and sys.platform != "linux":
        parser.error("Managed GPU handoff requires Linux (or a properly configured Linux environment)")
    root, source = prepare_campaign(args.campaign, managed)
    selected = args.case or (["Q4"] if args.mode == "failover" else ["Q5"] if args.mode == "resume" else list(cases))
    failed = False
    for _ in range(args.repeat):
        for name in selected:
            result = attempt(root, source, cases[name], args.mode, settings, args.fault_request)
            failed |= result["status"] != "pass"
    result = gate(root, cases)
    print(json.dumps(result, indent=2))
    return 1 if failed else 0
