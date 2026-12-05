"""Self-bootstrap venv helpers for the skill's CLI entry script.

The entry script keeps its venv in a per-user cache dir, never inside the
skill install dir, because:

  - read-only installs can't create a directory there at all;
  - a mirror/content-copy (e.g. VS Code's agentPlugins mirror) wipes or
    de-chmods the tree on every refresh, destroying the venv;
  - the same install tree used from both WSL and native Windows (or copied
    between machines) would end up with one OS's binaries under a venv the
    other OS tries to run.

A small health-probe metadata file stamped into the venv lets a stale (old
requirements.txt) or foreign (different OS/interpreter) venv be detected and
rebuilt from scratch rather than silently misused.
"""

import hashlib
import json
import os
import platform
import shutil
import sys

_META_FILENAME = ".bootstrap-meta.json"


def platform_tag():
    """Short tag identifying the OS + CPU + interpreter ABI a venv was built for.

    Used both to key the venv dir (so e.g. WSL and native Windows never
    collide even if the cache root itself is shared, say via an overridden
    env var pointing at a synced folder) and, via the health-probe metadata,
    to detect a venv built under a different OS/interpreter.
    """
    return "{}-{}-py{}.{}".format(
        sys.platform,
        platform.machine().lower() or "unknown",
        sys.version_info.major,
        sys.version_info.minor,
    )


def venv_python(venv_dir):
    """Path to the venv's python executable (platform-dependent layout)."""
    if os.name == "nt":
        return os.path.join(venv_dir, "Scripts", "python.exe")
    return os.path.join(venv_dir, "bin", "python")


def _meta_path(venv_dir):
    return os.path.join(venv_dir, _META_FILENAME)


