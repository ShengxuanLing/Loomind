#!/usr/bin/env python
"""Knowledge-pipeline mutation tester.

For each candidate mutation we:
  1. back up the real source,
  2. inject exactly one defect by a unique string replace,
  3. run the dedicated test file (must now FAIL -> mutation "killed"),
  4. restore the original file,
  5. a mutation that is NOT killed means the test suite has a gap.

Run:  python scripts/mutation_test_knowledge_pipeline.py
Requires write access to src/ (it mutates then restores).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
KV = REPO / "src/knowledge_validation.py"
AI = REPO / "src/application/ai/validators.py"

TEST_FILES = {
    "kv": REPO / "tests/test_knowledge_validation.py",
    "ai": REPO / "tests/test_ai_knowledge_score.py",
}

# (label, file, unique needle, replacement, test_key)
MUTATIONS: list[tuple[str, Path, str, str, str]] = [
    ("score 1-support 0.5 -> 0.25", KV,
     "    elif n_support == 1:\n        score = 0.5\n",
     "    elif n_support == 1:\n        score = 0.25\n",
     "kv"),
    ("score 2-support 0.75 -> 0.5", KV,
     "    elif n_support == 2:\n        score = 0.75\n",
     "    elif n_support == 2:\n        score = 0.5\n",
     "kv"),
    ("score 3+ support 0.9 -> 0.7", KV,
     "    else:\n        score = 0.9\n",
     "    else:\n        score = 0.7\n",
     "kv"),
    ("conflict cap min(score,0.5) -> 0.0", KV,
     "    if n_conflict > 0:\n        score = min(score, 0.5)\n",
     "    if n_conflict > 0:\n        score = 0.0\n",
     "kv"),
    ("conflict detection n_conflict>0 -> >99", KV,
     "    if n_conflict > 0:\n        score = min(score, 0.5)\n",
     "    if n_conflict > 99:\n        score = min(score, 0.5)\n",
     "kv"),
    ("resolved SUPPORT needs n_support>=1 -> >=9", KV,
     "    if n_support >= 1 and knowledge_score >= 0.5:\n        return ValidationStatus.SUPPORTED\n",
     "    if n_support >= 9 and knowledge_score >= 0.5:\n        return ValidationStatus.SUPPORTED\n",
     "kv"),
    ("AI score grounded-count -> 0.0", AI,
     "    knowledge_score = knowledge_score_from_counts(support_count)\n",
     "    knowledge_score = 0.0\n",
     "ai"),
    ("AI evidence dedup collapses to 1", AI,
     "    evidence_refs = list(dict.fromkeys(str(ref) for ref in grounded.evidence_ids if str(ref)))\n",
     "    evidence_refs = list(dict.fromkeys(str(ref) for ref in grounded.evidence_ids[:1] if str(ref)))\n",
     "ai"),
]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="surrogateescape")


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", errors="surrogateescape")


def run_test(test_key: str) -> bool:
    """Return True if the test file PASSES (mutation survived), False if it FAILS (killed)."""
    res = subprocess.run(
        [sys.executable, "-m", "pytest", str(TEST_FILES[test_key]), "-q"],
        cwd=REPO, capture_output=True, text=True, timeout=600,
    )
    return res.returncode == 0


def main() -> int:
    # Sanity baseline (no mutation): both test files must pass.
    for tf in TEST_FILES.values():
        _read(tf)  # touch: ensure readable round-trip
        if not run_test("kv" if "knowledge_validation" in tf.name else "ai"):
            print(f"[BASELINE FAIL] {tf.name} fails without any mutation -- aborting.")
            return 2

    backups = {KV: KV.with_suffix(".kv.bak"), AI: AI.with_suffix(".ai.bak")}
    results: list[tuple[str, str]] = []  # (label, outcome)
    try:
        for label, path, needle, repl, tkey in MUTATIONS:
            _write(backups[path], _read(path))  # pristine backup BEFORE mutating
            text = _read(path)
            assert text.count(needle) == 1, f"needle not unique (count={text.count(needle)}): {label}"
            mutated = text.replace(needle, repl)
            try:
                _write(path, mutated)
                passed = run_test(tkey)
            finally:
                _write(path, _read(backups[path]))  # restore pristine

            outcome = "SURVIVOR (test gap!)" if passed else "killed (good)"
            results.append((label, outcome))
            print(f"[{'PASS' if passed else 'FAIL'}] {label:48} -> {outcome}")
    finally:
        for p, b in backups.items():
            if b.exists():
                b.unlink()
        # Final safety net: guarantee pristine source even if a run hung.
        subprocess.run(["git", "checkout", "--", str(KV), str(AI)], cwd=REPO,
                       capture_output=True, text=True)

    survivors = [l for l, o in results if o.startswith("SURVIVOR")]
    print("\n=== SUMMARY ===")
    for label, outcome in results:
        print(f"  {outcome[:7]:<7} {label}")
    if survivors:
        print(f"\n{len(survivors)} SURVIVOR(S) need better tests: {survivors}")
        return 1
    print("ALL MUTATIONS KILLED -- no uncovered defect in these targets.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
