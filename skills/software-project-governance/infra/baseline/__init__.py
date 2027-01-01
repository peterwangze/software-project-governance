"""FEAT-143 D0 baseline probes (0.104.0 governance-records phase 1).

Read-only instruments over an existing 0.103.x governance tree plus an
isolated write-amplification drill. No product read/write surface is
modified; probes write only caller-selected outputs (normally under
``.governance/materials/FEAT-143/``) or a caller-supplied temp directory.

Modules:
  read_chain          E1 read-chain token measurer, E3/E5 read-surface
                      measurements, G5 timing probe, CLI and compatibility
                      re-exports
  read_chain_cost     G4-P2-03 prerequisite check, DSH trace analyzer,
                      governance-action cost collection (E8/E9)
  read_chain_taskset  G6 read-chain comparison task set + deterministic
                      transcript scorer
  search_bench        T3 15-question public benchmark: frozen corpus /
                      per-file fingerprints, default-rollback-journal run,
                      holdout-set validation
  write_amp           T5 snapshot/diff productized + repeated write-
                      amplification drill (>=10 operations per class)
  inventory           side-ledger line counts/growth + cutover snapshot /
                      watermark volume + G1 reference scan + E10 surface
                      full-ledger check
  closeout            read-only closeout probe: master vs origin/master,
                      round branches/temp files, discovery scan
  installed_versions  host plugin-cache version inventory + old-version
                      ingest reconciliation count

Everything here is measurement scaffolding for D0. It is deliberately
stdlib-only at import time; optional zstandard is imported lazily by
``read_chain`` only when real DSH session traces are read.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import subprocess
import sys

PACKAGE_VERSION = "0.104.0-d0.1"
PROBE_SCHEMA = "baseline-probe/1"
PROBE_VERSIONS = {
    "read_chain": "baseline/read_chain.py@0.105.0-d6.1",
    "search_bench": "baseline/search_bench.py@0.104.0-d0.1",
    "write_amp": "baseline/write_amp.py@0.104.0-d0.1",
    "inventory": "baseline/inventory.py@0.104.0-d0.1",
    "closeout": "baseline/closeout.py@0.104.0-d0.1",
    "installed_versions": "baseline/installed_versions.py@0.104.0-d0.1",
    "d11_probe": "baseline/d11_probe.py@0.105.0-d11.1",
}

# Put the infra directory on sys.path so ``checks.injection_budget`` (the
# gate token-pricing leaf) is importable when a module is executed directly
# as ``python .../infra/baseline/<module>.py``.
_INFRA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _INFRA_DIR not in sys.path:
    sys.path.insert(0, _INFRA_DIR)


def utc_now():
    """UTC timestamp, second precision, trailing ``Z``."""
    return (
        datetime.datetime.now(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def utc_from_timestamp(ts):
    """Format an epoch second/nanosecond value as UTC ISO (seconds)."""
    if ts is None:
        return None
    value = float(ts)
    if value > 1e12:  # nanoseconds
        value = value / 1e9
    return (
        datetime.datetime.fromtimestamp(value, datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def parse_utc(text):
    """Parse an ISO-8601 timestamp (``Z`` or offset) into an epoch second."""
    raw = text.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path, payload):
    """Atomic UTF-8 JSON write with LF newlines; returns fingerprint info."""
    path = os.fspath(path)
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(tmp_path, path)
    return file_fingerprint(path)


def read_text(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def count_lines_text(text):
    """Physical line count (empty text = 0; unterminated last line counts)."""
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def count_lines_bytes(data):
    """Physical line count from raw bytes."""
    if not data:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


def text_stats(text):
    data = text.encode("utf-8")
    return {
        "bytes": len(data),
        "chars": len(text),
        "lines": count_lines_text(text),
    }


def price_text(text):
    """Price text with the gate function and the DSH host heuristic.

    The gate caliber is ``checks.injection_budget.estimate_surface_tokens``
    (CJK 1 tok/char, ASCII ceil(chars/4), other ceil(chars*2/5)); the host
    caliber mirrors DSH's ``ceil(chars/4)``. Both are recorded so reports
    stay comparable with gate and host accounting.
    """
    from checks.injection_budget import (  # noqa: PLC0415 — lazy leaf import
        estimate_surface_tokens,
        estimate_surface_tokens_host,
    )

    stats = text_stats(text)
    stats["tokens_gate"] = estimate_surface_tokens(text)
    stats["tokens_host"] = estimate_surface_tokens_host(text)
    return stats


def file_fingerprint(path, base=None):
    """Fingerprint of one file: bytes, lines, SHA-256 and optional mtime."""
    path = os.fspath(path)
    with open(path, "rb") as handle:
        data = handle.read()
    rel = os.path.relpath(path, base).replace("\\", "/") if base else path
    stat = os.stat(path)
    return {
        "path": rel,
        "bytes": len(data),
        "lines": count_lines_bytes(data),
        "sha256": sha256_bytes(data),
        "mtime_ns": stat.st_mtime_ns,
        "mtime_utc": utc_from_timestamp(stat.st_mtime),
    }


def run_capture(argv, cwd=None, timeout=180, env=None):
    """Run a subprocess read-only and return bytes + timing + exit status.

    The returned dict keeps raw ``stdout``/``stderr`` bytes for internal
    parsing; callers must not dump the whole object into JSON outputs.
    """
    import time

    started = time.perf_counter()
    proc = subprocess.run(
        list(argv),
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return {
        "argv": list(argv),
        "cwd": cwd,
        "exit_code": proc.returncode,
        "duration_ms": elapsed_ms,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
        "stdout_bytes": len(proc.stdout),
        "stderr_bytes": len(proc.stderr),
        "stdout_sha256": sha256_bytes(proc.stdout),
        "stderr_sha256": sha256_bytes(proc.stderr),
    }


def decode_output(data):
    return data.decode("utf-8", "replace")


def common_record(script_version):
    """Shared envelope fields for every probe output JSON."""
    return {
        "schema": PROBE_SCHEMA,
        "script_version": script_version,
        "package_version": PACKAGE_VERSION,
        "collected_at": utc_now(),
        "python": sys.version.split()[0],
    }


def ensure_console_utf8():
    """Best-effort UTF-8 console reconfiguration for Windows CLIs."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 — best-effort console hygiene
            pass
