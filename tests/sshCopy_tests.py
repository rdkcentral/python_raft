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
#*   ** @addtogroup  : tests
#*   ** @date        : 30/12/2026
#*   **
#*   ** @brief : Unit tests for copying files to and from a box over SSH
#*   **
#/* ******************************************************************************

#
# Set RAFT_TEST_BOX_PATH to a folder of BusyBox links to run these with the programs of a small box.
# A BusyBox sh that prefers its own programs passes over the stand-ins that some of these tests
# put in the way: link sh to another shell there.

import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import paramiko

sys.path.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))

from framework.core.commandModules.consoleInterface import (consoleError, consoleOpenError,
                                                            consoleTimeoutError)
from framework.core.commandModules.serialClass import serialSession
from framework.core.commandModules.sshConsole import sshConsole
from framework.core.commandModules.sshCopy import sshCopy
from framework.core.commandModules.telnetClass import telnet
from tests.consoleTestServers import (PASSWORD, USERNAME, interruptedMessage, letCtrlCIn, pressCtrlC, socksServer,
                                     sshServer)

HOST_KEY = paramiko.ECDSAKey.generate()
OTHER_KEY = paramiko.ECDSAKey.generate()
BOX_PATH = os.environ.get("RAFT_TEST_BOX_PATH", os.environ["PATH"])

NAMES = ["-rf", "a b", " ", "it's \"quoted\"", "$(touch owned) `touch owned`", "; touch owned; #", "*", "?[a]",
         "back\\slash\\n", "new\nline", "~", "...", "-", "%s", "Grüße-日本", "x" * 200]
if sys.platform == "linux":  # macOS takes only names that are UTF-8.
    NAMES.append(os.fsdecode(b"\xff\xfe"))


def setUpModule():
    letCtrlCIn()


