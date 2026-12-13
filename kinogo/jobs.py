"""Our workers, described as kinoapi's worker_jobs.JOBS describes theirs (kinogo.gate adds them to its list)."""

from __future__ import annotations

import sys
from typing import Any

JOBS: dict[str, dict[str, Any]] = {
    "trackers-crawl": {
        "name": "trackers-crawl",
        # cwd is the app's root: the package is found there
        "command": [sys.executable, "-m", "kinogo.crawl"],
        "args": [],
        "requires": [],
        "options": {},
    },
    "probes-inbox": {
        "name": "probes-inbox",
        "command": [sys.executable, "-m", "kinogo.inbox"],
        "args": [],
        "requires": [],
        "options": {},
    },
    "introdb-dump": {
        "name": "introdb-dump",
        "command": [sys.executable, "-m", "kinogo.introdb"],
        "args": [],
        "requires": [],
        # workers.introdb-dump: hours between looks at IntroDB's manifest (6), url of the dump's folder
        "options": {"hours": "INTRODB_DUMP_HOURS", "url": "INTRODB_DUMP_URL"},
    },
}
