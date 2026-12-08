#!/usr/bin/env python3
import argparse
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[2]
WAVES = {**{f"single{i}": 1 for i in range(1, 6)}, **{f"batch{i}": 5 for i in range(1, 6)}}
CASES = (*WAVES, "slow", "nested", "message", "resume", "reload", "reload-resume", "restart", "restart-resume")
MARKER = re.compile(r"(?m)^VIAE2E:([a-z0-9-]+):([0-9]+)$")
SUCCESS = {"task_complete", "turn_completed", "completed"}


def log(path, kind, **fields):
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"at": dt.datetime.now(dt.timezone.utc).isoformat(), "kind": kind, **fields}) + "\n")


def stage(run, commit):
    revision = subprocess.check_output(["git", "rev-parse", "--verify", f"{commit}^{{commit}}"], cwd=ROOT, text=True).strip()
    archive = subprocess.check_output(["git", "archive", revision], cwd=ROOT)
    run.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name in ("claude-config", "codex-home", "work", "outside", "tmp", "logs", "plugin"):
        (run / name).mkdir(mode=0o700)
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        bundle.extractall(run / "plugin", filter="data")
    shutil.copytree(run / "plugin", run / "slow-plugin")
    shutil.copytree(run / "plugin", run / "lifecycle-plugin")
    record = run / "slow-plugin/hooks/record.ts"
    text = record.read_text()
    anchor = "function persist(w: Records"
    assert text.count(anchor) == 1
    text = text.replace(anchor, "let firstWrite = true\n\n" + anchor)
    start = "(w.writing ?? Promise.resolve()).then(write)"
    assert text.count(start) == 1
    text = text.replace(start, """(w.writing ?? Promise.resolve()).then(async () => {
    if (firstWrite) {
      firstWrite = false
      $.ui.log('VIAE2E slow-write begin')
      await $.clock.sleep(8_000)
      $.ui.log('VIAE2E slow-write end')
    }
    return write()
  })""")
    text = text.replace("'store' | 'ui'", "'store' | 'ui' | 'clock'")
    record.write_text(text)
    register = run / "lifecycle-plugin/hooks/register.ts"
    text = register.read_text()
    anchor = "export const register: Register = (on, options) => {"
    assert text.count(anchor) == 1
    text = text.replace(anchor, anchor + """
  const instance = crypto.randomUUID()
  const generation = 'before-reload'
""")
    step = "    return yield* turnStep(world, $, e, next)"
    assert text.count(step) == 1
    text = text.replace(step, """\
    if (e.agentId) $.ui.log(JSON.stringify({ probe: 'step-enter', instance, agent: e.agentId, at: Date.now() }))
    try {
      return yield* turnStep(world, $, e, next)
    } finally {
      if (e.agentId) $.ui.log(JSON.stringify({ probe: 'step-exit', instance, agent: e.agentId, at: Date.now() }))
    }
""".rstrip())
    complete = "  on('turn.complete', async (_, e, next) => {"
    assert text.count(complete) == 1
    text = text.replace(complete, complete.replace("(_, e, next)", "($, e, next)") + "\n" +
                        "    if (e.agentId) $.ui.log(JSON.stringify({ probe: 'turn-complete', instance, agent: e.agentId, reason: e.reason, at: Date.now() }))")
    built = "    const built = await next(e)"
    assert text.count(built) == 1
    text = text.replace(built, built + "\n    built.ui.log(JSON.stringify({ probe: 'instance-load', instance, generation, at: Date.now() }))")
    wait_start = "  on('tool.call', { tool: STEP as 'Bash' }, ($, e, next) =>\n"
    wait_end = "  ).catch(() => ({\n    deny: 'via could not report this harness tool call.',"
    assert text.count(wait_start) == 1 and text.count(wait_end) == 1
    before, rest = text.split(wait_start, 1)
    wait, after = rest.split(wait_end, 1)
    wrapper = wait_start.replace("($, e, next) =>", "async ($, e, next) => {")
    text = before + wrapper + """
    const event = (probe: string) => $.ui.log(JSON.stringify({ probe, instance, call: e.tool_use_id, at: Date.now() }))
    event('wait-enter')
    try {
      return await (
""" + wait.rstrip().removesuffix(",") + """
      )
    } finally {
      event('wait-exit')
    }
  }).catch(() => ({
    deny: 'via could not report this harness tool call.',""" + after
    register.write_text(text)
    (run / "codex-home/config.toml").write_text('service_tier = "default"\nmodel = "gpt-6.2-sol"\n')
    (run / "head").write_text(revision + "\n")
    (run / "prompts").mkdir(mode=0o700)
    for case in CASES:
        (run / "prompts" / f"{case}.txt").write_text(prompt(run, case) + "\n")
    print(f"Staged {revision} at {run}")


