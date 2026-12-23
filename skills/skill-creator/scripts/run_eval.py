#!/usr/bin/env python3
"""Run trigger evaluation for a skill description.

Tests whether a skill's description causes Claude to trigger (read the skill)
for a set of queries. Outputs results as JSON.
"""

# Local modification: correct the CLAUDECODE note.
# Local modification: run each query in its own temporary project with its tool
# calls denied, follow it to its result, and count runs without a verdict
# separately from missed triggers.

import argparse
import json
import os
import select
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from scripts.utils import format_score, has_verdict, outcome_label, parse_skill_md, summarize_results

# Tools Claude consults a command with, and the input field that names it.
CONSULT_TOOL_FIELDS = {"Skill": "skill", "Read": "file_path"}

# Eval queries read like real requests, so Claude may start doing the work. In
# dontAsk mode a call that matches an ask rule is denied even if the user's allow
# rules cover it, so calls appear in the stream but don't run. Sandboxed Bash
# would skip a whole-tool ask rule unless its auto-approval is off.
DENY_TOOL_CALLS_SETTINGS = json.dumps({
    "permissions": {"ask": ["*"]},
    "sandbox": {"autoAllowBashIfSandboxed": False},
})


class NoVerdictError(Exception):
    """A run ended without showing whether the skill triggers."""

    def __init__(self, kind: str, detail: str):
        super().__init__(kind, detail)
        self.kind = kind
        self.detail = detail

    def __str__(self) -> str:
        return f"{self.kind}: {self.detail}"


class TriggerDetector:
    """Watches stream-json events for a Skill or Read call that names a command."""

    def __init__(self, command_name: str):
        self.command_name = command_name
        # Input JSON of the Skill or Read call being streamed, None for other blocks
        self.streamed_input: str | None = None

    def is_trigger(self, event: dict) -> bool:
        if event.get("type") == "stream_event":
            return self._is_streamed_trigger(event.get("event", {}))
        if event.get("type") == "assistant":
            content = event.get("message", {}).get("content", [])
            return any(self._names_command(item) for item in content)
        return False

    def _is_streamed_trigger(self, stream_event: dict) -> bool:
        event_type = stream_event.get("type")
        if event_type == "content_block_start":
            block = stream_event.get("content_block", {})
            is_consult_call = block.get("type") == "tool_use" and block.get("name") in CONSULT_TOOL_FIELDS
            self.streamed_input = "" if is_consult_call else None
        elif event_type == "content_block_delta" and self.streamed_input is not None:
            self.streamed_input += stream_event.get("delta", {}).get("partial_json", "")
            return self.command_name in self.streamed_input
        return False

    def _names_command(self, content_item: dict) -> bool:
        if content_item.get("type") != "tool_use":
            return False
        field = CONSULT_TOOL_FIELDS.get(content_item.get("name"))
        return field is not None and self.command_name in content_item.get("input", {}).get(field, "")


def parse_event(line: bytes) -> dict | None:
    """Parse one line of stream-json output, or return None if it isn't an event."""
    try:
        event = json.loads(line.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None
    return event if isinstance(event, dict) else None


def read_events(process: subprocess.Popen, timeout: int) -> Iterator[dict]:
    """Yield stream-json events until the output ends, including a final burst at exit."""
    stdout_fd = process.stdout.fileno()
    deadline = time.monotonic() + timeout
    buffer = b""

    while True:
        time_left = deadline - time.monotonic()
        if time_left <= 0:
            raise NoVerdictError("timeout", f"no result within {timeout} seconds")

        # Check for exit before looking for output, so output written just before
        # the exit is still read on the next pass.
        has_exited = process.poll() is not None
        ready, _, _ = select.select([stdout_fd], [], [], 0 if has_exited else min(time_left, 1.0))
        if not ready:
            if has_exited:
                break
            continue

        chunk = os.read(stdout_fd, 8192)
        if not chunk:
            break
        *lines, buffer = (buffer + chunk).split(b"\n")
        for line in lines:
            event = parse_event(line)
            if event is not None:
                yield event

    event = parse_event(buffer)
    if event is not None:
        yield event


def run_single_query(
    query: str,
    skill_name: str,
    skill_description: str,
    timeout: int,
    model: str | None = None,
) -> bool:
    """Run a single query and return whether the skill was triggered.

    Creates a command file in the .claude/commands/ of a temporary project so it
    appears in Claude's available_skills list, then runs `claude -p` there with
    the raw query. The project holds only this run's file: parallel runs carry the
    same description, so in a shared project Claude could call another run's file.
    Uses --include-partial-messages to detect triggering early from stream events
    rather than waiting for the full assistant message.

    Claude can consult the skill after other tool calls, so only the final result
    means it didn't trigger. Raises NoVerdictError when the run ends without one.
    """
    unique_id = uuid.uuid4().hex[:8]
    clean_name = f"{skill_name}-skill-{unique_id}"

    # The killed process can still be writing here, so cleanup must not fail the run
    with tempfile.TemporaryDirectory(prefix="trigger-eval-", ignore_cleanup_errors=True) as project_dir:
        commands_dir = Path(project_dir) / ".claude" / "commands"
        commands_dir.mkdir(parents=True)
        # Use YAML block scalar to avoid breaking on quotes in description
        indented_desc = "\n  ".join(skill_description.split("\n"))
        command_content = (
            f"---\n"
            f"description: |\n"
            f"  {indented_desc}\n"
            f"---\n\n"
            f"# {skill_name}\n\n"
            f"This skill handles: {skill_description}\n"
        )
        (commands_dir / f"{clean_name}.md").write_text(command_content)

        cmd = [
            "claude",
            "-p", query,
            "--output-format", "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--permission-mode", "dontAsk",
            "--settings", DENY_TOOL_CALLS_SETTINGS,
            # Transcripts are stored per project folder, and this one is temporary
            "--no-session-persistence",
        ]
        if model:
            cmd.extend(["--model", model])

        # Claude Code sets CLAUDECODE=1 in the subprocesses it spawns; its docs
        # describe the variable only as a way to detect that context. It is
        # removed so the nested `claude -p` does not inherit it. Nested runs
        # are not documented as supported.
        env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}

        with subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=project_dir,
            env=env,
        ) as process:
            try:
                detector = TriggerDetector(clean_name)
                for event in read_events(process, timeout):
                    if detector.is_trigger(event):
                        return True
                    if event.get("type") == "result":
                        if event.get("is_error") or event.get("subtype", "success") != "success":
                            detail = event.get("result") or event.get("errors") or event.get("subtype")
                            raise NoVerdictError("error_result", str(detail)[:200])
                        return False
                exit_code = process.wait(timeout=5)
                raise NoVerdictError("exit", f"claude exited with code {exit_code} before its result")
            finally:
                # No-op if the process has already exited
                process.kill()


