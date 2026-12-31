"""Runs a test and leaves its result where everybody can read it: an annotation of the run on GitHub (its logs need an account).

    python tests/ci_report.py NAME program arguments...
"""
import subprocess
import sys
import time


def tell(kind, name, text):
    text = text[:3900].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
    print(f"::{kind} title={name}::{text}", flush=True)


name, t0, lines = sys.argv[1], time.time(), []
p = subprocess.Popen(sys.argv[2:], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
for line in p.stdout:
    print(line, end="", flush=True)
    lines.append(line.rstrip())
code = p.wait()
good, bad = sum(x.startswith("PASS ") for x in lines), [x for x in lines if x.startswith("FAIL ")]
tail = "" if good and not bad and not code else "\n" + "\n".join(x for x in lines if not x.startswith(("PASS ", "FAIL ")))[-1500:]
tell("notice", name, f"{good} passed, {len(bad)} failed, exit code {code}, {time.time() - t0:.0f} s{tail}")
for i in range(0, min(len(bad), 24), 4):
    tell("error", name, "\n".join(x[:900] for x in bad[i:i + 4]))
sys.exit(1 if bad or code else 0)
