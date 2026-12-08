from __future__ import annotations

from dataclasses import dataclass


MOJIBAKE_MARKERS = (
    "\ufffd",
    "\u9225",
    "\u6a9a",
    "\u95b3",
    "\u93ba",
    "\u59be",
    "\u63b3",
    "Â",
    "Ã",
    "â€",
)

NON_ASCII_PUNCTUATION = (
    "\u2018",
    "\u2019",
    "\u201c",
    "\u201d",
    "\u2013",
    "\u2014",
    "\u2026",
    "\u00b0",
)


@dataclass(frozen=True)
class TextHygieneIssue:
    issue_type: str
    message: str
    markers: list[str]


def skill_markdown_hygiene_issues(text: str) -> list[TextHygieneIssue]:
    issues: list[TextHygieneIssue] = []
    mojibake = _hits(text, MOJIBAKE_MARKERS)
    if mojibake:
        issues.append(
            TextHygieneIssue(
                issue_type="skill_md_mojibake",
                message=(
                    "skill.md appears to contain mojibake or replacement characters. "
                    "Rewrite skill_md using plain ASCII punctuation; replace broken curly quotes/dashes with ', \", or -."
                ),
                markers=mojibake,
            )
        )
    non_ascii_punctuation = _hits(text, NON_ASCII_PUNCTUATION)
    if non_ascii_punctuation:
        issues.append(
            TextHygieneIssue(
                issue_type="skill_md_non_ascii_punctuation",
                message=(
                    "skill.md contains non-ASCII punctuation. "
                    "Rewrite skill_md with ASCII quotes, hyphens, and text such as 'degree' or 'deg'."
                ),
                markers=non_ascii_punctuation,
            )
        )
    return issues


def has_blocking_skill_markdown_hygiene_issue(text: str) -> bool:
    return bool(skill_markdown_hygiene_issues(text))


def _hits(text: str, markers: tuple[str, ...]) -> list[str]:
    return sorted({marker for marker in markers if marker and marker in text})
