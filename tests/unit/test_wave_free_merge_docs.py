"""Git-lane policy contract tests: no admin bypass, no `--no-verify` (#1436).

The ADR-052 wave/cutover checks were retired with the legacy agent loop
(archive tag `archive/agent-runtime-2026-12`, owner decision D340).
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
GIT_BASELINE_RULE = REPO_ROOT / ".cursor" / "rules" / "git-baseline.mdc"

# --- #1436: bypass privileges are bounded, and the bound is a property -----

CLAUDE_MD = REPO_ROOT / "CLAUDE.md"

#: Any of these, in the same paragraph as the bypass, satisfies "the reason is
#: recorded". A set rather than one phrase: the requirement is that an
#: obligation is stated, not that it is stated in the words the author happened
#: to choose. Written after #1436's own test was found to assert its author's
#: prose rather than the requirement.
_RECORDING_OBLIGATION = ("record", "recorded", "reason", "logged", "state why")

#: Likewise for prohibition.
_PROHIBITION = ("never", "not sanctioned", "forbidden", "prohibited", "must not", "do not use")

#: The documents that instruct either privilege. Both, because CLAUDE.md
#: inlines its own lane summary rather than pointing at the rule, so a policy
#: recorded in one is invisible to readers of the other.
_POLICY_DOCS = (GIT_BASELINE_RULE, CLAUDE_MD)


def _paragraphs_mentioning(text: str, token: str) -> list[str]:
    """Paragraphs (blank-line separated) containing `token`, list items split out.

    Splitting on list items matters: the two lanes live as adjacent bullets, and
    a paragraph-level check would let the fast-track bullet borrow the standard
    lane's language.
    """
    chunks: list[str] = []
    for para in text.split("\n\n"):
        if token not in para:
            continue
        items = re.split(r"\n(?=[-*] )", para)
        chunks.extend(item for item in items if token in item)
    return chunks


def test_no_document_instructs_an_admin_bypass() -> None:
    """#1436: the privilege was withdrawn, so nothing may instruct it.

    This replaces `test_every_admin_bypass_instruction_carries_a_recording_obligation`,
    which required every `--admin` instruction to carry a recording obligation and then
    asserted at least one existed. Its own failure message said: "if the lane genuinely
    dropped it, delete this test rather than leaving it vacuously green." The lane
    dropped it on 2026-09-10 — the bypass actor was removed from the `Protect main`
    ruleset after both justifying cases were measured and found obsolete (docs-only PRs
    report a real verdict; PR #1855 proved a watched-`sourcePath` PR goes green under
    #1608's merge-base anchor).

    The invariant is now the inverse and strictly stronger: no document may instruct the
    bypass at all. Prose *about* the withdrawal is expected — what is banned is a command
    telling someone to run it.
    """
    offenders = []
    for doc in _POLICY_DOCS:
        text = doc.read_text(encoding="utf-8")
        # Only a *command* counts. These docs carry very long single-line bullets,
        # so a line-level "both tokens present" match flags the withdrawal note
        # itself. Requiring the flag to follow the verb with no backtick between
        # them separates `gh pr merge --squash --admin` (one command span) from
        # "...`gh pr merge --squash`... **No `--admin`**" (prose about it).
        #
        # An earlier version paired backticks with `re.findall(r"`([^`]+)`")`.
        # That is wrong in a document containing ``` fences: the fences consume
        # backticks and misalign every later pair, so it found zero spans and the
        # test passed vacuously. Caught by probing it with a real re-introduction.
        for match in re.finditer(r"gh pr merge[^\n`]*--admin", text):
            offenders.append(f"{doc.name}: {match.group(0)[:120]}")
    assert not offenders, (
        "a document instructs `gh pr merge --admin`, but the privilege was withdrawn "
        "from the Protect main ruleset (#1436) and no longer exists:\n  " + "\n  ".join(offenders)
    )


def test_no_verify_is_prohibited_and_never_permitted() -> None:
    """#1436: `--no-verify` is the larger number in the corpus — 35 uses against
    `--admin`'s 10, every one from a parent orchestrator session, not an executor.

    The first version of this test required *every* mention to prohibit, and it
    failed — on the rule's own rationale paragraph, which cites those counts
    without repeating the prohibition. That was the test being wrong, not the
    rule: prose that explains why a thing is banned is not prose that permits it.

    The requirement is two-sided and this is its honest shape: something must
    prohibit it, and nothing may grant it. The second half is what catches a
    future paragraph reintroducing it permissively — which neither "some
    sentence prohibits it" nor "every mention prohibits it" would.
    """
    grants = ("may use", "can use", "is allowed", "acceptable", "is fine", "permitted")
    prohibited_somewhere = False
    mentioned = False

    for doc in _POLICY_DOCS:
        text = doc.read_text(encoding="utf-8")
        for chunk in _paragraphs_mentioning(text, "--no-verify"):
            mentioned = True
            lowered = chunk.lower()
            if any(word in lowered for word in _PROHIBITION):
                prohibited_somewhere = True
            granted = [g for g in grants if g in lowered]
            assert not granted, (
                f"{doc.name} contains language permitting `--no-verify` ({granted}):\n\n"
                f"{chunk.strip()[:400]}"
            )

    assert mentioned, "neither policy document addresses `--no-verify` at all"
    assert prohibited_somewhere, (
        "`--no-verify` is mentioned but never prohibited in either document; the "
        "corpus shows 35 uses and no sanctioned one"
    )


def test_the_two_harnesses_agree_on_what_is_sanctioned() -> None:
    """A policy in `.cursor/` alone is invisible to a Claude Code session, and a
    policy in CLAUDE.md alone is invisible to Cursor. Either privilege named in
    one document must be addressed in the other, or the harnesses disagree.
    """
    rule = GIT_BASELINE_RULE.read_text(encoding="utf-8")
    claude = CLAUDE_MD.read_text(encoding="utf-8")
    for token in ("--admin", "--no-verify"):
        assert (token in rule) == (token in claude), (
            f"`{token}` is addressed in only one of git-baseline.mdc / CLAUDE.md; "
            f"the two harnesses would carry different policies"
        )
