"""kinoapi's worker gate running our jobs too: ``python -m kinogo.gate trackers-crawl``.

worker_gate takes its jobs from worker_jobs.JOBS; ours are added to that dict before it starts, so its
supervisor switches them on and off from workers.<name> in config/kino.yml as it does its own.
"""

from __future__ import annotations

import sys

import worker_jobs  # kinoapi's (PYTHONPATH=/app/scripts)

from kinogo.jobs import JOBS

for name, job in JOBS.items():
    worker_jobs.JOBS.setdefault(name, job)

import worker_gate  # noqa: E402  (after the jobs are in)

if __name__ == "__main__":
    sys.exit(worker_gate.main())
