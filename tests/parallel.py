"""The whole suite, with each test file in a process of its own and some of them at the same time: python -m tests.parallel [--jobs N]

The same tests as "python -m unittest discover -s tests -t .", which is the reference: this one is only quicker (most of the time goes in waiting for
processes and sockets). Prints one line for each file that fails, with what it said, and at the end the totals. Exit code 0 only if everything passed.

Standard library only.
"""

import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
_RAN = re.compile(r"^Ran (\d+) tests? in", re.MULTILINE)
_COUNT = re.compile(r"(failures|errors|skipped)=(\d+)")


def _run(module: str) -> "tuple[str, int, str, float]":
    started = time.monotonic()
    done = subprocess.run([sys.executable, "-m", "unittest", module], cwd=HERE.parent, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return module, done.returncode, done.stdout, time.monotonic() - started


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.parallel", description="The whole suite, several test files at the same time.")
    parser.add_argument("--jobs", type=int, default=max(2, min(6, (os.cpu_count() or 2) // 2)), help="how many test files at the same time")
    options = parser.parse_args()
    files = sorted(HERE.glob("test_*.py"), key=lambda path: path.stat().st_size, reverse=True)  # the long ones first
    started, ran, skipped, failed = time.monotonic(), 0, 0, []
    with concurrent.futures.ThreadPoolExecutor(max(1, options.jobs)) as pool:
        for module, code, output, seconds in pool.map(_run, [f"tests.{path.stem}" for path in files]):
            found = _RAN.search(output)
            counts = dict(_COUNT.findall(output.rstrip().rpartition("\n")[2]))
            ran, skipped = ran + (int(found[1]) if found else 0), skipped + int(counts.get("skipped", 0))
            # Exit code 5 is "no tests ran" of newer Pythons: a file whose tests are all skipped for the machine is no failure.
            if code and not (code == 5 and found):
                failed.append(module)
                print(f"FAILED {module} ({seconds:.0f} s)\n{output}", flush=True)
    print(f"Ran {ran} tests of {len(files)} files in {time.monotonic() - started:.0f} s, {skipped} skipped")
    print("FAILED: " + ", ".join(failed) if failed else "OK")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
