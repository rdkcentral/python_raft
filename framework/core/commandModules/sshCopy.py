#!/usr/bin/env python3
#/* *****************************************************************************
# *
# * If not stated otherwise in this file or this component's LICENSE file the
# * following copyright and licenses apply:
# *
# * Copyright 2026 RDK Management
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# *
# http://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# *
#* ******************************************************************************
#*
#*   ** Project      : RAFT
#*   ** @addtogroup  : core.commandModules
#*   ** @date        : 30/12/2026
#*   **
#*   ** @brief : copies of files and folders over SSH
#*   **
#/* ******************************************************************************

import hashlib
import itertools
import os
import posixpath
import secrets
import stat
import sys
import tarfile
import threading
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field

import paramiko

from .consoleInterface import consoleError, consoleOpenError, consoleTimeoutError
from .steadyWork import steadyWork

CHUNK = 65536
# Seconds to wait for the box to remove what a failed copy left.
CLEAN_TIMEOUT = 15
# Seconds to wait to be told that the connection was lost, once something has failed.
LOST_TIMEOUT = 0.5
# Older kernels take no more than 128 KiB of arguments for one program.
ARGUMENTS_SIZE = 60000
# The programs a box may have to tell whether a file has changed, best first.
CHECKSUMS = {"sha256sum": hashlib.sha256, "md5sum": hashlib.md5}

# Functions for the scripts below. Every name reaches them as a quoted argument that starts with
# "/" or "./", so none is read as shell or as an option.
FUNCTIONS = b"""
no() { printf '%s\\n' "$1" >&2; exit 1; }
folder() {
    [ ! -d "$2" ] || return 0
    [ ! -e "$2" ] && [ ! -h "$2" ] || no "$2 exists and is not a folder"
    echo "missing $1"
}
file() {
    [ ! -d "$2" ] || no "$2 exists and is a folder"
    [ ! -f "$2" ] || [ -h "$2" ] || [ ! -r "$2" ] || echo "present $1"
}
one() {
    listed=$(ls -ldn "$1")
    echo $($sum <"$1") "${listed%% *}"
}
link() { [ ! -d "$2" ] || [ -h "$2" ] || no "$2 exists and is a folder"; }
"""


class _boxStopped(Exception):
    """The box takes no more. Its exit code and errors say why."""


@dataclass
class _plan:
    """What a copy puts where. Every path is that of the destination.

    Attributes:
        folders (list): Path and permissions of each folder, outer ones first. A folder above the
            copy itself has None for its permissions.
        files (list): Source, path and permissions of each file.
        links (list): What each link points to, and its path.
        size (int): Bytes in the files to copy, or None if not known.
    """
    folders: list = field(default_factory=list)
    files: list = field(default_factory=list)
    links: list = field(default_factory=list)
    size: int = None


def _quote(name: str) -> bytes:
    """Quote a name so that a shell takes it as it is, whatever is in it."""
    return b"'" + os.fsencode(name).replace(b"'", b"'\\''") + b"'"


def _call(function: str, index: int, path: str) -> bytes:
    return f"{function} {index} ".encode() + _quote(path) + b"\n"


def _batches(command: str, paths, last: bytes = b"") -> bytes:
    """Give all the paths to a command, in as many calls as it takes. The first to fail is the last."""
    calls, size = [], ARGUMENTS_SIZE
    for path in paths:
        quoted = _quote(path)
        size += len(quoted) + 1
        if size > ARGUMENTS_SIZE:
            calls.append([command.encode()])
            size = len(quoted) + 1
        calls[-1].append(quoted)
    return b"".join(b" ".join(call) + last + b" || exit 1\n" for call in calls)


def _setPermissions(modes) -> bytes:
    """Set permissions on the box, in the order given, with one call for each run of the same."""
    return b"".join(_batches(f"chmod {mode:o}", [path for path, _ in run])
                    for mode, run in itertools.groupby(modes, key=lambda each: each[1]))


