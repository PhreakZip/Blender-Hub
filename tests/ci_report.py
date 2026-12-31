"""Runs tests and leaves their results where everybody can read them: annotations of the run on GitHub (its logs need an account).

    python tests/ci_report.py NAME program arguments...
    python tests/ci_report.py NAME --each "part1 part2" program arguments...    (once per part, which comes last; one annotation for
                                                                                all: GitHub shows ten of a kind per step)
"""
import subprocess
import sys
import time


def tell(kind, name, text):
    text = text[:3900].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
    print(f"::{kind} title={name}::{text}", flush=True)


def run(cmd):
    """-> (did it pass, one line about it, what failed)"""
    t0, lines = time.time(), []
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    for line in p.stdout:
        print(line, end="", flush=True)
        lines.append(line.rstrip())
    code = p.wait()
    good, bad = sum(x.startswith("PASS ") for x in lines), [x[:900] for x in lines if x.startswith("FAIL ")]
    rest = [x for x in lines if not x.startswith(("PASS ", "FAIL "))]
    if code and not bad:
        bad = ["\n".join(rest)[-1800:]]
    return not bad and not code, f"{good} passed, {len(bad)} failed, {time.time() - t0:.0f} s" + ("" if good or bad else "\n" + "\n".join(rest)[-1500:]), bad


name, rest = sys.argv[1], sys.argv[2:]
parts = [None]
if rest[0] == "--each":
    parts, rest = rest[1].split(), rest[2:]
said, failed = [], []
for part in parts:
    ok, line, bad = run(rest + ([part] if part else []))
    said.append(f"{part}: {line}" if part else line)
    if not ok:
        failed.append((part or name, bad))
tell("notice", name, "\n".join(said))
for part, bad in failed[:9]:
    tell("error", part, "\n".join(bad))
if len(failed) > 9:
    tell("error", "and more", ", ".join(p for p, _ in failed[9:]))
sys.exit(bool(failed))
