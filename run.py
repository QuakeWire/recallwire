"""One-command pipeline: collect the feeds, then rebuild the site.

    python3 run.py            # collect (seed on first run) + build
    python3 run.py --no-collect   # rebuild from the existing store only
"""
import subprocess
import sys
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def run(script, *extra):
    cmd = [sys.executable, os.path.join(HERE, script), *extra]
    print("+", " ".join(cmd))
    subprocess.run(cmd, check=True)


if __name__ == "__main__":
    if "--no-collect" not in sys.argv:
        run("collect.py")
    run("build.py")
