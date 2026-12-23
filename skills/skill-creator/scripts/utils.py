"""Shared utilities for skill-creator scripts."""

# Local modification: add the helpers that keep trigger eval runs without a
# verdict apart from missed triggers.

from pathlib import Path


def has_verdict(result: dict) -> bool:
    """Return whether any run of a query showed if the skill triggers.

    `runs` counts only the runs that did; failed runs are in `errors`.
    """
    return result["runs"] > 0


def outcome_label(result: dict) -> str:
    """Name a query result for progress output and prompts."""
    if not has_verdict(result):
        return "NO VERDICT"
    return "PASS" if result["pass"] else "FAIL"


def format_score(passed: int, failed: int) -> str:
    """Format a score over the queries that have a verdict."""
    return f"{passed}/{passed + failed}"


def summarize_results(results: list[dict]) -> dict:
    """Count query outcomes; a query without a verdict is neither passed nor failed."""
    passed = sum(1 for r in results if r["pass"])
    inconclusive = sum(1 for r in results if not has_verdict(r))
    return {
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed - inconclusive,
        "inconclusive": inconclusive,
        "errors": sum(r["errors"] for r in results),
    }


def parse_skill_md(skill_path: Path) -> tuple[str, str, str]:
    """Parse a SKILL.md file, returning (name, description, full_content)."""
    content = (skill_path / "SKILL.md").read_text()
    lines = content.split("\n")

    if lines[0].strip() != "---":
        raise ValueError("SKILL.md missing frontmatter (no opening ---)")

    end_idx = None
    for i, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            end_idx = i
            break

    if end_idx is None:
        raise ValueError("SKILL.md missing frontmatter (no closing ---)")

    name = ""
    description = ""
    frontmatter_lines = lines[1:end_idx]
    i = 0
    while i < len(frontmatter_lines):
        line = frontmatter_lines[i]
        if line.startswith("name:"):
            name = line[len("name:"):].strip().strip('"').strip("'")
        elif line.startswith("description:"):
            value = line[len("description:"):].strip()
            # Handle YAML multiline indicators (>, |, >-, |-)
            if value in (">", "|", ">-", "|-"):
                continuation_lines: list[str] = []
                i += 1
                while i < len(frontmatter_lines) and (frontmatter_lines[i].startswith("  ") or frontmatter_lines[i].startswith("\t")):
                    continuation_lines.append(frontmatter_lines[i].strip())
                    i += 1
                description = " ".join(continuation_lines)
                continue
            else:
                description = value.strip('"').strip("'")
        i += 1

    return name, description, content
