"""Passive inbound sensor + total-network estimator.

Most nodes never accept inbound connections, so no crawler can reach them. The
only way to see them is when THEY connect to us. Every node keeps a fixed number
of outbound slots (Knots/Core: 8 full-relay + 2 block-relay-only = 10) spread
over the reachable set, so a reachable node receives on average

    inbound_from_hidden ≈ hidden_nodes × OUTBOUND_SLOTS / reachable_nodes

Solving for hidden_nodes from what our own node sees gives an estimate of the
non-listening part of the network (the same idea Luke Dashjr uses with his
listening nodes). It is a floor-ish estimate: a long-uptime, well-advertised node
gets close to the average; a freshly restarted one under-samples.

Fork membership is decided BY CHAIN, not by user agent: a peer only counts if it
has announced headers on our chain (synced_headers within MAX_LAG of our tip).
Mainnet SHA256d peers never get there (their headers fail our PoW).

Samples are appended to a JSONL log (one line per sample) by `record`, run from
a short systemd timer; `estimate` reads the window and is used by the census.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import statistics
import sys
import time
from typing import Iterable, List, Optional

OUTBOUND_SLOTS = 10          # 8 full-relay + 2 block-relay-only
MAX_LAG = 144                # synced_headers must be within a day of our tip
MIN_CONNECTED_S = 120        # ignore peers still in the handshake/probe phase


def _host(addr: str) -> str:
    if addr.startswith("["):
        return addr[1:].split("]", 1)[0]
    if addr.count(":") == 1:
        return addr.rsplit(":", 1)[0]
    return addr


def _public(host: str) -> bool:
    if host.endswith(".onion") or host.endswith(".i2p"):
        return True
    try:
        a = ipaddress.ip_address(host)
        return not (a.is_private or a.is_loopback or a.is_link_local)
    except ValueError:
        return False


def fork_inbound(peers: list, now: Optional[int] = None) -> List[dict]:
    """Inbound peers verified to follow our chain."""
    now = now or int(time.time())
    tip = max((p.get("synced_headers", -1) for p in peers), default=-1)
    out = []
    for p in peers:
        if not p.get("inbound"):
            continue
        if tip < 0 or p.get("synced_headers", -1) < tip - MAX_LAG:
            continue
        if now - int(p.get("conntime", now)) < MIN_CONNECTED_S:
            continue
        host = _host(p.get("addr", ""))
        out.append({
            "host": host,
            # Tor inbound arrives from 127.0.0.1: a real connection, but no identity.
            "id": host if _public(host) else None,
            "net": p.get("network"),
            "sub": p.get("subver"),
            "since": int(p.get("conntime", now)),
        })
    return out


def record(peers: list, path: str, now: Optional[int] = None) -> dict:
    now = now or int(time.time())
    rows = fork_inbound(peers, now)
    line = {"t": now, "n": len(rows), "peers": rows}
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(line, separators=(",", ":")) + "\n")
    return line


def load(path: str, since: int) -> List[dict]:
    out = []
    try:
        with open(path) as f:
            for ln in f:
                try:
                    s = json.loads(ln)
                except ValueError:
                    continue
                if s.get("t", 0) >= since:
                    out.append(s)
    except FileNotFoundError:
        pass
    return out


def prune(path: str, keep_days: int = 30, now: Optional[int] = None) -> None:
    now = now or int(time.time())
    keep = load(path, now - keep_days * 86400)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        for s in keep:
            f.write(json.dumps(s, separators=(",", ":")) + "\n")
    os.replace(tmp, path)


def estimate(path: str, reachable_hosts: Iterable[str], reachable: int,
             now: Optional[int] = None, window_h: int = 24,
             unique_days: int = 7) -> dict:
    """Estimate the non-listening part of the network from logged samples."""
    now = now or int(time.time())
    reach = set(reachable_hosts)
    win = load(path, now - window_h * 3600)

    # Hidden inbound per sample: drop peers that are themselves reachable nodes
    # (they are already counted). Tor inbound (no identity) is kept as hidden.
    per_sample = [sum(1 for p in s["peers"] if not (p.get("id") and p["id"] in reach))
                  for s in win]
    current = per_sample[-1] if per_sample else 0
    typical = statistics.median(per_sample) if per_sample else 0
    hidden_est = round(typical * reachable / OUTBOUND_SLOTS) if reachable else 0

    # Distinct non-listening identities seen over a longer window (hard evidence).
    uniq = set()
    for s in load(path, now - unique_days * 86400):
        for p in s["peers"]:
            if p.get("id") and p["id"] not in reach:
                uniq.add(p["id"])

    hidden = max(hidden_est, len(uniq))
    return {
        "method": "inbound sampling",
        "outbound_slots": OUTBOUND_SLOTS,
        "window_hours": window_h,
        "samples": len(per_sample),
        "inbound_now": current,
        "inbound_median": typical,
        "hidden_estimate": hidden_est,
        "unique_seen": len(uniq),
        "unique_days": unique_days,
        "hidden": hidden,
        "total": reachable + hidden,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="knots_network_crawler.sensor")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record", help="read getpeerinfo JSON on stdin, append a sample")
    r.add_argument("--log", required=True)
    r.add_argument("--keep-days", type=int, default=30)
    e = sub.add_parser("estimate", help="print the estimate for a reachable count")
    e.add_argument("--log", required=True)
    e.add_argument("--reachable", type=int, required=True)
    a = ap.parse_args(argv)

    if a.cmd == "record":
        line = record(json.load(sys.stdin), a.log)
        if line["t"] % 86400 < 600:      # once a day, trim the log
            prune(a.log, a.keep_days)
        print(f"{line['n']} fork inbound")
    else:
        print(json.dumps(estimate(a.log, [], a.reachable), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
