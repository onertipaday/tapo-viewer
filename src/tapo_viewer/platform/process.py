"""Private runtime file writer and orphan-proof subprocess supervisor.

Security invariants:
- Runtime files (such as ephemeral go2rtc configs) are written strictly under
  ``runtime_dir()`` (never Dropbox) with ``0600`` permissions from creation
  via atomic replace.
- Child processes are spawned in their own session (``start_new_session=True``),
  arm Linux ``PR_SET_PDEATHSIG(SIGKILL)`` before exec so parent crashes cannot
  leave orphaned sidecars running, enforce a hard max-lifetime watchdog timer,
  and tear down the entire process group (``SIGTERM`` -> grace -> ``SIGKILL``)
  along with all registered private runtime files.
"""

from __future__ import annotations

import atexit
import ctypes
import logging
import os
import secrets
import signal
import subprocess
import sys
import threading
import weakref
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path

from tapo_viewer.platform.paths import assert_not_in_dropbox, runtime_dir

logger = logging.getLogger(__name__)

_PR_SET_PDEATHSIG = 1
_LIVE_SUBPROCESSES: weakref.WeakSet[ManagedSubprocess] = weakref.WeakSet()


def _cleanup_all_at_exit() -> None:
    for proc in list(_LIVE_SUBPROCESSES):
        try:
            proc.terminate(grace_seconds=0.5)
        except Exception:
            pass


atexit.register(_cleanup_all_at_exit)


def _validate_filename(name: str) -> str:
    if not name or "\x00" in name or "/" in name or "\\" in name or name in {".", ".."}:
        raise ValueError(f"Invalid private runtime filename: {name!r}")
    return name


def write_private_runtime_file(
    name: str,
    content: str,
    *,
    base_dir: Path | None = None,
) -> Path:
    """Atomically write ``content`` inside ``runtime_dir()`` with mode ``0600``.

    The file is created with ``0600`` permissions from the very first syscall
    (``O_CREAT | O_EXCL | O_NOFOLLOW``) and atomically swapped into place via
    ``os.replace``. Raises ``ValueError`` if the target directory is in Dropbox.
    """
    safe_name = _validate_filename(name)
    target_dir = base_dir if base_dir is not None else runtime_dir(create=True)
    assert_not_in_dropbox(target_dir)
    if base_dir is not None:
        target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(target_dir, 0o700)

    final_path = target_dir / safe_name
    tmp_path = target_dir / f".{safe_name}.{secrets.token_hex(8)}.tmp"
    encoded = content.encode("utf-8")

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW

    fd = os.open(tmp_path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, final_path)
        os.chmod(final_path, 0o600)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return final_path


def _make_linux_pdeathsig_preexec(parent_pid: int) -> Callable[[], None] | None:
    """Return a ``preexec_fn`` that sets ``PR_SET_PDEATHSIG(SIGKILL)`` on Linux."""
    if not sys.platform.startswith("linux"):
        return None

    def _preexec() -> None:
        try:
            libc = ctypes.CDLL("libc.so.6")
        except OSError:
            libc = ctypes.CDLL(None)
        libc.prctl(_PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0)
        # Close the fork-to-prctl race window: if parent already died, exit immediately.
        if os.getppid() != parent_pid:
            os._exit(1)

    return _preexec


