"""Fleet poller (merged from Diag Agent)."""

from __future__ import annotations

import concurrent.futures
import json
import os
import subprocess

NODES = [
    "diag@10.20.0.1",
    "diag@10.20.0.2",
    "diag@10.20.0.3",
]
REMOTE_AGENT_COMMAND = os.environ.get(
    "WILDFIRE_REMOTE_AGENT",
    "/usr/local/bin/wildfire agent",
)


def default_nodes() -> list[str]:
    raw = os.environ.get("WILDFIRE_NODES", "")
    nodes = [item.strip() for item in raw.split(",") if item.strip()]
    return nodes or list(NODES)


def poll_node(target, remote_command: str = REMOTE_AGENT_COMMAND):
    cmd = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=5",
        target,
        remote_command,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        payload = json.loads(res.stdout) if res.stdout.strip() else {}
        return {"target": target, "exit_code": res.returncode, "report": payload}
    except Exception as exc:
        return {
            "target": target,
            "exit_code": 2,
            "report": {"overall_status": "ERROR", "error": str(exc)},
        }


def poll_fleet(nodes=None, remote_command: str = REMOTE_AGENT_COMMAND):
    targets = list(nodes) if nodes else default_nodes()
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(lambda n: poll_node(n, remote_command), targets))
    unhealthy = [
        r["target"] for r in results
        if r["report"].get("overall_status") not in ("OK", "DISABLED")
    ]
    return {"unhealthy_nodes": unhealthy, "nodes": results}