def _permissions(listed: str) -> int:
    """Turn the permissions that ls shows, such as drwxr-xr-x, into a number."""
    mode = 0
    for place, letter in enumerate(listed[1:10]):
        if letter not in "-ST":
            mode |= 0o400 >> place
        if letter in "sStT":
            mode |= 0o4000 >> (place // 3)
    return mode


def _checksum(path: str, program: str, check) -> str:
    """Return the checksum of a file here. `check` is called often, and raises to stop it."""
    total = CHECKSUMS[program]()
    with open(path, "rb") as file:
        while data := file.read(CHUNK):
            check()
            total.update(data)
    return total.hexdigest()


def _outer(path: str, module) -> list:
    """Return the folders above a path, outermost first."""
    found = []
    while (path := module.dirname(path)) not in ("", ".", "/"):
        found.append(path)
        if module.dirname(path) == path:
            break
    return found[::-1]


@contextmanager
def _localFiles():
    """Report a failure on this computer as such, not as one of the connection."""
    try:
        yield
    except OSError as e:
        raise consoleError(f"on this computer: {e}") from e


class sshCopy:
    """One copy of a file or a folder, over the connection of an SSH console.

    The box needs a shell and tar, not an SFTP server. Each file is written beside its final name,
    and renamed once all of them have come whole.

    Args:
        console (sshConsole): The console.
        timeout (float): Time limit in seconds, or None.
        progress (callable): Called with the bytes copied and the bytes in all, or None.
        changed_only (bool): If True, files with the same content are not sent.
    """

    def __init__(self, console, timeout: float, progress, changed_only: bool) -> None:
        self._console = console
        self._timeout = timeout
        self._deadline = None if timeout is None else time.monotonic() + timeout
        self._progress = progress
        self._changedOnly = changed_only
        self._done = 0
        self._numbers = itertools.count()
        # Unlike any other copy's, so that two at once do not meet.
        self._mark = f".raft-{secrets.token_hex(4)}"
        self._process = None  # What is at work on the box.
        self._steady = steadyWork()

    def send(self, local: str, remote: str) -> list:
        """Copy to the box, and return the paths of the files that were sent."""
        with self._explained(local, remote):
            local = os.path.expanduser(os.fspath(local))
            remote = self._boxPath(os.fspath(remote))
            if remote.endswith("/"):
                remote = posixpath.join(remote, self._name(os.path.basename(os.path.abspath(local)), local))
            with _localFiles():
                plan = self._planLocal(local, remote)
            return self._do(lambda: self._sendPlan(plan))

    def fetch(self, remote: str, local: str) -> list:
        """Copy from the box, and return the paths of the files that were written."""
        with self._explained(remote, local):
            remote = self._boxPath(os.fspath(remote))
            local = os.path.expanduser(os.fspath(local))
            if local.endswith("/"):
                local = os.path.join(local, self._name(posixpath.basename(remote.rstrip("/")), remote))
            return self._do(lambda: self._fetchPlan(*self._planBox(remote, local), remote))

    def _do(self, work) -> list:
        """Do the work of a copy, and clean up after it, where no signal can interrupt it."""
        self._console._openTransport()
        return self._steady.do(work, CLEAN_TIMEOUT + 5)

    @contextmanager
    def _explained(self, source, target):
        """Say in each error which copy failed."""
        try:
            yield
        except consoleOpenError:
            raise
        except consoleTimeoutError as e:
            raise consoleTimeoutError(f"Copying [{source}] to [{target}] did not finish within {self._timeout} seconds") from e
        except (consoleError, OSError) as e:
            raise consoleError(f"Failed to copy [{source}] to [{target}] - {e}") from e

    @staticmethod
    def _boxPath(path: str) -> str:
        """Make a path start with "/" or "./", where the box starts in the home folder."""
        if path == "~" or path.startswith("~/"):
            path = path[2:]
        if "\0" in path:
            raise consoleError("a path cannot hold a zero byte")
        return path if path.startswith("/") else f"./{path}"

    @staticmethod
    def _name(name: str, path: str) -> str:
        if name in ("", ".", ".."):
            raise consoleError(f"[{path}] has no name of its own to use in the destination folder")
        return name

    # Running things on the box

    def _execute(self, command: bytes, work, timeout: float = None) -> tuple:
        """Run a command that says which process it is, and then do some work with its channel."""
        failures = []

        def begin(channel):
            # After whatever the files say that a shell reads as it starts.
            mark, said = self._mark.encode() + b" ", b""
            while mark not in said or b"\n" not in said.partition(mark)[2]:
                data = channel.recv(CHUNK)
                if not data:
                    return b""  # It did not start. The exit code and errors say why.
                said += data
            self._process = int(said.partition(mark)[2])
            try:
                return work(channel)
            except consoleError as e:
                failures.append(e)
                raise

        self._process = None
        steady = None if timeout else self._steady
        if timeout is None and self._deadline is not None:
            timeout = max(0, self._deadline - time.monotonic())
        try:
            done = self._console._execute(b"echo " + self._mark.encode() + b" $$; " + command, begin, timeout, steady=steady)
        except (consoleOpenError, consoleTimeoutError):
            raise
        except consoleError as e:
            if e in failures:
                raise
            # Its message holds the command, which says nothing to whoever asked for the copy.
            transport = self._console.console.get_transport()
            if transport is not None and e.__cause__ is not None:
                transport.join(LOST_TIMEOUT)
            if e.__cause__ is None or transport is None or not transport.is_active():
                raise consoleError(f"the SSH connection to {self._console.address} was lost") from e
            raise consoleError(f"the box did not run a step of the copy: {e.__cause__}") from e
        if self._process is None and done[0] == 0:
            raise consoleError("the box did not run a step of the copy, and does not say why")
        self._process = None
        return done

    def _script(self, script: bytes, read=None, timeout: float = None) -> tuple:
        """Run a script, which is not limited in length as a command is.

        Returns:
            tuple: Its exit code, what `read` returned given its output, and its errors.
        """
        def feed(channel):
            with suppress(paramiko.SSHException, OSError, EOFError):
                # Read whole before any of it runs: the programs in it share its input.
                channel.sendall(b"{\n" + script + b"\nexit 0\n}\n")
                channel.shutdown_write()

        def work(channel):
            threading.Thread(target=feed, args=(channel,), daemon=True).start()
            output = (read or self._readAll)(channel)
            while channel.recv(CHUNK):
                pass
            return output

        return self._execute(b"LC_ALL=C exec sh", work, timeout)

    @staticmethod
    def _readAll(channel) -> bytes:
        chunks = []
        while data := channel.recv(CHUNK):
            chunks.append(data)
        return b"".join(chunks)

    @staticmethod
    def _check(code: int, errors: str) -> None:
        if code != 0:
            # The first is the cause: what follows comes of it.
            reason = "; ".join(errors.strip().split("\n")[:3])
            if "Wrote only" in reason:  # GNU tar does not say why.
                reason += " (it may have no space left)"
            raise consoleError(f"on the box: {reason or f'exit code {code}'}")

    def _count(self, data: bytes, total: int) -> None:
        self._steady.check()
        self._done += len(data)
        if self._progress:
            self._progress(self._done, total)

    # To the box

    def _planLocal(self, local: str, remote: str) -> _plan:
        plan = _plan(folders=[(each, None) for each in _outer(remote, posixpath)])

        def add(path, target, status):
            mode = stat.S_IMODE(status.st_mode)
            if stat.S_ISDIR(status.st_mode):
                plan.folders.append((target, mode))
                for name in sorted(os.listdir(path)):
                    inner = os.path.join(path, name)
                    add(inner, posixpath.join(target, name), os.lstat(inner))
            elif stat.S_ISREG(status.st_mode):
                plan.files.append((path, target, mode))
            elif stat.S_ISLNK(status.st_mode):
                plan.links.append((os.readlink(path), target))
            else:
                raise consoleError(f"[{path}] is not a file, a folder or a link")

        add(local, remote, os.stat(local))
        return plan

    def _sendPlan(self, plan: _plan) -> list:
        # Beside the final names, so that a file moves to its own by a rename, which is whole or
        # not at all, and leaves a program that is running with the file it has.
        def beside(path):
            folder, name = posixpath.split(path)
            return posixpath.join(folder, self._mark, name)

        made, sent = [], []
        places = {posixpath.dirname(path) for path in [each[1] for each in plan.files + plan.links]}
        try:
            # All is looked at before anything is changed.
            script = [FUNCTIONS]
            for function, paths in (("folder", [path for path, _ in plan.folders]),
                                    ("file", [path for _, path, _ in plan.files]),
                                    ("link", [path for _, path in plan.links])):
                script += [_call(function, index, path) for index, path in enumerate(paths)]
            code, output, errors = self._script(b"".join(script))
            self._check(code, errors)
            found = [line.split() for line in output.decode().splitlines()]
            missing = [plan.folders[int(index)] for word, index in found if word == "missing"]
            same = {}
            if self._changedOnly:
                present = [int(index) for word, index in found if word == "present"]
                same = self._sameFiles({plan.files[index][1]: plan.files[index][0] for index in present})

            sent = [(source, path, mode, beside(path)) for source, path, mode in plan.files if path not in same]
            if missing:
                made = missing
                code, _, errors = self._script(_batches("mkdir", [path for path, _ in missing]))
                self._check(code, errors)
            if sent:
                with _localFiles():
                    plan.size = sum(os.path.getsize(source) for source, _, _, _ in sent)
                self._sendFiles(sent, plan)

            moved = {}
            for path in [each[1] for each in sent] + [path for _, path in plan.links]:
                moved.setdefault(posixpath.dirname(path), []).append(beside(path))
            script = [_setPermissions(sorted(((new, mode) for _, _, mode, new in sent), key=lambda each: each[1]))]
            script += [_setPermissions((path, mode) for _, path, mode in plan.files
                                       if path in same and same[path] != mode)]
            if plan.links:
                folders = sorted({posixpath.dirname(beside(path)) for _, path in plan.links})
                script += [_batches("mkdir -p", folders)]
            script += [b"ln -s -- " + _quote(target) + b" " + _quote(beside(path)) + b" || exit 1\n"
                       for target, path in plan.links]
            if sent:
                # Without this a box that loses its power soon after can be left with empty files.
                script += [b"sync\n"]
            script += [_batches("mv -f", names, b" " + _quote(posixpath.join(folder, "")))
                       for folder, names in moved.items()]
            script += [_batches("rmdir", [posixpath.join(folder, self._mark) for folder in moved])]
            # Last and inner ones first: a folder may not allow its owner to write in it.
            script += [_setPermissions((path, mode) for path, mode in reversed(made) if mode is not None)]
            code, _, errors = self._script(b"".join(script))
            self._check(code, errors)
        except BaseException:
            self._cleanBox(places, made)
            raise
        return [path for _, path, _, _ in sent]

    def _sendFiles(self, sent: list, plan: _plan) -> None:
        """Write the files under their temporary names, as one archive that tar unpacks."""
        # The folder of a single file, or the folder that is copied.
        base = next((path for path, mode in plan.folders if mode is not None), None)
        base = base or posixpath.dirname(sent[0][1])
        prefix = posixpath.join(base, "")
        count = self._count

        class toBox:
            stopped = False

            def __init__(self, channel):
                self.channel = channel

            def write(self, data):
                # An archive that is given up still writes its last block when it is deleted.
                if self.stopped:
                    return
                try:
                    self.channel.sendall(data)
                except (paramiko.SSHException, OSError, EOFError) as e:
                    raise _boxStopped() from e

        class source:
            def __init__(self, file):
                self.file = file

            def read(self, size):
                with _localFiles():
                    data = self.file.read(size)
                count(data, plan.size)
                return data

        def work(channel):
            # Tar says nothing here, but where it ends it does so before all is sent.
            listener = threading.Thread(target=self._readAll, args=(channel,), daemon=True)
            listener.start()
            box = toBox(channel)
            try:
                archive = tarfile.open(fileobj=box, mode="w|", format=tarfile.GNU_FORMAT,
                                       encoding=sys.getfilesystemencoding(), errors="surrogateescape")
                for path, _, _, new in sent:
                    with _localFiles():
                        file = open(path, "rb")
                    with file:
                        entry = tarfile.TarInfo(new[len(prefix):])
                        entry.size = os.fstat(file.fileno()).st_size
                        entry.mode = 0o600
                        entry.mtime = int(time.time())
                        try:
                            archive.addfile(entry, source(file))
                        except OSError as e:
                            raise consoleError(f"[{path}] became shorter while it was read") from e
                archive.close()
                channel.shutdown_write()
            except _boxStopped:
                box.stopped = True
            except BaseException:
                box.stopped = True
                # Ends the listener, which the end of tar does otherwise.
                with suppress(paramiko.SSHException, OSError, EOFError):
                    channel.close()
                raise
            finally:
                listener.join()

        code, _, errors = self._execute(b"cd " + _quote(base) + b" && LC_ALL=C exec tar -xf -", work)
        self._check(code, errors)

    def _cleanBox(self, places: set, made: list) -> None:
        """Remove what a failed copy left, if the box still answers."""
        transport = self._console.console.get_transport()
        if transport is None or not transport.is_active():
            return
        script = b""
        if self._process:
            # It may still be at work on what had reached the box.
            script += b"kill -9 %d 2>/dev/null && sleep 1\n" % self._process
        script += _batches("rm -rf", [posixpath.join(folder, self._mark) for folder in places]).replace(b" || exit 1", b"")
        script += b"".join(b"rmdir " + _quote(path) + b" 2>/dev/null\n" for path, _ in reversed(made))
        with suppress(consoleError, OSError):
            self._script(script, timeout=CLEAN_TIMEOUT)

    def _sameFiles(self, files: dict, folder: str = None) -> dict:
        """Find the files whose content is the same on the box and here, by their checksums.

        Args:
            files (dict): The path here of each file, by its name on the box.
            folder (str): Folder that the names on the box are in, if they are not whole paths.

        Returns:
            dict: The permissions on the box of each file that is the same, by its name there.
        """
        if not files:
            return {}
        # Programs show other names in ways of their own. Those files are asked for one by one.
        plain = [name for name in files if name.isascii() and name.isprintable() and "\\" not in name]
        others = [name for name in files if name not in set(plain)]
        script = [FUNCTIONS]
        script += [b"cd " + _quote(folder) + b" || exit 1\n"] if folder else []
        script += [b"for sum in sha256sum md5sum none; do type $sum >/dev/null 2>&1 && break; done\n",
                   b"echo $sum\n[ $sum != none ] || exit 0\n"]
        script += [b"one " + _quote(name) + b"\n" for name in others]
        # A file that cannot be read has no line, and is copied.
        script += [line.replace(b" || exit 1", b"") for line in (_batches("$sum", plain), b"echo\n", _batches("ls -ldn", plain))]
        code, output, errors = self._script(b"".join(script))
        self._check(code, errors)
        lines = output.decode(errors="replace").split("\n")
        program = lines.pop(0)
        if program not in CHECKSUMS:
            self._console.log.info("The box has no sha256sum or md5sum: every file is copied")
            return {}

        there = {}
        for name in others:
            words = lines.pop(0).split()
            if len(words) > 2:
                there[name] = (words[0], words[-1])
        middle = lines.index("")
        modes = {words[8]: words[0] for words in (line.split(None, 8) for line in lines[middle + 1:]) if len(words) == 9}
        for line in lines[:middle]:
            total, _, name = line.partition(" ")
            if name[1:] in modes:
                there[name[1:]] = (total, modes[name[1:]])
        with _localFiles():
            return {name: _permissions(mode) for name, (total, mode) in there.items()
                    if name in files and _checksum(files[name], program, self._steady.check) == total}

    # From the box

    def _planBox(self, remote: str, local: str) -> tuple:
        """List what is on the box. A link given as the source is followed."""
        script = FUNCTIONS + b"path=" + _quote(remote) + b"""
if [ -f "$path" ]; then
    ls -ldnL "$path" || exit 1
elif [ -d "$path" ]; then
    cd "$path" || exit 1
    printf 'folders\\0'
    find . -type d -exec sh -c 'mode=$(ls -ld "$1/.") && printf "%s %s\\0" "${mode%% *}" "$1"' sh {} \\; || exit 1
    printf 'files\\0'
    find . -type f -print0 || exit 1
    printf 'links\\0'
    find . -type l -print0 || exit 1
    printf 'others\\0'
    find . ! -type d ! -type f ! -type l -print0 || exit 1
elif [ -e "$path" ]; then
    no "$path is not a file or a folder"
else
    no "$path does not exist"
fi
"""
        code, output, errors = self._script(script)
        self._check(code, errors)
        plan = _plan(folders=[(each, None) for each in _outer(local, os.path)])
        if not output.startswith(b"folders\0"):
            words = output.decode(errors="replace").split()
            plan.files.append((remote, local, _permissions(words[0])))
            # The files of /proc have a size of 0, whatever is in them.
            plan.size = int(words[4]) or None
            return plan, True

        found = {b"folders": [], b"files": [], b"links": [], b"others": []}
        for record in output.split(b"\0")[:-1]:
            # A name starts with ".", and the permissions of a folder with "d". No heading does.
            if record in found:
                names = found[record]
            else:
                names.append(os.fsdecode(record))
        for record in found[b"folders"]:
            mode, _, name = record.partition(" ")
            plan.folders.append((self._inside(local, name), _permissions(mode)))
        if found[b"others"]:
            raise consoleError(f"[{found[b'others'][0]}] on the box is not a file, a folder or a link")
        plan.files = [(name, self._inside(local, name), None) for name in found[b"files"]]
        plan.links = [(name, self._inside(local, name)) for name in found[b"links"]]
        return plan, False

    @staticmethod
    def _inside(local: str, name: str) -> str:
        """Return the path here of a name from the box, which must stay inside the folder."""
        parts = name.split("/")
        if parts[0] != "." or any(part in ("", ".", "..") for part in parts[1:]):
            raise consoleError(f"the box gave a name that is not inside the folder: [{name}]")
        return os.path.join(local, *parts[1:])

    def _fetchPlan(self, plan: _plan, single: bool, remote: str) -> list:
        made, new = [], {}
        try:
            with _localFiles():
                self._checkLocal(plan)
            same = {}
            if self._changedOnly:
                present = {name: path for name, path, _ in plan.files if os.path.isfile(path) and not os.path.islink(path)}
                same = self._sameFiles(present, None if single else remote)
            with _localFiles():
                for path, mode in plan.folders:
                    if not os.path.isdir(path):
                        os.mkdir(path)
                        made.append((path, mode))
            wanted = {name: path for name, path, _ in plan.files if name not in same}
            links = {}
            if single and wanted:
                self._fetchOne(plan, remote, new)
            elif not single:
                self._fetchArchive(wanted, dict(plan.links), remote, new, links)
            with _localFiles():
                for name, mode in same.items():
                    os.chmod(present[name], mode)
                for temporary, mode in new.values():
                    os.chmod(temporary, mode)
                written = list(new)
                for path in written:
                    os.replace(new[path][0], path)
                    del new[path]
                # After every file, so that none can be written through one.
                for path, target in links.items():
                    temporary = self._temporary(path)
                    new[path] = (temporary, None)
                    os.symlink(target, temporary)
                    os.replace(temporary, path)
                    del new[path]
                for path, mode in reversed(made):
                    if mode is not None:
                        os.chmod(path, mode)
            return written
        except BaseException:
            for temporary, _ in new.values():
                with suppress(OSError):
                    os.unlink(temporary)
            for path, _ in reversed(made):
                with suppress(OSError):
                    os.rmdir(path)
            raise

    @staticmethod
    def _checkLocal(plan: _plan) -> None:
        """Look at the destination before anything is changed."""
        top = next((path for path, mode in plan.folders if mode is not None), None)
        for path, mode in plan.folders:
            if os.path.lexists(path) and not os.path.isdir(path):
                raise consoleError(f"[{path}] exists and is not a folder")
            if mode is not None and path != top and os.path.islink(path):
                # It could lead anywhere, and may itself have come from the box.
                raise consoleError(f"[{path}] is a link, and the box has a folder of that name")
        for path in [path for _, path, _ in plan.files] + [path for _, path in plan.links]:
            if os.path.isdir(path) and not os.path.islink(path):
                raise consoleError(f"[{path}] exists and is a folder")

    def _temporary(self, path: str) -> str:
        return os.path.join(os.path.dirname(path), f"{self._mark}-{next(self._numbers)}")

    def _store(self, path: str, mode: int, read, total: int, new: dict) -> None:
        """Write one file under a temporary name."""
        temporary = self._temporary(path)
        with _localFiles():
            handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        new[path] = (temporary, mode)
        with os.fdopen(handle, "wb", buffering=0) as file:
            while data := read(CHUNK):
                with _localFiles():
                    view = memoryview(data)
                    while view:
                        view = view[file.write(view):]
                self._count(data, total)

    def _fetchOne(self, plan: _plan, remote: str, new: dict) -> None:
        # Not tar, which goes by the size a file claims: those of /proc claim 0.
        _, path, mode = plan.files[0]

        def read(channel):
            self._store(path, mode, channel.recv, plan.size, new)

        code, _, errors = self._script(b"cat <" + _quote(remote) + b" || exit 1\n", read)
        self._check(code, errors)

    def _fetchArchive(self, files: dict, linkNames: dict, remote: str, new: dict, links: dict) -> None:
        """Read files and links from archives that tar on the box makes, one after another."""
        paths = {**files, **linkNames}
        if not paths:
            return
        script = b"cd " + _quote(remote) + b" || exit 1\n"
        # GNU tar reads a backslash in a name as the start of an escape, unless told not to.
        script += b"case $(tar --version 2>/dev/null </dev/null) in *GNU*) plain=--no-unquote;; *) plain=;; esac\n"
        script += _batches("tar $plain -cf -", paths)
        broken = []

        def read(channel):
            class fromBox:
                read = staticmethod(channel.recv)

            try:
                with tarfile.open(fileobj=fromBox, mode="r|", ignore_zeros=True, errors="surrogateescape",
                                  encoding=sys.getfilesystemencoding()) as archive:
                    for entry in archive:
                        # A name that was not asked for is not written: the box may be hostile.
                        name = entry.name if entry.name.startswith("./") else f"./{entry.name}"
                        path = paths.get(name)
                        if path is None or path in new or path in links:
                            raise consoleError(f"the box sent [{entry.name}], which was not asked for")
                        if entry.issym():
                            links[path] = entry.linkname
                        elif entry.isreg():
                            self._store(path, stat.S_IMODE(entry.mode), archive.extractfile(entry).read, None, new)
                        elif entry.islnk():
                            self._storeAgain(entry, paths, path, new)
                        else:
                            raise consoleError(f"the box sent [{entry.name}], which is not a file or a link")
            except tarfile.ReadError as e:
                broken.append(e)  # Raised below, unless the box itself says why.

        code, _, errors = self._script(script, read)
        self._check(code, errors)
        if broken:
            raise consoleError(f"the archive from the box is damaged: {broken[0]}")
        missing = [name for name, path in paths.items() if path not in new and path not in links]
        if missing:
            raise consoleError(f"the box did not send [{missing[0]}]")

    def _storeAgain(self, entry, paths: dict, path: str, new: dict) -> None:
        """Write a second name of a file that has come already."""
        first = entry.linkname if entry.linkname.startswith("./") else f"./{entry.linkname}"
        if paths.get(first) not in new:
            raise consoleError(f"the box sent [{entry.name}] without what is in it")
        temporary, mode = new[paths[first]]
        with _localFiles():
            file = open(temporary, "rb")
        with file:
            self._store(path, mode, file.read, None, new)
