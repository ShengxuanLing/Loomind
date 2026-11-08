#!/usr/bin/env python
"""Generic JSON-driven mutation tester for Loomind.

Reads a spec (JSON array) of candidate mutations, and for each:
  1. backs up the *pristine* source before mutating,
  2. injects one defect by a unique string replace,
  3. runs the dedicated test file (which must now FAIL -> "killed"),
  4. restores the pristine source from backup,
  5. a mutation NOT killed == a real test-coverage gap ("survivor").

Spec format (JSON array of objects):
  {"label", "file", "test", "needle", "replacement"}

Run:  python scripts/mutation_runner.py [spec.json] [extra test globs ...]
Default spec: scripts/mutation_specs/pipeline_safety.json
"""
from __future__ import annotations

import glob
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _read(path: Path, encoding: str) -> str:
    return path.read_text(encoding=encoding, errors="surrogateescape")


def _write(path: Path, text: str, encoding: str) -> None:
    path.write_text(text, encoding=encoding, errors="surrogateescape")


def detect_encoding(path: Path) -> str:
    """UTF-8 by default; fall back to GBK for the one GBK source file."""
    try:
        path.read_text(encoding="utf-8", errors="strict")
        return "utf-8"
    except UnicodeDecodeError:
        return "gbk"


def run_test(test_file: Path) -> bool:
    """True if the test PASSES (survivor), False if FAILS (killed)."""
    res = subprocess.run(
        [sys.executable, "-m", "pytest", str(test_file), "-q"],
        cwd=REPO, capture_output=True, text=True, timeout=900,
    )
    return res.returncode == 0


def baseline(spec):
    """Return the set of spec entries whose target test is RED at baseline.

    Mutation testing is only meaningful against a GREEN baseline, so a test
    that is already red (for reasons unrelated to our mutations) is skipped.
    """
    red = []
    for m in spec:
        tf = REPO / m["test"]
        if not tf.exists():
            print(f"[SKIP] test file missing: {m['test']}")
            red.append(m)
            continue
        enc = detect_encoding(tf)
        _read(tf, enc)  # touch
        if not run_test(tf):
            print(f"[BASELINE RED] {m['test']} -- skipping mutations for this target")
            red.append(m)
    return red


def main() -> int:
    spec_path = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO / "scripts/mutation_specs/pipeline_safety.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    print(f"Loaded {len(spec)} mutations from {spec_path.relative_to(REPO)}")

    # Dedup target files for the git safety net.
    target_files = sorted({REPO / m["file"] for m in spec})

    if red := baseline(spec):
        print(f"\n{len(red)} target(s) skipped (baseline red): {sorted({m['test'] for m in red})}")

    enc_of = {p: detect_encoding(p) for p in target_files}
    survivors = []
    skipped = set()
    try:
        for m in spec:
            if m in red:
                skipped.add(m["label"])
                print(f"[SKIP] {m['label']:<52} -> baseline red")
                continue
            fpath = REPO / m["file"]
            tfpath = REPO / m["test"]
            enc = enc_of[fpath]

            if not tfpath.exists():
                print(f"[SKIP] {m['label']:<52} -> test file missing")
                continue

            pristine = _read(fpath, enc)
            backup = fpath.with_suffix(fpath.suffix + ".mut.bak")
            _write(backup, pristine, enc)  # pristine backup BEFORE mutating

            assert pristine.count(m["needle"]) == 1, (
                f"needle not unique (count={pristine.count(m['needle'])}) for: {m['label']}"
            )
            mutated = pristine.replace(m["needle"], m["replacement"])
            try:
                _write(fpath, mutated, enc)
                passed = run_test(tfpath)
            finally:
                _write(fpath, pristine, enc)  # restore pristine

            outcome = "SURVIVOR (gap!)" if passed else "killed"
            if passed:
                survivors.append(m["label"])
            print(f"[{'PASS' if passed else 'FAIL'}] {m['label']:<52} -> {outcome}")
    finally:
        for p in target_files:
            if p.with_suffix(p.suffix + ".mut.bak").exists():
                p.with_suffix(p.suffix + ".mut.bak").unlink()
        # Final safety net: guarantee pristine source even if a run hung.
        subprocess.run(["git", "checkout", "--"] + [str(p) for p in target_files],
                       cwd=REPO, capture_output=True, text=True)

    print("\n=== SUMMARY ===")
    for m in spec:
        if m["label"] in skipped:
            tag = "skipped"
        elif m["label"] in survivors:
            tag = "SURVIVO"
        else:
            tag = "killed"
        print(f"  {tag:<7} {m['label']}")

    if survivors:
        print(f"\n{len(survivors)} SURVIVOR(S) -> need better tests:")
        for s in survivors:
            print(f"   - {s}")
        return 1
    print("ALL MUTATIONS KILLED -- no uncovered defect in these targets.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