def _requirements_hash(requirements_path):
    try:
        with open(requirements_path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest()


def _read_meta(venv_dir):
    try:
        with open(_meta_path(venv_dir), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def mark_healthy(venv_dir, requirements_path, tag=None):
    """Stamp ``venv_dir`` with the current OS/interpreter/requirements fingerprint.

    Call this once a venv's dependencies are known-good, so the next run's
    ``is_venv_healthy`` can tell a fresh, correctly-installed venv apart from
    a stale or foreign one. ``tag`` overrides ``platform_tag()``; pass the
    launcher's tag when stamping from inside a venv built with another Python.
    """
    meta = {
        "platform_tag": tag or platform_tag(),
        "requirements_hash": _requirements_hash(requirements_path),
    }
    with open(_meta_path(venv_dir), "w", encoding="utf-8") as fh:
        json.dump(meta, fh)


def is_venv_healthy(venv_dir, requirements_path):
    """True if ``venv_dir`` has a usable interpreter and matches the current context.

    False (treat as stale/foreign, needs a rebuild) covers: no venv yet, no
    health-probe metadata at all (e.g. a legacy venv predating this helper),
    a venv built for a different OS/interpreter, or one whose requirements.txt
    has changed since it was last installed.
    """
    if not os.path.exists(venv_python(venv_dir)):
        return False
    meta = _read_meta(venv_dir)
    if not meta:
        return False
    if meta.get("platform_tag") != platform_tag():
        return False
    return meta.get("requirements_hash") == _requirements_hash(requirements_path)


def _lock_path(venv_dir):
    # Sibling of the venv, not inside it, so the rmtree below never removes it.
    return venv_dir + ".lock"


class _BuildLock(object):
    """Exclusive, blocking, inter-process lock serialising builds of one venv.

    Released by the OS when the holder dies, so a crashed build never leaves
    a stale lock behind.
    """

    def __init__(self, path, label):
        self._path = path
        self._label = label
        self._fh = None

    def __enter__(self):
        parent = os.path.dirname(self._path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._fh = open(self._path, "a+b")
        if os.name == "nt":
            self._lock_windows()
        else:
            import fcntl

            try:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self._announce_wait()
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def _lock_windows(self):
        import msvcrt
        import time

        announced = False
        while True:
            self._fh.seek(0)
            try:
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if not announced:
                    self._announce_wait()
                    announced = True
                time.sleep(0.5)

    def _announce_wait(self):
        sys.stderr.write(
            "{}: waiting for another process to finish setting up the virtualenv...\n".format(
                self._label
            )
        )

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt

                self._fh.seek(0)
                try:
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()
        return False


_PROBE = "import sys, venv, ensurepip; print('%d.%d' % sys.version_info[:2])"


def _run(cmd, timeout):
    import subprocess

    try:
        out = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.decode("utf-8", "replace").strip()


def _works(cmd, wanted):
    # pyenv shims and Debian's split-out venv module can both fake
    # availability, so run the candidate and check it can build a venv.
    return _run(cmd + ["-c", _PROBE], 30) == wanted


def _uv_python(uv, wanted):
    path = _run([uv, "python", "find", "--no-project", wanted], 30)
    if path and _works([path], wanted):
        return [path]
    return None


def find_python(versions, label):
    """Command list for a Python whose version is in ``versions``, or None.

    ``versions`` is a sequence of ``(major, minor)`` tuples, most preferred
    first. Looks for the Windows ``py`` launcher (``py -3.14``),
    ``python3.14``-style executables on PATH and uv-managed interpreters. If
    none works and uv is installed, asks uv to download the most preferred
    version, the same way the bootstrap already downloads packages.
    """
    wanted_all = ["{}.{}".format(major, minor) for major, minor in versions]
    py = shutil.which("py") if os.name == "nt" else None
    uv = shutil.which("uv")
    for wanted in wanted_all:
        candidates = []
        if py:
            candidates.append([py, "-" + wanted])
        exe = shutil.which("python" + wanted)
        if exe:
            candidates.append([exe])
        for cmd in candidates:
            if _works(cmd, wanted):
                return _found(label, wanted, cmd)
    if uv:
        for wanted in wanted_all:
            cmd = _uv_python(uv, wanted)
            if cmd:
                return _found(label, wanted, cmd)
        wanted = wanted_all[0]
        sys.stderr.write("{}: installing Python {} with uv (one-time setup)...\n".format(label, wanted))
        if _run([uv, "python", "install", wanted], 600) is not None:
            cmd = _uv_python(uv, wanted)
            if cmd:
                return _found(label, wanted, cmd)
    return None


def _found(label, wanted, cmd):
    sys.stderr.write("{}: using Python {} ({})\n".format(label, wanted, " ".join(cmd)))
    return cmd


def rebuild_venv(venv_dir, requirements_path, label, pip_install, base_python=None):
    """(Re)create ``venv_dir`` from scratch and stamp fresh health-probe metadata.

    ``label`` is the CLI name used in progress/diagnostic messages.
    ``pip_install`` is called with the venv's python executable path and must
    install ``requirements_path`` into it (raises on failure).

    Holds an inter-process lock for the whole rebuild, so parallel first runs
    of the same CLI don't wipe each other's half-built venv: the loser waits,
    then finds the winner's venv healthy and reuses it.

    ``base_python`` is a command list for another interpreter to build the
    venv with (see ``find_python``); None uses the running interpreter.
    """
    with _BuildLock(_lock_path(venv_dir), label):
        if is_venv_healthy(venv_dir, requirements_path):
            return

        if os.path.exists(venv_dir):
            sys.stderr.write(
                "{}: discarding stale/foreign virtualenv at {}...\n".format(label, venv_dir)
            )
            try:
                shutil.rmtree(venv_dir)
            except OSError as exc:
                # Typically a file still in use by a running process (Windows
                # locks a running python.exe/.pyd). Building over a half-deleted
                # venv would corrupt it, so stop here instead.
                sys.stderr.write(
                    "{}: cannot remove stale virtualenv at {}: {}\n"
                    "Close any running '{}' processes (or delete that directory) and retry.\n".format(
                        label, venv_dir, exc, label
                    )
                )
                sys.exit(1)

        sys.stderr.write("{}: creating virtualenv (one-time setup)...\n".format(label))
        if base_python:
            import subprocess

            subprocess.check_call(base_python + ["-m", "venv", venv_dir], stdout=sys.stderr)
        else:
            import venv as _venv

            _venv.EnvBuilder(with_pip=True).create(venv_dir)
        pip_install(venv_python(venv_dir))
        mark_healthy(venv_dir, requirements_path)