def put(path, content=b"content", mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as file:
        file.write(content if isinstance(content, bytes) else content.encode())
    os.chmod(path, mode)
    return path


def get(path):
    with open(path, "rb") as file:
        return file.read()


def tree(top):
    """Describe all that is in a folder: kind, permissions and content of each."""
    found = {}
    for folder, folders, files in os.walk(top):
        for name in [".", *folders, *files]:
            path = os.path.join(folder, name)
            status = os.lstat(path)
            content = None
            if stat.S_ISLNK(status.st_mode):
                found[os.path.relpath(path, top)] = os.readlink(path)
                continue
            if stat.S_ISREG(status.st_mode):
                content = get(path)
            found[os.path.relpath(path, top)] = (oct(status.st_mode), content)
    return found


class copyTestCase(unittest.TestCase):

    def setUp(self):
        top = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(self.remove, top)
        self.here, self.box, self.home, self.tools = (os.path.join(top, each) for each in ("here", "box", "home", "tools"))
        for each in (self.here, self.box, self.home, self.tools):
            os.mkdir(each)
        self.server = sshServer(HOST_KEY, home=self.home, path=f"{self.tools}:{BOX_PATH}")
        self.addCleanup(self.server.stop)
        self.session = self.console()

    @staticmethod
    def remove(top):
        os.chmod(top, 0o700)
        for folder, folders, _ in os.walk(top):
            for each in folders:
                if not os.path.islink(os.path.join(folder, each)):
                    os.chmod(os.path.join(folder, each), 0o700)
        shutil.rmtree(top)

    def console(self, address="127.0.0.1", **options):
        console = sshConsole(Mock(), address, USERNAME, PASSWORD, port=self.server.port, **options)
        self.addCleanup(console.close)
        return console

    def tool(self, name, script):
        """Put a program on the box in front of its own."""
        put(os.path.join(self.tools, name), f"#!/bin/sh\n{script}\n", 0o755)

    def realTool(self, name):
        return shutil.which(name, path=BOX_PATH)

    def assertNothingLeft(self):
        for top in (self.here, self.box, self.home):
            for folder, folders, files in os.walk(top):
                self.assertEqual([each for each in folders + files if each.startswith(".raft-")], [], folder)

    def bothWays(self):
        """Give the two copies, each with the folder it copies from and the one it copies to."""
        for copy, source, target in ((self.session.copy_to, self.here, self.box),
                                     (self.session.copy_from, self.box, self.here)):
            for top in (source, target):
                self.remove(top)
                os.mkdir(top)
            yield copy, source, target
            self.assertNothingLeft()


class TestContent(copyTestCase):
    """What arrives is what was sent."""

    def test_file(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a", bytes(range(256)) * 1000, 0o750)
            self.assertEqual(copy(f"{source}/a", f"{target}/b"), [f"{target}/b"])
            self.assertEqual(tree(target)["b"], tree(source)["a"])

    def test_empty_file(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a", b"")
            copy(f"{source}/a", f"{target}/a")
            self.assertEqual(get(f"{target}/a"), b"")

    def makeTree(self, top):
        put(f"{top}/run", "#!/bin/sh", 0o755)
        put(f"{top}/private", "key", 0o600)
        put(f"{top}/as-root", "x", 0o4755)
        put(f"{top}/locked/file", "x", 0o444)
        put(f"{top}/" + "/".join(["deep" * 10] * 6) + "/file", "far")
        os.makedirs(f"{top}/empty/inner")
        os.link(f"{top}/run", f"{top}/same")
        os.symlink("run", f"{top}/link")
        os.symlink("empty", f"{top}/folder-link")
        os.symlink("/no/where", f"{top}/-dangling")
        os.chmod(f"{top}/empty", 0o1777)
        os.chmod(f"{top}/locked", 0o555)

    def test_folder_to_the_box_and_back_is_unchanged(self):
        self.makeTree(f"{self.here}/a")
        self.session.copy_to(f"{self.here}/a", f"{self.box}/a")
        self.assertEqual(tree(f"{self.box}/a"), tree(f"{self.here}/a"))
        self.session.copy_from(f"{self.box}/a", f"{self.here}/b")
        self.assertEqual(tree(f"{self.here}/b"), tree(f"{self.here}/a"))
        self.assertNothingLeft()

    def test_empty_folder(self):
        for copy, source, target in self.bothWays():
            os.mkdir(f"{source}/a", 0o700)
            self.assertEqual(copy(f"{source}/a", f"{target}/a"), [])
            self.assertEqual(tree(f"{target}/a"), tree(f"{source}/a"))

    def test_names_are_never_read_as_shell(self):
        for copy, source, target in self.bothWays():
            for name in NAMES:
                put(f"{source}/{name}/{name}", name.encode("utf-8", "surrogateescape"))
                os.symlink(name, f"{source}/{name}/link")
            copy(source, f"{target}/all")
            self.assertEqual(tree(f"{target}/all"), tree(source))
            with ThreadPoolExecutor(6) as together:
                list(together.map(lambda name: copy(f"{source}/{name}/{name}", f"{target}/{name}"), NAMES))
            for name in NAMES:
                with self.subTest(name):
                    self.assertEqual(get(f"{target}/{name}"), get(f"{source}/{name}/{name}"))
            self.assertEqual(os.listdir(self.home), [])

    def test_more_names_than_fit_in_one_command(self):
        for number in range(1500):
            put(f"{self.box}/a/{number:0100}", str(number))
        self.session.copy_from(f"{self.box}/a", f"{self.here}/a")
        self.assertEqual(tree(f"{self.here}/a"), tree(f"{self.box}/a"))

    def test_link_given_as_the_source_is_followed(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/folder/file", "x")
            os.symlink("folder", f"{source}/a")
            os.symlink("folder/file", f"{source}/b")
            copy(f"{source}/a", f"{target}/a")
            copy(f"{source}/b", f"{target}/b")
            self.assertEqual((get(f"{target}/a/file"), get(f"{target}/b")), (b"x", b"x"))
            self.assertFalse(os.path.islink(f"{target}/a") or os.path.islink(f"{target}/b"))

    def test_large_file_is_not_held_in_memory(self):
        size = 20_000_000
        for copy, source, target in self.bothWays():
            with open(f"{source}/a", "wb") as file:
                file.truncate(size)
            self.session.open()
            tracemalloc.start()
            try:
                copy(f"{source}/a", f"{target}/a")
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            self.assertEqual(os.path.getsize(f"{target}/a"), size)
            self.assertLess(peak, size / 2)


class TestDestination(copyTestCase):
    """What is at the destination decides what happens, the same in both directions."""

    def test_file_replaces_a_file_and_its_permissions(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a", "new", 0o755)
            put(f"{target}/a", "older", 0o600)
            copy(f"{source}/a", f"{target}/a")
            self.assertEqual(tree(target)["a"], (oct(stat.S_IFREG | 0o755), b"new"))

    def test_file_does_not_replace_a_folder(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a", "new")
            put(f"{target}/a/kept", "old")
            with self.assertRaisesRegex(consoleError, "is a folder"):
                copy(f"{source}/a", f"{target}/a")
            self.assertEqual(get(f"{target}/a/kept"), b"old")

    def test_folder_does_not_replace_a_file(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a/file", "new")
            put(f"{target}/a", "old")
            with self.assertRaisesRegex(consoleError, "is not a folder"):
                copy(f"{source}/a", f"{target}/a")
            self.assertEqual(get(f"{target}/a"), b"old")

    def test_folder_is_merged_into_a_folder(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a/both", "new")
            put(f"{source}/a/inner/added", "new")
            put(f"{target}/a/both", "old")
            put(f"{target}/a/inner/kept", "old")
            os.chmod(f"{target}/a", 0o700)
            copy(f"{source}/a", f"{target}/a")
            contents = [get(f"{target}/a/{each}") for each in ("both", "inner/added", "inner/kept")]
            self.assertEqual(contents, [b"new", b"new", b"old"])
            self.assertEqual(stat.S_IMODE(os.stat(f"{target}/a").st_mode), 0o700)

    def test_nothing_changes_when_one_name_inside_does_not_fit(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a/first", "new")
            put(f"{source}/a/second", "new")
            put(f"{target}/a/first", "old")
            put(f"{target}/a/second/kept", "old")
            before = tree(target)
            with self.assertRaisesRegex(consoleError, "second.*is a folder"):
                copy(f"{source}/a", f"{target}/a")
            self.assertEqual(tree(target), before)

    def test_slash_at_the_end_means_into_the_folder(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a", "x")
            put(f"{source}/folder/b", "y")
            copy(f"{source}/a", f"{target}/new/")
            copy(f"{source}/folder", f"{target}/new/")
            copy(f"{source}/folder/", f"{target}/more/")
            contents = [get(f"{target}/{each}") for each in ("new/a", "new/folder/b", "more/folder/b")]
            self.assertEqual(contents, [b"x", b"y", b"y"])

    def test_folders_above_are_made(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a", "x")
            copy(f"{source}/a", f"{target}/one/two/a")
            self.assertEqual(get(f"{target}/one/two/a"), b"x")

    def test_link_at_the_destination_is_replaced_and_not_followed(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a/file", "new")
            os.symlink("file", f"{source}/a/link")
            put(f"{target}/other/file", "old")
            os.mkdir(f"{target}/a")
            os.symlink("../other/file", f"{target}/a/file")
            os.symlink("../other", f"{target}/a/link")
            copy(f"{source}/a", f"{target}/a")
            self.assertEqual(tree(f"{target}/a"), {**tree(f"{source}/a"), ".": tree(f"{target}/a")["."]})
            self.assertEqual(tree(f"{target}/other")["file"][1], b"old")
            self.assertEqual(os.listdir(f"{target}/other"), ["file"])

    def test_path_on_the_box_starts_in_the_home_folder(self):
        put(f"{self.here}/a", "x")
        self.session.copy_to(f"{self.here}/a", "one/a")
        self.session.copy_to(f"{self.here}/a", "~/two/")
        self.assertEqual((get(f"{self.home}/one/a"), get(f"{self.home}/two/a")), (b"x", b"x"))
        self.session.copy_from("~/one/a", f"{self.here}/b")
        self.assertEqual(get(f"{self.here}/b"), b"x")

    def test_program_that_is_running_is_replaced(self):
        # Writing to it, instead of a new file beside it, fails with "Text file busy".
        if sys.platform == "darwin":  # It does not run a copy of its own programs.
            put(f"{self.box}/program", '#!/bin/sh\neval "$2"\n', 0o755)
        else:
            shutil.copy("/bin/sh", f"{self.box}/program")
        put(f"{self.here}/program", "new", 0o755)
        said = []

        def run():
            command = f"{self.box}/program -c 'echo >started; while [ ! -e replaced ]; do sleep 0.05; done; echo went on'"
            said.append(self.console().run(command, timeout=20).stdout)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not os.path.exists(f"{self.home}/started"):
            self.assertLess(time.monotonic(), deadline, "the program did not start")
            time.sleep(0.01)
        self.session.copy_to(f"{self.here}/program", f"{self.box}/program")
        self.assertEqual((said, get(f"{self.box}/program")), ([], b"new"))
        put(f"{self.home}/replaced")
        thread.join(10)
        self.assertEqual(said, ["went on\n"])


class TestChangedOnly(copyTestCase):
    """changed_only goes by content."""

    def test_only_what_differs_is_copied(self):
        for copy, source, target in self.bothWays():
            for name in ("same", "changed", "added"):
                put(f"{source}/a/{name}", f"new {name}")
            put(f"{target}/a/same", "new same")
            put(f"{target}/a/changed", "old changed")
            for name in ("same", "changed"):
                os.utime(f"{source}/a/{name}", (1000, 1000))
                os.utime(f"{target}/a/{name}", (1000, 1000))
            os.utime(f"{target}/a/same", (5000, 5000))
            before = os.stat(f"{target}/a/same").st_ino
            self.assertEqual(sorted(copy(f"{source}/a", f"{target}/a", changed_only=True)),
                             [f"{target}/a/added", f"{target}/a/changed"])
            self.assertEqual(tree(f"{target}/a"), tree(f"{source}/a"))
            self.assertEqual(os.stat(f"{target}/a/same").st_ino, before)

    def test_single_file(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a", "x")
            self.assertEqual(copy(f"{source}/a", f"{target}/a", changed_only=True), [f"{target}/a"])
            self.assertEqual(copy(f"{source}/a", f"{target}/a", changed_only=True), [])

    def test_names_of_every_kind_are_told_apart(self):
        for copy, source, target in self.bothWays():
            for name in NAMES:
                put(f"{source}/a/{name}", name.encode("utf-8", "surrogateescape"))
            copy(f"{source}/a", f"{target}/a")
            self.assertEqual(copy(f"{source}/a", f"{target}/a", changed_only=True), [])
            for name in NAMES:
                put(f"{source}/a/{name}", "changed")
            self.assertEqual(len(copy(f"{source}/a", f"{target}/a", changed_only=True)), len(NAMES))

    def test_permissions_are_set_all_the_same(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a", "x", 0o755)
            put(f"{target}/a", "x", 0o600)
            self.assertEqual(copy(f"{source}/a", f"{target}/a", changed_only=True), [])
            self.assertEqual(tree(target), tree(source))

    def test_box_with_no_checksum_program_gets_every_file(self):
        for name in ("sh", "tar", "ls", "cat", "find", "mkdir", "chmod", "mv", "rm", "rmdir", "sync", "ln"):
            os.symlink(self.realTool(name), f"{self.tools}/{name}")
        self.server.stop()
        self.server = sshServer(HOST_KEY, home=self.home, path=self.tools)
        self.addCleanup(self.server.stop)
        self.session = self.console()
        for copy, source, target in self.bothWays():
            put(f"{source}/a", "x")
            put(f"{target}/a", "x")
            self.assertEqual(copy(f"{source}/a", f"{target}/a", changed_only=True), [f"{target}/a"])


class TestHostileBox(copyTestCase):
    """A box cannot write outside the folder that is copied to."""

    def test_link_from_an_earlier_copy_is_not_written_through(self):
        os.mkdir(f"{self.here}/outside")
        os.mkdir(f"{self.box}/a")
        os.symlink(f"{self.here}/outside", f"{self.box}/a/inner")
        self.session.copy_from(f"{self.box}/a", f"{self.here}/a")
        os.unlink(f"{self.box}/a/inner")
        put(f"{self.box}/a/inner/file", "x")
        with self.assertRaisesRegex(consoleError, "inner.* is a link"):
            self.session.copy_from(f"{self.box}/a", f"{self.here}/a")
        self.assertEqual(os.listdir(f"{self.here}/outside"), [])

    def test_archive_with_a_name_outside_the_folder(self):
        put(f"{self.box}/a/file", "x")
        put(f"{self.box}/evil", "x")
        self.tool("tar", f'exec {self.realTool("tar")} -cf - ./file ../evil')
        with self.assertRaisesRegex(consoleError, "evil.*not asked for"):
            self.session.copy_from(f"{self.box}/a", f"{self.here}/a")
        self.assertEqual(os.listdir(self.here), [])

    def test_list_with_a_name_outside_the_folder(self):
        os.mkdir(f"{self.box}/a")
        self.tool("find", 'case "$*" in *"! -type d"*) ;; *"-type f"*) printf "./../evil\\\\0";; esac')
        with self.assertRaisesRegex(consoleError, "not inside the folder"):
            self.session.copy_from(f"{self.box}/a", f"{self.here}/a")
        self.assertEqual(os.listdir(self.here), [])


class TestFailure(copyTestCase):
    """A copy that fails says why, and leaves what was there."""

    def test_source_that_does_not_exist(self):
        for copy, source, target in self.bothWays():
            with self.assertRaisesRegex(consoleError, "(does not exist|No such file)"):
                copy(f"{source}/a", f"{target}/a")

    def test_no_permission_to_read(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a/file", mode=0)
            put(f"{target}/a/file", "old")
            for name in ("a", "a/file"):
                with self.assertRaisesRegex(consoleError, "(?i)permission denied"):
                    copy(f"{source}/{name}", f"{target}/{name}")
            self.assertEqual(get(f"{target}/a/file"), b"old")

    def test_no_permission_to_write(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a", "new")
            put(f"{target}/a", "old")
            os.chmod(target, 0o555)
            with self.assertRaisesRegex(consoleError, "(?i)permission denied"):
                copy(f"{source}/a", f"{target}/a")
            self.assertEqual(get(f"{target}/a"), b"old")

    def test_box_that_runs_out_of_room(self):
        self.tool("tar", f'trap "" XFSZ; ulimit -f 100; exec {self.realTool("tar")} "$@"')
        put(f"{self.here}/a/file", bytes(5_000_000))
        put(f"{self.box}/a/file", "old")
        with self.assertRaisesRegex(consoleError, "(?i)(file too large|wrote only)"):
            self.session.copy_to(f"{self.here}/a", f"{self.box}/a")
        self.assertEqual(get(f"{self.box}/a/file"), b"old")
        self.assertNothingLeft()

    def test_box_without_tar(self):
        self.tool("tar", "echo tar: not found >&2; exit 127")
        for copy, source, target in self.bothWays():
            put(f"{source}/a/file", "x")
            with self.assertRaisesRegex(consoleError, "tar: not found"):
                copy(f"{source}/a", f"{target}/a")
            self.assertEqual(os.listdir(target), [])

    def test_archive_that_is_cut_short(self):
        self.tool("tar", f'{self.realTool("tar")} "$@" | head -c 5000')
        put(f"{self.box}/a/file", bytes(20000))
        with self.assertRaisesRegex(consoleError, "is damaged"):
            self.session.copy_from(f"{self.box}/a", f"{self.here}/a")
        self.assertEqual(os.listdir(self.here), [])

    def test_connection_lost_on_the_way(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a", bytes(8_000_000))
            put(f"{target}/a", "old")
            with self.assertRaises(consoleError) as caught:
                copy(f"{source}/a", f"{target}/a", progress=lambda *_: self.server.dropAll())
            self.assertEqual(str(caught.exception), f"Failed to copy [{source}/a] to [{target}/a] - "
                             "the SSH connection to 127.0.0.1 was lost")
            self.assertEqual(get(f"{target}/a"), b"old")
            # What a box cannot be told to remove stays beside the file.
            for each in os.listdir(self.box):
                if each.startswith(".raft-"):
                    os.unlink(f"{self.box}/{each}")

    def test_file_that_shrinks_while_it_is_read(self):
        put(f"{self.here}/a", bytes(1_000_000))
        with self.assertRaisesRegex(consoleError, "became shorter"):
            self.session.copy_to(f"{self.here}/a", f"{self.box}/a",
                                 progress=lambda *_: os.truncate(f"{self.here}/a", 100))
        self.assertEqual(os.listdir(self.box), [])

    def test_something_that_is_not_a_file(self):
        for copy, source, target in self.bothWays():
            os.mkdir(f"{source}/a")
            os.mkfifo(f"{source}/a/pipe")
            for name in ("a", "a/pipe"):
                with self.assertRaisesRegex(consoleError, "is not a file"):
                    copy(f"{source}/{name}", f"{target}/{name}")
            self.assertEqual(os.listdir(target), [])

    def test_source_without_a_name(self):
        with self.assertRaisesRegex(consoleError, "no name of its own"):
            self.session.copy_from("/", f"{self.here}/")


class TestTimeout(copyTestCase):
    """A copy ends in time."""

    def test_box_that_stops_taking_or_giving(self):
        self.tool("tar", "exec sleep 5")
        for copy, source, target in self.bothWays():
            put(f"{source}/a/file", bytes(8_000_000))
            started = time.monotonic()
            with self.assertRaisesRegex(consoleTimeoutError, "did not finish within 0.5 seconds"):
                copy(f"{source}/a", f"{target}/a", timeout=0.5)
            self.assertLess(time.monotonic() - started, 10)
            self.assertEqual(os.listdir(target), [])

    def test_part_of_a_file_is_removed(self):
        put(f"{self.here}/a", bytes(8_000_000))
        with self.assertRaises(consoleTimeoutError):
            self.session.copy_to(f"{self.here}/a", f"{self.box}/a", timeout=1,
                                 progress=lambda done, _: time.sleep(0.05))
        self.assertEqual(os.listdir(self.box), [])

    def test_console_works_after_it(self):
        self.tool("tar", "exec sleep 5")
        put(f"{self.here}/a", "x")
        with self.assertRaises(consoleTimeoutError):
            self.session.copy_to(f"{self.here}/a", f"{self.box}/a", timeout=0.5)
        self.assertEqual(self.session.run("echo still here").stdout, "still here\n")


class TestInterrupted(copyTestCase):
    """A copy that is stopped by a signal leaves nothing."""

    def test_in_the_middle_of_a_message_to_the_box(self):
        put(f"{self.here}/a", bytes(8_000_000))
        self.session.open()
        # The first messages open channels, and the later ones carry the file.
        for number in (1, 4, 20, 60):
            with self.subTest(number), interruptedMessage(self.session, number):
                with self.assertRaises(KeyboardInterrupt):
                    self.session.copy_to(f"{self.here}/a", f"{self.box}/new/a")
            self.assertEqual(os.listdir(self.box), [])
            self.assertEqual(self.session.run("echo still here").stdout, "still here\n")

    def test_again_during_the_cleaning(self):
        clean = sshCopy._cleanBox

        def pressed(*each):
            pressCtrlC()
            time.sleep(0.2)
            pressCtrlC()
            clean(*each)
            pressCtrlC()

        for copy, source, target in self.bothWays():
            put(f"{source}/a/file", bytes(8_000_000))
            with patch.object(sshCopy, "_cleanBox", pressed), self.assertRaises(KeyboardInterrupt):
                copy(f"{source}/a", f"{target}/a", progress=lambda *_: pressCtrlC())
            self.assertEqual(os.listdir(target), [])

    def test_while_the_box_puts_the_files_in_place(self):
        # What the box has been given to do goes on without the connection, unless it is ended.
        self.tool("sync", f"echo $PPID > {self.home}/pid; exec sleep 3")
        put(f"{self.here}/a/file")
        os.symlink("file", f"{self.here}/a/link")

        def pressLater():
            while not os.path.exists(f"{self.home}/pid"):
                time.sleep(0.05)
            pressCtrlC()

        waiting = threading.Thread(target=pressLater, daemon=True)
        waiting.start()
        with self.assertRaises(KeyboardInterrupt):
            self.session.copy_to(f"{self.here}/a", f"{self.box}/a")
        self.assertEqual(os.listdir(self.box), [])


class TestProgress(copyTestCase):
    """progress is told how far the copy is."""

    def test_file(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a", bytes(200_000))
            seen = []
            copy(f"{source}/a", f"{target}/a", progress=lambda *each: seen.append(each))
            self.assertEqual(seen[-1], (200_000, 200_000))
            self.assertGreater(len(seen), 1)
            self.assertEqual(seen, sorted(seen))

    def test_folder(self):
        for copy, source, target in self.bothWays():
            put(f"{source}/a/one", bytes(10))
            put(f"{source}/a/two", bytes(20))
            seen = []
            copy(f"{source}/a", f"{target}/a", progress=lambda *each: seen.append(each))
            self.assertEqual(seen[-1], (30, 30 if copy == self.session.copy_to else None))

    def test_files_that_are_not_sent_do_not_count(self):
        put(f"{self.here}/a/same", bytes(1000))
        put(f"{self.box}/a/same", bytes(1000))
        put(f"{self.here}/a/new", bytes(10))
        seen = []
        self.session.copy_to(f"{self.here}/a", f"{self.box}/a", changed_only=True, progress=lambda *each: seen.append(each))
        self.assertEqual(seen, [(10, 10)])

    def test_one_that_raises_gives_the_copy_up(self):
        def stop(*_):
            raise KeyboardInterrupt

        for copy, source, target in self.bothWays():
            put(f"{source}/a", bytes(1_000_000))
            with self.assertRaises(KeyboardInterrupt):
                copy(f"{source}/a", f"{target}/a", progress=stop)
            self.assertEqual(os.listdir(target), [])


class TestConnection(copyTestCase):
    """A copy uses the connection of the console."""

    def test_through_a_proxy(self):
        proxy = socksServer()
        self.addCleanup(proxy.stop)
        self.session = self.console(address="box.invalid", proxy=f"socks5h://127.0.0.1:{proxy.port}")
        for copy, source, target in self.bothWays():
            put(f"{source}/a", "x")
            copy(f"{source}/a", f"{target}/a")
            self.assertEqual(get(f"{target}/a"), b"x")
        self.assertEqual(proxy.asked, [("box.invalid", self.server.port)])

    def test_refused_when_the_host_key_is_not_the_known_one(self):
        known = put(f"{self.home}/known", f"[127.0.0.1]:{self.server.port} {OTHER_KEY.get_name()} {OTHER_KEY.get_base64()}\n")
        self.session = self.console(known_hosts=known)
        for copy, source, target in self.bothWays():
            put(f"{source}/a", "x")
            with self.assertRaisesRegex(consoleOpenError, "does not match"):
                copy(f"{source}/a", f"{target}/a")
            self.assertEqual(os.listdir(target), [])

    def test_two_copies_at_once(self):
        for number in range(2):
            put(f"{self.here}/{number}", bytes([number]) * 1_000_000)
        failed = []

        def copy(number):
            try:
                self.session.copy_to(f"{self.here}/{number}", f"{self.box}/{number}")
            except consoleError as e:
                failed.append(e)

        self.session.open()
        threads = [threading.Thread(target=copy, args=(number,)) for number in range(2)]
        for each in threads:
            each.start()
        for each in threads:
            each.join()
        self.assertEqual(failed, [])
        self.assertEqual(tree(self.box), tree(self.here))

    def test_serial_and_telnet_refuse(self):
        for console in (serialSession, telnet):
            session = console.__new__(console)
            for copy in (session.copy_to, session.copy_from):
                with self.subTest(copy.__qualname__), self.assertRaisesRegex(NotImplementedError, "use an SSH console"):
                    copy("a", "b")


if __name__ == "__main__":
    unittest.main()
