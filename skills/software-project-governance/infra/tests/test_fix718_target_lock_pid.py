"""FIX-718 — target locks whose holder PID is gone are taken over immediately.

A ``TargetLock`` lockfile whose recorded PID no longer exists on this machine
is stale at once (force-killed holder recovery); a live PID (including a PID
reused by another process) keeps the existing 600s mtime rule.  The liveness
probe must not signal the process.
"""

import contextlib
import errno
import os
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import governance_store as gs  # noqa: E402


@contextlib.contextmanager
def _posix_platform():
    """Force the POSIX probe branch so the error faces run on Windows too."""
    if os.name == "nt":
        with mock.patch.object(gs.os, "name", "posix"):
            yield
    else:
        yield


class TargetLockPidExpiryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.target = self.tmp / "plan-tracker.md"
        self.target.write_text("content", encoding="utf-8")
        self.lock_path = gs.TargetLock.path_for(self.target)

    def _write_lock(self, text):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path.write_text(text, encoding="ascii")
        return self.lock_path

    def _dead_pid(self):
        for _ in range(5):
            proc = subprocess.Popen([sys.executable, "-c", "pass"])
            proc.wait(timeout=30)
            if not gs._pid_exists(proc.pid):
                return proc.pid
        self.fail("could not observe a reaped dead PID")

    def _live_process(self):
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"])

        def stop():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=10)

        self.addCleanup(stop)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not gs._pid_exists(proc.pid):
            time.sleep(0.01)
        self.assertTrue(gs._pid_exists(proc.pid))
        return proc

    def test_dead_holder_pid_is_taken_over_immediately(self):
        dead = self._dead_pid()
        self.assertFalse(gs._pid_exists(dead))
        lock = self._write_lock(str(dead))
        # Fresh mtime: only the missing PID can make this lock stale.
        self.assertLess(time.time() - lock.stat().st_mtime,
                        gs._LOCK_STALE_SECONDS)
        with gs.TargetLock(self.target, timeout_seconds=0.5) as held:
            self.assertTrue(held._acquired)
            self.assertEqual(lock.read_text(encoding="ascii"),
                             str(os.getpid()))
        self.assertFalse(lock.exists())

    def test_live_holder_pid_keeps_the_600s_mtime_rule(self):
        proc = self._live_process()
        lock = self._write_lock(str(proc.pid))
        probe = gs.TargetLock(self.target, timeout_seconds=0.1)
        self.assertFalse(probe._stale())
        self.assertEqual(lock.read_text(encoding="ascii"), str(proc.pid))
        with self.assertRaises(gs.StoreError) as caught:
            with gs.TargetLock(self.target, timeout_seconds=0.2):
                pass
        self.assertEqual(caught.exception.payload["code"], "lock_contention")
        self.assertTrue(lock.exists())
        self.assertEqual(lock.read_text(encoding="ascii"), str(proc.pid))
        # A live PID past 600s still follows the existing mtime takeover.
        old = time.time() - (gs._LOCK_STALE_SECONDS + 60)
        os.utime(lock, (old, old))
        with gs.TargetLock(self.target, timeout_seconds=1.0) as held:
            self.assertTrue(held._acquired)
            self.assertEqual(lock.read_text(encoding="ascii"),
                             str(os.getpid()))

    def test_pid_probe_is_read_only(self):
        dead = self._dead_pid()
        with mock.patch.object(gs.os, "kill",
                               side_effect=AssertionError("signal sent")):
            self.assertTrue(gs._pid_exists(os.getpid()))
            self.assertFalse(gs._pid_exists(dead))
            self.assertFalse(gs._pid_exists(0))
            self.assertFalse(gs._pid_exists(-1))

    def test_unreadable_or_partial_pid_falls_back_to_mtime_rule(self):
        lock = self._write_lock("held")
        probe = gs.TargetLock(self.target, timeout_seconds=0.1)
        self.assertFalse(probe._stale())
        with self.assertRaises(gs.StoreError) as caught:
            with gs.TargetLock(self.target, timeout_seconds=0.2):
                pass
        self.assertEqual(caught.exception.payload["code"], "lock_contention")
        self._write_lock("")
        self.assertFalse(probe._stale())
        old = time.time() - (gs._LOCK_STALE_SECONDS + 60)
        os.utime(lock, (old, old))
        with gs.TargetLock(self.target, timeout_seconds=1.0) as held:
            self.assertTrue(held._acquired)

    def _assert_probe_failure_keeps_lock(self, dead, fake_stat, fake_run=None):
        patches = [mock.patch.object(gs.os, "stat", side_effect=fake_stat)]
        if fake_run is not None:
            patches.append(mock.patch.object(gs.subprocess, "run", fake_run))
        with contextlib.ExitStack() as stack:
            stack.enter_context(_posix_platform())
            for patch in patches:
                stack.enter_context(patch)
            self.assertTrue(gs._pid_exists(dead))
            lock = self._write_lock(str(dead))
            probe = gs.TargetLock(self.target, timeout_seconds=0.1)
            self.assertFalse(probe._stale())
            self.assertEqual(lock.read_text(encoding="ascii"), str(dead))
            with self.assertRaises(gs.StoreError) as caught:
                with gs.TargetLock(self.target, timeout_seconds=0.2):
                    pass
            self.assertEqual(caught.exception.payload["code"],
                             "lock_contention")
            self.assertTrue(lock.exists())
            self.assertEqual(lock.read_text(encoding="ascii"), str(dead))

    def test_proc_permission_and_eio_fail_closed(self):
        dead = self._dead_pid()
        real_stat = gs.os.stat
        proc_dir = types.SimpleNamespace(st_mode=stat.S_IFDIR)
        entry = "%s/%s" % (gs._PROC_ROOT.rstrip("/"), dead)
        cases = (
            ("proc-entry-permission", False,
             PermissionError(errno.EACCES, "Permission denied", entry)),
            ("proc-entry-eio", False,
             OSError(errno.EIO, "Input/output error", entry)),
            ("proc-root-permission", True,
             PermissionError(errno.EACCES, "Permission denied",
                             gs._PROC_ROOT)),
            ("proc-root-eio", True,
             OSError(errno.EIO, "Input/output error", gs._PROC_ROOT)),
        )
        for name, root_fails, error in cases:
            with self.subTest(case=name):
                def fake_stat(path, *args, _error=error, _root_fails=root_fails,
                              **kwargs):
                    text = str(path).replace("\\", "/")
                    if text == gs._PROC_ROOT:
                        if _root_fails:
                            raise _error
                        return proc_dir
                    if text == entry:
                        raise _error
                    return real_stat(path, *args, **kwargs)

                self._assert_probe_failure_keeps_lock(dead, fake_stat)

    def test_ps_fallback_failures_fail_closed(self):
        dead = self._dead_pid()
        real_stat = gs.os.stat

        def no_proc_stat(path, *args, **kwargs):
            if str(path).replace("\\", "/") == gs._PROC_ROOT:
                raise FileNotFoundError(errno.ENOENT, "No such file",
                                        gs._PROC_ROOT)
            return real_stat(path, *args, **kwargs)

        failures = (
            ("permission", PermissionError(errno.EACCES, "denied", "ps")),
            ("missing-ps", FileNotFoundError(errno.ENOENT, "No such file",
                                             "ps")),
            ("timeout", subprocess.TimeoutExpired(["ps"], 5)),
            ("exit-2", subprocess.CompletedProcess(["ps"], 2, b"", b"error")),
        )
        for name, outcome in failures:
            with self.subTest(case=name):
                if isinstance(outcome, BaseException):
                    fake_run = mock.Mock(side_effect=outcome)
                else:
                    fake_run = mock.Mock(return_value=outcome)
                self._assert_probe_failure_keeps_lock(
                    dead, no_proc_stat, fake_run=fake_run)

    def test_ps_fallback_missing_process_is_clear_absence(self):
        dead = self._dead_pid()
        real_stat = gs.os.stat

        def no_proc_stat(path, *args, **kwargs):
            if str(path).replace("\\", "/") == gs._PROC_ROOT:
                raise FileNotFoundError(errno.ENOENT, "No such file",
                                        gs._PROC_ROOT)
            return real_stat(path, *args, **kwargs)

        missing = subprocess.CompletedProcess(["ps"], 1, b"", b"")
        with _posix_platform(), \
             mock.patch.object(gs.os, "stat", side_effect=no_proc_stat), \
             mock.patch.object(gs.subprocess, "run", return_value=missing):
            self.assertFalse(gs._pid_exists(dead))
            self._write_lock(str(dead))
            with gs.TargetLock(self.target, timeout_seconds=0.5) as held:
                self.assertTrue(held._acquired)


if __name__ == "__main__":
    unittest.main()