class ManagedSubprocess:
    """Supervised subprocess with ``PR_SET_PDEATHSIG``, watchdog, and PGID teardown."""

    def __init__(
        self,
        argv: Sequence[str],
        *,
        max_lifetime_seconds: float | None = 660.0,
        grace_seconds: float = 2.0,
        cleanup_files: Iterable[Path] = (),
        env: Mapping[str, str] | None = None,
        cwd: Path | str | None = None,
        stdout: int | None = subprocess.PIPE,
        stderr: int | None = subprocess.PIPE,
        on_watchdog_kill: Callable[[], None] | None = None,
    ) -> None:
        if not argv:
            raise ValueError("argv must not be empty")
        self._argv = list(argv)
        self._max_lifetime_seconds = max_lifetime_seconds
        self._grace_seconds = max(0.05, float(grace_seconds))
        self._cleanup_files: list[Path] = [Path(p) for p in cleanup_files]
        self._env = dict(env) if env is not None else None
        self._cwd = str(cwd) if cwd is not None else None
        self._stdout = stdout
        self._stderr = stderr
        self._on_watchdog_kill = on_watchdog_kill

        self._lock = threading.RLock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._pgid: int | None = None
        self._watchdog: threading.Timer | None = None
        self._watchdog_fired: bool = False
        self._terminated: bool = False

    @property
    def pid(self) -> int | None:
        with self._lock:
            return self._proc.pid if self._proc is not None else None

    @property
    def pgid(self) -> int | None:
        with self._lock:
            return self._pgid

    @property
    def process(self) -> subprocess.Popen[bytes] | None:
        with self._lock:
            return self._proc

    @property
    def returncode(self) -> int | None:
        with self._lock:
            return self._proc.poll() if self._proc is not None else None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    @property
    def watchdog_fired(self) -> bool:
        with self._lock:
            return self._watchdog_fired

    def register_cleanup_file(self, path: Path) -> None:
        """Register an additional runtime file to delete on teardown."""
        with self._lock:
            self._cleanup_files.append(Path(path))

    def start(self) -> subprocess.Popen[bytes]:
        """Spawn the child process and arm the watchdog timer."""
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                raise RuntimeError("ManagedSubprocess is already running")

            self._terminated = False
            self._watchdog_fired = False
            parent_pid = os.getpid()
            preexec = _make_linux_pdeathsig_preexec(parent_pid)

            proc = subprocess.Popen(
                self._argv,
                stdin=subprocess.DEVNULL,
                stdout=self._stdout,
                stderr=self._stderr,
                env=self._env,
                cwd=self._cwd,
                start_new_session=True,
                preexec_fn=preexec,
                close_fds=True,
            )
            self._proc = proc
            # With start_new_session=True, child PID is also its new process-group ID.
            self._pgid = proc.pid
            _LIVE_SUBPROCESSES.add(self)

            if self._max_lifetime_seconds is not None and self._max_lifetime_seconds > 0:
                timer = threading.Timer(self._max_lifetime_seconds, self._handle_watchdog)
                timer.daemon = True
                timer.start()
                self._watchdog = timer

            return proc

    def _handle_watchdog(self) -> None:
        with self._lock:
            if self._terminated:
                return
            self._watchdog_fired = True
        logger.warning(
            "ManagedSubprocess pid=%s exceeded max lifetime (%.1fs); killing process group",
            self.pid,
            self._max_lifetime_seconds or 0.0,
        )
        self.terminate()
        if self._on_watchdog_kill is not None:
            try:
                self._on_watchdog_kill()
            except Exception:
                logger.exception("Error in ManagedSubprocess on_watchdog_kill callback")

    def _signal_group(self, pgid: int, sig: int) -> None:
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            pass
        except PermissionError as exc:
            logger.debug("killpg(%s, %s) failed: %s", pgid, sig, exc)

    def _cleanup_runtime_files(self) -> None:
        for path in self._cleanup_files:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.debug("Failed to unlink runtime file %s: %s", path, exc)

    def terminate(self, *, grace_seconds: float | None = None) -> int | None:
        """Stop child + entire process group (``SIGTERM`` -> grace -> ``SIGKILL``) and clean files."""
        grace = self._grace_seconds if grace_seconds is None else max(0.05, float(grace_seconds))
        with self._lock:
            self._terminated = True
            if self._watchdog is not None:
                self._watchdog.cancel()
                self._watchdog = None

            proc = self._proc
            pgid = self._pgid

        rc: int | None = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    if pgid is not None:
                        self._signal_group(pgid, signal.SIGTERM)
                    else:
                        proc.terminate()
                    try:
                        proc.wait(timeout=grace)
                    except subprocess.TimeoutExpired:
                        if pgid is not None:
                            self._signal_group(pgid, signal.SIGKILL)
                        else:
                            proc.kill()
                        proc.wait(timeout=5.0)
                else:
                    # Child exited already; ensure any surviving grandchildren in its PGID are stopped
                    # before final cleanup while PGID is still associated with this session.
                    if pgid is not None:
                        self._signal_group(pgid, signal.SIGKILL)
                    proc.wait(timeout=1.0)
                rc = proc.returncode
            finally:
                # Close pipes to avoid ResourceWarning / FD leaks.
                for pipe in (proc.stdout, proc.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except OSError:
                            pass

        self._cleanup_runtime_files()
        return rc

    def __enter__(self) -> ManagedSubprocess:
        self.start()
        return self

    def __exit__(self, *_exc_info) -> None:
        self.terminate()