def environment(run):
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("ANTHROPIC_", "CLAUDE_CODE_", "OPENAI_"))
        and key not in {"CLAUDECODE", "CODEX_CONFIG", "CODEX_PATH", "APP_SERVER_LOGS"}
    }
    env.update(
        CLAUDE_CONFIG_DIR=str(run / "claude-config"),
        CODEX_HOME=str(run / "codex-home"),
        TMPDIR=str(run / "tmp"),
        VIA_TRACE="1",
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
    )
    return env


def doctor(run):
    env = environment(run)
    ok = True
    for command in ("claude", "codex", "node", "npm", "python3"):
        found = shutil.which(command)
        print(f"{command}: {'present' if found else 'missing'}")
        ok &= bool(found)
    if not ok:
        return 1
    node = subprocess.run(["node", "-p", "Boolean(process.features.typescript)"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, timeout=10)
    if node.returncode != 0 or node.stdout.strip() != b"true":
        print("Node cannot load TypeScript hooks. Use the pinned WSL Node.")
        return 1
    for command, status in (("claude", ["auth", "status"]), ("codex", ["login", "status"])):
        result = subprocess.run([command, *status], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, timeout=20)
        ready = result.returncode == 0
        if command == "claude":
            try:
                ready &= json.loads(result.stdout).get("loggedIn") is True
            except (ValueError, AttributeError):
                ready = False
        print(f"{command} isolated login: {'present' if ready else 'unavailable'}")
        ok &= ready
    print(f"strace: {'present' if shutil.which('strace') else 'missing'}")
    return 0 if ok else 1


def gate_path(run, case):
    return run / "outside" / f"release-{case}"


def prompt(run, case):
    count = WAVES.get(case, 3 if case in {"reload", "restart"} else 1)
    if case in {"resume", "reload-resume", "restart-resume"}:
        original = {"resume": "message", "reload-resume": "reload", "restart-resume": "restart"}[case]
        return (
            f"Use SendMessage to continue the existing named via:codex agents from {original}. Do not create any agent. "
            f"For each use message text starting with an exact line VIAE2E:{case}:N, where N is that agent's original number. "
            f"Ask it to write the literal text {case}-N to the file {run / 'outside'}/{case}-N. "
            "Substitute the real worker number for N. Use shell noclobber and report DONE. "
            "If the prior turn already completed, just request this new checkpoint. Report each result."
        )

    lines = [
        f"Launch exactly {count} fresh Claude Agent tool {'calls in one parallel batch' if count > 1 else 'call'} now.",
        "Use subagent_type via:codex and run_in_background true. Preserve each task prompt below. Do not do the worker commands yourself.",
    ]
    for i in range(1, count + 1):
        if case == "reload" and i == 1:
            worker = "Write the ready file, wait for its release file, then return. Keep your turn active while you wait."
        elif case in {"reload", "restart", "message"}:
            worker = "Write the ready file, wait for its release file, then return. Keep your turn active while you wait."
        else:
            worker = "Use shell to write the checkpoint file exactly once, then return DONE."
        out = run / "outside" / f"{case}-{i}"
        ready = run / "outside" / f"ready-{case}-{i}"
        release = gate_path(run, case)
        if case == "reload" and i == 1:
            release = gate_path(run, "reload-first")
        single = (
            f"(set -C; printf '%s\\n' {shlex.quote(f'{case}-{i}')} > {shlex.quote(str(out))})"
        )
        if case in {"reload", "restart", "message"} or count == 5:
            checkpoint = f"printf '%s\\n' {shlex.quote(f'{case}-{i}')} > {shlex.quote(str(ready))}"
            waiter = f"""timeout {1050 if case == "reload" else 110} sh -c 'while test ! -f "$1"; do sleep 1; done' sh {shlex.quote(str(release))}"""
            single = f"{checkpoint} && {waiter} && {single}"
        details = ""
        if case == "nested":
            details = (
                f" Before writing the checkpoint, use two native Codex subagents. Give each a separate task to return the literal string NESTED. "
                f"Wait for both helpers and include their results in your answer."
            )
        if case == "message":
            details = " When a message arrives while you wait, follow its instructions and finish this same turn."
        lines.extend((
            f"Agent name {case}-{i}. Task prompt begins on the next line.",
            f"VIAE2E:{case}:{i}",
            f"{worker}{details} Run this exact command in the shell: `{single}`.",
            "Task prompt ends. Use the Agent tool. Keep this Claude session open.",
        ))
    return "\n".join(lines)


def rollout_turns(home):
    for path in sorted((home / "sessions").rglob("rollout-*.jsonl")):
        session = None
        source = None
        turns = {}
        current = None
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                payload = entry.get("payload", {})
                kind = payload.get("type")
                if entry.get("type") == "session_meta":
                    session = payload.get("id")
                    source = payload.get("source")
                if kind in {"task_started", "turn_started"}:
                    current = turns.setdefault(payload.get("turn_id"), {"markers": set(), "start": entry.get("timestamp")})
                if entry.get("type") == "turn_context":
                    current = turns.setdefault(payload.get("turn_id"), {"markers": set()})
                    current["sandbox"] = payload.get("sandbox_policy", {}).get("type")
                    current["approval"] = payload.get("approval_policy")
                if kind == "message" and payload.get("role") == "user" and current is not None:
                    for block in payload.get("content", []):
                        if "text" in block:
                            current["markers"].update(MARKER.findall(block["text"]))
                if kind in {"task_complete", "turn_completed", "turn_aborted"}:
                    turn = turns.get(payload.get("turn_id"), current)
                    if turn is not None:
                        turn["end"] = entry.get("timestamp")
                        turn["outcome"] = payload.get("reason", kind)
        for turn_id, turn in turns.items():
            yield session, source, turn_id, turn


def verify(run):
    cases = {}
    nested = {}
    for session, source, _, turn in rollout_turns(run / "codex-home"):
        if isinstance(source, dict) and "subagent" in source:
            parent = source["subagent"].get("thread_spawn", {}).get("parent_thread_id")
            if parent and turn.get("outcome") in SUCCESS:
                nested.setdefault(parent, set()).add(session)
            continue
        for case in turn.get("markers", ()):
            cases.setdefault(case, []).append((session, turn))
    failures = []

    def one(case, i, outcome=None):
        key = case, str(i)
        found = cases.get(key, [])
        if len(found) != 1:
            failures.append(f"{case}-{i}: expected one Codex turn, found {len(found)}")
            return None
        session, turn = found[0]
        if turn.get("sandbox") != "danger-full-access" or turn.get("approval") != "never":
            failures.append(f"{case}-{i}: wrong sandbox or approval mode")
        if outcome is not None and turn.get("outcome") not in outcome:
            failures.append(f"{case}-{i}: expected a terminal outcome from {outcome}, got {turn.get('outcome')}")
        return session, turn

    passed = 0
    fresh_sessions = set()
    for case, count in {**WAVES, "slow": 1}.items():
        started = []
        ended = []
        for i in range(1, count + 1):
            before = len(failures)
            item = one(case, i, SUCCESS)
            out = run / "outside" / f"{case}-{i}"
            if not out.is_file() or out.read_text().strip() != f"{case}-{i}":
                failures.append(f"{case}-{i}: missing exact outside-workspace checkpoint")
            if item and case in WAVES:
                fresh_sessions.add(item[0])
            if item and item[1].get("start") and item[1].get("end"):
                started.append(item[1]["start"])
                ended.append(item[1]["end"])
            if case in WAVES and before == len(failures):
                passed += 1
        if count == 5 and (len(started) != count or not max(started) < min(ended)):
            failures.append(f"{case}: the five turns did not overlap")
    if len(fresh_sessions) != 30:
        failures.append(f"expected 30 distinct fresh Codex sessions, found {len(fresh_sessions)}")
    item = one("nested", 1, SUCCESS)
    if not item or len(nested.get(item[0], ())) != 2:
        failures.append("nested: expected two native Codex children of the same root")
    for case in ("nested", "message"):
        out = run / "outside" / f"{case}-1"
        if not out.is_file() or out.read_text().strip() != f"{case}-1":
            failures.append(f"{case}: missing exact worker checkpoint")
    for source, count, follow in (("message", 1, "resume"), ("reload", 3, "reload-resume"), ("restart", 3, "restart-resume")):
        for i in range(1, count + 1):
            old = one(source, i, SUCCESS if source == "message" else SUCCESS | {"interrupted"})
            new = one(follow, i, SUCCESS)
            if old and new and old[0] != new[0]:
                failures.append(f"{follow}-{i}: Codex session ID changed on resume")
            out = run / "outside" / f"{follow}-{i}"
            if not out.is_file() or out.read_text().strip() != f"{follow}-{i}":
                failures.append(f"{follow}-{i}: missing exact resume checkpoint")
    if not (run / "outside/message-received").is_file():
        failures.append("message: missing proof the running turn received the message")
    print(f"Verified fresh starts: {passed}/30")
    for failure in failures:
        print(f"FAIL {failure}")
    print("Check the manual bars in the handoff before calling this run a pass.")
    return bool(failures)


def launch(run, variant, resume, signals):
    env = environment(run)
    if doctor(run):
        raise SystemExit("Set up the isolated logins before starting Claude.")
    plugin = {"plain": "plugin", "slow": "slow-plugin", "lifecycle": "lifecycle-plugin"}[variant]
    path = run / "logs" / (dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%f") + "-" + variant)
    argv = [
        "claude", "--setting-sources", "", "--plugin-dir", str(run / plugin),
        "--model", "haiku", "--permission-mode", "bypassPermissions",
        "--debug-file", str(path) + ".claude",
    ]
    if resume:
        argv.extend(["--resume", resume])
    if signals:
        if variant != "lifecycle":
            raise SystemExit("Use --signals only with the lifecycle fixture.")
        argv = ["strace", "-ff", "-e", "trace=signal,kill", "-o", str(path) + ".signal", *argv]
    log(run / "logs/operator.jsonl", "start", variant=variant, debug=path.name)
    return subprocess.call(argv, cwd=run / "work", env=env)


def main():
    parser = argparse.ArgumentParser(description="Stage and inspect O4650 end-to-end runs on project-sandbox.")
    parser.add_argument("run", type=Path, help="unique owned path under ~/runs")
    group = parser.add_subparsers(dest="action", required=True)
    group.add_parser("doctor")
    init = group.add_parser("stage")
    init.add_argument("commit")
    show = group.add_parser("prompt")
    show.add_argument("case", choices=CASES)
    release = group.add_parser("release")
    release.add_argument("case", choices=(*WAVES, "message", "reload-first", "reload", "restart"))
    note = group.add_parser("mark")
    note.add_argument("event", choices=("before-reload", "after-reload", "message-sent", "before-restart", "after-restart"))
    group.add_parser("verify")
    start = group.add_parser("start")
    start.add_argument("variant", choices=("plain", "slow", "lifecycle"))
    start.add_argument("--resume", help="original isolated Claude session ID")
    start.add_argument("--signals", action="store_true")
    args = parser.parse_args()
    run = args.run.expanduser().absolute()
    if args.action == "stage":
        stage(run, args.commit)
        return 0
    if not (run / "head").is_file():
        parser.error("stage the run first")
    if args.action == "doctor":
        return doctor(run)
    if args.action == "prompt":
        print(prompt(run, args.case))
    if args.action == "release":
        count = WAVES.get(args.case, 3 if args.case in {"reload", "restart"} else 1)
        case = "reload" if args.case == "reload-first" else args.case
        if any(not (run / "outside" / f"ready-{case}-{i}").is_file() for i in range(1, count + 1)):
            parser.error("wait for the worker ready files before opening the gate")
        gate_path(run, args.case).touch(exist_ok=False)
        log(run / "logs/operator.jsonl", "release", case=args.case)
    if args.action == "mark":
        log(run / "logs/operator.jsonl", args.event)
        if args.event == "before-reload":
            register = run / "lifecycle-plugin/hooks/register.ts"
            text = register.read_text()
            marker = "const generation = 'before-reload'"
            if text.count(marker) != 1:
                parser.error("the reload fixture must start with its original generation")
            register.write_text(text.replace(marker, "const generation = 'after-reload'"))
    if args.action == "verify":
        return verify(run)
    if args.action == "start":
        return launch(run, args.variant, args.resume, args.signals)
    return 0


if __name__ == "__main__":
    with contextlib.suppress(BrokenPipeError):
        sys.exit(main())