def run_eval(
    eval_set: list[dict],
    skill_name: str,
    description: str,
    num_workers: int,
    timeout: int,
    runs_per_query: int = 1,
    trigger_threshold: float = 0.5,
    model: str | None = None,
) -> dict:
    """Run the full eval set and return results."""
    results = []

    with ProcessPoolExecutor(max_workers=num_workers) as executor:
        future_to_info = {}
        for item in eval_set:
            for run_idx in range(runs_per_query):
                future = executor.submit(
                    run_single_query,
                    item["query"],
                    skill_name,
                    description,
                    timeout,
                    model,
                )
                future_to_info[future] = (item, run_idx)

        query_triggers: dict[str, list[bool]] = {}
        query_errors: dict[str, Counter] = {}
        query_items: dict[str, dict] = {}
        for future in as_completed(future_to_info):
            item, _ = future_to_info[future]
            query = item["query"]
            query_items[query] = item
            if query not in query_triggers:
                query_triggers[query] = []
                query_errors[query] = Counter()
            try:
                query_triggers[query].append(future.result())
            except Exception as e:
                print(f"Warning: query failed: {e}", file=sys.stderr)
                kind = e.kind if isinstance(e, NoVerdictError) else "exception"
                query_errors[query][kind] += 1

    for query, triggers in query_triggers.items():
        item = query_items[query]
        errors = query_errors[query]
        should_trigger = item["should_trigger"]
        result = {
            "query": query,
            "should_trigger": should_trigger,
            "trigger_rate": sum(triggers) / len(triggers) if triggers else 0.0,
            "triggers": sum(triggers),
            "runs": len(triggers),
            "pass": False,
            "errors": sum(errors.values()),
            "error_types": dict(errors),
        }
        if has_verdict(result):
            is_triggering = result["trigger_rate"] >= trigger_threshold
            result["pass"] = is_triggering == bool(should_trigger)
        results.append(result)

    return {
        "skill_name": skill_name,
        "description": description,
        "results": results,
        "summary": summarize_results(results),
    }


def main():
    parser = argparse.ArgumentParser(description="Run trigger evaluation for a skill description")
    parser.add_argument("--eval-set", required=True, help="Path to eval set JSON file")
    parser.add_argument("--skill-path", required=True, help="Path to skill directory")
    parser.add_argument("--description", default=None, help="Override description to test")
    parser.add_argument("--num-workers", type=int, default=10, help="Number of parallel workers")
    parser.add_argument("--timeout", type=int, default=30, help="Timeout per query in seconds")
    parser.add_argument("--runs-per-query", type=int, default=3, help="Number of runs per query")
    parser.add_argument("--trigger-threshold", type=float, default=0.5, help="Trigger rate threshold")
    parser.add_argument("--model", default=None, help="Model to use for claude -p (default: user's configured model)")
    parser.add_argument("--verbose", action="store_true", help="Print progress to stderr")
    args = parser.parse_args()

    eval_set = json.loads(Path(args.eval_set).read_text())
    skill_path = Path(args.skill_path)

    if not (skill_path / "SKILL.md").exists():
        print(f"Error: No SKILL.md found at {skill_path}", file=sys.stderr)
        sys.exit(1)

    name, original_description, content = parse_skill_md(skill_path)
    description = args.description or original_description

    if args.verbose:
        print(f"Evaluating: {description}", file=sys.stderr)

    output = run_eval(
        eval_set=eval_set,
        skill_name=name,
        description=description,
        num_workers=args.num_workers,
        timeout=args.timeout,
        runs_per_query=args.runs_per_query,
        trigger_threshold=args.trigger_threshold,
        model=args.model,
    )

    if args.verbose:
        summary = output["summary"]
        print(f"Results: {format_score(summary['passed'], summary['failed'])} passed, {summary['inconclusive']} without a verdict", file=sys.stderr)
        for r in output["results"]:
            rate_str = f"{r['triggers']}/{r['runs']}"
            print(f"  [{outcome_label(r)}] rate={rate_str} errors={r['errors']} expected={r['should_trigger']}: {r['query'][:70]}", file=sys.stderr)

    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
