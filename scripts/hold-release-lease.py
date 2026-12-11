"""Hold the database locks shared with production recovery."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import signal
import sys
import time


PACKAGE = Path("/usr/local/libexec/sc-recovery-5f4ba45-v2")
APP = Path("/opt/soulcuts")
RECONCILIATION_LEASE_BUSY = "reconciliation_lease_busy"
LEASE_ACQUISITION_RETRY_SECONDS = 45
LEASE_ACQUISITION_RETRY_INTERVAL_SECONDS = 2
SAFE_FAILURE_CODES = frozenset({
    "invalid_lease_owner_or_duration",
    "invalid_lease_release",
    "docker_override_refused",
    "wrong_postgres_service",
    "wrong_release_database",
    RECONCILIATION_LEASE_BUSY,
    "top_cache_lease_busy",
    "top_cache_lease_lost",
    "proof_lease_timeout",
})
SAFE_TRACE_FILES = frozenset({
    "hold-release-lease.py", "controller.py", "paired_offline.py", "root_guard.py",
})


def failure_code(error):
    reason = error.args[0] if error.args else None
    if isinstance(reason, str) and reason in SAFE_FAILURE_CODES:
        return reason
    sqlstate = getattr(error, "sqlstate", None)
    if isinstance(sqlstate, str) and re.fullmatch(r"[0-9A-Z]{5}", sqlstate):
        return f"database_sqlstate_{sqlstate}"
    error_name = type(error).__name__
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,63}", error_name):
        frames = []
        trace = error.__traceback__
        while trace:
            name = Path(trace.tb_frame.f_code.co_filename).name
            if name in SAFE_TRACE_FILES:
                frames.append(f"{name.removesuffix('.py').replace('-', '_')}_{trace.tb_lineno}")
            trace = trace.tb_next
        origin = "_".join(frames[-2:])
        return f"exception_{error_name}_{origin}" if origin else f"exception_{error_name}"
    return "lease_unknown_error"


def stop(_signum, _frame):
    raise InterruptedError


def acquire_lease(stack, lease_factory, argv, seconds):
    deadline = time.monotonic() + LEASE_ACQUISITION_RETRY_SECONDS
    while True:
        try:
            lease = stack.enter_context(lease_factory(argv, seconds=seconds))
        except RuntimeError as error:
            if error.args != (RECONCILIATION_LEASE_BUSY,):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(LEASE_ACQUISITION_RETRY_INTERVAL_SECONDS, remaining))
            if time.monotonic() >= deadline:
                raise
        else:
            return lease


def hold(args):
    if not 30 <= args.seconds <= 1800 or os.geteuid() == 0:
        raise RuntimeError("invalid_lease_owner_or_duration")
    if args.release.resolve(strict=True).parent != APP / "releases":
        raise RuntimeError("invalid_lease_release")
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        raise RuntimeError("docker_override_refused")
    sys.path.insert(0, str(PACKAGE))
    from controller import Lease, command
    from paired_offline import START_US, TOP_LOCK, TOP_LOCK_SQL, assert_live_paired_lease
    from root_guard import DOCKER

    pg, = json.loads(command([*DOCKER, "inspect", "soulcuts-postgres-1"]))
    labels = pg["Config"]["Labels"]
    if (not pg["State"]["Running"] or labels.get("com.docker.compose.project") != "soulcuts"
            or labels.get("com.docker.compose.service") != "postgres"):
        raise RuntimeError("wrong_postgres_service")
    argv = [*DOCKER, "exec", "-i", pg["Id"], "sh", "-ec",
            'exec psql -XqAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"']
    for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, stop)
    with ExitStack() as lease_stack:
        lease = acquire_lease(lease_stack, Lease, argv, args.seconds)
        deadline = time.monotonic() + args.seconds
        lease.query("ROLLBACK;")
        if lease.query("SELECT current_database();") != "barbershop_platform":
            raise RuntimeError("wrong_release_database")
        if lease.query(f"SELECT pg_try_advisory_lock({TOP_LOCK}::bigint);") != "t":
            raise RuntimeError("top_cache_lease_busy")
        started = lease.query(f"SELECT {START_US} FROM pg_stat_activity WHERE pid=pg_backend_pid();")
        lease.check()
        assert_live_paired_lease(pg["Id"], int(lease.pid), started)
        print(f"CUTOVER_LEASE_PID={lease.pid} CUTOVER_LEASE_START_US={started}", flush=True)
        while time.monotonic() + 5 < deadline:
            time.sleep(3)
            lease.check()
            if lease.query(
                "SELECT count(*) FROM pg_locks l WHERE l.pid=pg_backend_pid() AND l.locktype='advisory'"
                f" AND l.granted AND l.mode='ExclusiveLock' AND {TOP_LOCK_SQL};"
            ) != "1":
                raise RuntimeError("top_cache_lease_lost")
    print("Release lease expired", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--seconds", type=int, default=900)
    try:
        hold(parser.parse_args())
    except InterruptedError:
        print("Release lease closed", flush=True)
    except Exception as error:
        print(f"LEASE_FAILURE={failure_code(error)}", file=sys.stderr, flush=True)
        raise SystemExit("Release lease refused or lost; no deployment command was run") from None
