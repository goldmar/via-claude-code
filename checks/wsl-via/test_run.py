import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from run import WAVES, environment, prompt, verify


class VerifyTest(unittest.TestCase):
    def test_gate_and_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            self.assertEqual(environment(run)["CODEX_HOME"], str(run / "codex-home"))
            self.assertEqual(prompt(run, "batch1").count("VIAE2E:batch1:"), 5)
            sessions = run / "codex-home/sessions"
            sessions.mkdir(parents=True)
            (run / "outside").mkdir()
            count = 0

            def append(session, case, worker, parent=None, sandbox="danger-full-access"):
                nonlocal count
                count += 1
                turn = str(count)
                source = {"subagent": {"thread_spawn": {"parent_thread_id": parent}}} if parent else "vscode"
                entries = [
                    ("session_meta", {"id": session, "source": source}),
                    ("event_msg", {"type": "task_started", "turn_id": turn}),
                    ("turn_context", {"turn_id": turn, "sandbox_policy": {"type": sandbox}, "approval_policy": "never"}),
                    ("response_item", {"type": "message", "role": "user", "content": [
                        {"type": "input_text", "text": f"VIAE2E:{case}:{worker}\nfixture"},
                    ]}),
                    ("event_msg", {"type": "task_complete", "turn_id": turn}),
                ]
                with (sessions / f"rollout-{session}.jsonl").open("a") as stream:
                    for index, (kind, payload) in enumerate(entries):
                        stamp = f"2026-12-08T10:00:0{index}.000Z"
                        stream.write(json.dumps({"type": kind, "payload": payload, "timestamp": stamp}) + "\n")

            for case, workers in {**WAVES, "slow": 1}.items():
                for worker in range(1, workers + 1):
                    append(f"{case}-{worker}", case, worker)
                    (run / "outside" / f"{case}-{worker}").write_text(f"{case}-{worker}\n")
            append("nested", "nested", 1)
            for child in "ab":
                append(f"nested-{child}", "child", 1, parent="nested")
            for source, workers, follow in (("message", 1, "resume"), ("reload", 3, "reload-resume"), ("restart", 3, "restart-resume")):
                for worker in range(1, workers + 1):
                    append(f"{source}-{worker}", source, worker)
                    append(f"{source}-{worker}", follow, worker)
                    (run / "outside" / f"{follow}-{worker}").write_text(f"{follow}-{worker}\n")
            (run / "outside/message-received").touch()
            for case in ("nested", "message"):
                (run / "outside" / f"{case}-1").write_text(f"{case}-1\n")

            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertFalse(verify(run))
            self.assertIn("Verified fresh starts: 30/30", output.getvalue())

            append("unexpected-retry", "single1", 1, sandbox="read-only")
            (run / "outside/resume-1").write_text("incorrect\n")
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertTrue(verify(run))
            self.assertIn("expected one Codex turn, found 2", output.getvalue())
            self.assertIn("missing exact resume checkpoint", output.getvalue())


if __name__ == "__main__":
    unittest.main()
