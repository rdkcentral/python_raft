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
#*   ** @addtogroup  : tools
#*   ** @date        : 30/12/2026
#*   **
#*   ** @brief : works a box from the command line, for the commands in xts/raft.xts
#*   **
#/* ******************************************************************************

import argparse
import contextlib
import json
import logging
import os
import re
import select
import shlex
import signal
import sys
import tempfile
import threading
import time
import traceback
from types import ModuleType, SimpleNamespace
from urllib.parse import unquote

ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
# In place of this folder, whose files are not to be found as modules of their own.
sys.path[0] = ROOT

# Seconds to wait for a console to open.
OPEN_TIMEOUT = 30
# Seconds to wait for room for the last message.
LAST_WAIT = 2
# Exit codes besides those of a command run on the box: as ssh, timeout and shells give.
RUN_FAILED = 255
TIMED_OUT = 124
BY_SIGNAL = 128
# The signals that ask a program to end.
REQUESTS = signal.SIGINT, signal.SIGTERM, signal.SIGHUP
# Seconds in which more signals are the same request to end: Ctrl-C and xts can each send one.
SAME_REQUEST = 0.5
# Seconds between two lines or figures of progress.
PROGRESS_INTERVAL = 0.2

# Settings and the environment variable each is taken from when it is not given.
SETTINGS = {
    "config": "RAFT_CONFIG",
    "rackName": "RAFT_RACK",
    "slotNumber": "RAFT_SLOT",
    "slotName": "RAFT_SLOT_NAME",
    "device": "RAFT_DEVICE",
    "console": "RAFT_CONSOLE",
}
SECRET_NAME = re.compile(r"pass|secret|token|credential|api_?key", re.IGNORECASE)
SECRET_IN_URL = re.compile(r"://[^/@\s]*?:([^/\s]*)@")

# What differs from one start of the box to the next, and at no other time: the kernel has a new
# id at each, and the first process of a container, which has the id of its host, a new start time.
WHICH_START = "cat /proc/sys/kernel/random/boot_id /proc/1/stat"
REBOOT = "PATH=$PATH:/sbin:/usr/sbin; reboot"
RESTART = """command -v systemctl >/dev/null || exit 200
systemctl restart -- {service} || exit 201
! systemctl is-failed --quiet -- {service} || exit 202"""


class failure(Exception):
    """A command could not do what was asked. The message says why, in one line.

    Args:
        message (str): What went wrong.
        exitCode (int): What to exit with.
        fields: What else to put in the JSON object.
    """

    def __init__(self, message: str, exitCode: int = 1, **fields) -> None:
        super().__init__(message)
        self.exitCode = exitCode
        self.fields = fields


class interrupted(KeyboardInterrupt):
    """The program was told to end."""

    def __init__(self, number: int) -> None:
        super().__init__()
        self.number = number


class screen:
    """Keeps what a command writes apart from what python_raft logs and prints.

    The log goes nowhere, or to standard error with --debug. What is secret in the configuration
    is taken out of it, and out of each error.
    """

    def __init__(self) -> None:
        # Copies, as the originals are pointed elsewhere while other programs run.
        self.output = os.dup(1)
        self.errors = os.dup(2)
        self.debug = False
        self.secrets = []
        self.lastError = None
        sys.stdout = sys.stderr = self
        recorder = logging.Handler(logging.ERROR)
        recorder.emit = self._record
        logging.getLogger().addHandler(recorder)

    def _record(self, record) -> None:
        self.lastError = record.getMessage().strip()

    def write(self, text: str) -> int:
        """Take a line of the log, or what python_raft prints."""
        if self.debug:
            with contextlib.suppress(OSError):
                self.show("stderr", self.hide(text).encode(errors="replace"))
        return len(text)

    def flush(self) -> None:
        """Do nothing: nothing is held back."""

    def show(self, name: str, data: bytes) -> None:
        """Write to the caller's own standard output or standard error, at once."""
        descriptor = self.output if name == "stdout" else self.errors
        while data:
            data = data[os.write(descriptor, data):]

    def showLast(self, text: str) -> None:
        """Write to standard error, unless nobody reads it: that must not keep the program from ending."""
        data = text.encode(errors="replace")
        while data and select.select([], [self.errors], [], LAST_WAIT)[1]:
            # As much as a pipe with room takes without a wait.
            data = data[os.write(self.errors, data[:select.PIPE_BUF]):]

    def hide(self, text: str) -> str:
        """Take what is secret out of a text."""
        for secret in self.secrets:
            # A short one is hidden only on its own: gaps in other words would give it away.
            before, after = (r"(?<!\w)", r"(?!\w)") if len(secret) < 4 else ("", "")
            text = re.sub(before + re.escape(secret) + after, "***", text)
        return text

    @contextlib.contextmanager
    def quietPrograms(self):
        """Keep the standard error of the programs started meanwhile off the caller's."""
        if self.debug:
            yield
            return
        nowhere = os.open(os.devnull, os.O_WRONLY)
        os.dup2(nowhere, 2)
        os.close(nowhere)
        try:
            yield
        finally:
            os.dup2(self.errors, 2)


def findSecrets(config, secret: bool = False) -> set:
    """Collect the passwords and the like in a configuration, those in a URL too."""
    if isinstance(config, dict):
        return set().union(*(findSecrets(value, secret or bool(SECRET_NAME.search(str(name))))
                             for name, value in config.items()))
    if isinstance(config, list):
        return set().union(*(findSecrets(each, secret) for each in config))
    if config is None:
        return set()
    found = set(SECRET_IN_URL.findall(str(config)))
    found |= {unquote(each) for each in found}
    if secret and not isinstance(config, bool):
        found.add(str(config))
    return found - {""}


def readConfig(path: str) -> dict:
    """Read a rack configuration from a file, a file descriptor, or "-" for standard input."""
    import yaml
    from framework.core.decodeParams import flattenConfig
    try:
        with (os.fdopen(0, closefd=False) if path == "-" else open(os.path.expanduser(path))) as file:
            config = yaml.full_load(file)
    except yaml.YAMLError as e:
        # Its own message can show part of the file, with a password.
        mark = getattr(e, "problem_mark", None)
        raise failure("the configuration is not valid YAML" + (f": see line {mark.line + 1}" if mark else "")) from None
    except (OSError, UnicodeDecodeError) as e:
        raise failure(f"the configuration cannot be read: {getattr(e, 'strerror', None) or 'it is not text'}: {path}") from None
    if not isinstance(config, dict):
        raise failure("the configuration holds no racks")
    return flattenConfig(config)


class box:
    """The device that a command works, and its controllers, each made when it is first needed.

    Args:
        args (argparse.Namespace): The settings that say which device.
        out (screen): Where the log goes.
    """

    def __init__(self, args, out: screen) -> None:
        from framework.core.logModule import logModule
        self._out = out
        self._args = args
        self._log = logModule("raft", logging.DEBUG if args.debug else logging.INFO)
        self._session = None
        self._config = self._find()
        # A serial or telnet console writes its session.log here.
        self._folder = tempfile.TemporaryDirectory(prefix="raft-")

    def close(self) -> None:
        """Close the console that was used, if one was."""
        if self._session:
            self._session.close()
        self._folder.cleanup()

    def _find(self) -> dict:
        from framework.core.rackController import rackController
        args = self._args
        if not args.config:
            raise failure("no rack configuration: give one with --config or RAFT_CONFIG")
        config = readConfig(args.config)
        self._out.secrets = sorted(findSecrets(config), key=len, reverse=True)
        try:
            racks = rackController(config).racks
        except (AttributeError, TypeError):
            raise failure("the racks in the configuration are not laid out as python_raft needs") from None
        # As for a test: the first rack and its first slot unless told, and a number before a name.
        rack = self._choose("rack", args.rackName, [(each.name, each) for each in racks])
        slots = [(each.getName(), each) for each in rack.slot if isinstance(each.config, dict)]
        if args.slotNumber is None:
            slot = self._choose("slot", args.slotName, slots)
        elif 1 <= args.slotNumber <= len(slots):
            slot = slots[args.slotNumber - 1][1]
        else:
            raise failure(f"rack {rack.name} has no slot {args.slotNumber}: it has {len(slots)}")
        devices = [(name, device) for each in slot.config.get("devices") or [] for name, device in each.items()]
        return self._choose("device", args.device, devices) or {}

    @staticmethod
    def _choose(kind: str, name: str, choices: list):
        for each, choice in choices:
            if name is None or each == name:
                return choice
        names = ", ".join(str(each) for each, _ in choices)
        raise failure(f"there is no {kind}{f' {name}' if name else ''} in the configuration"
                      + (f": it has {names}" if names else ""))

    def console(self, runs: bool = False):
        """Return a console of the box, not yet open.

        Args:
            runs (bool): If True, one that can run commands and copy files.

        Returns:
            consoleInterface: The console that was asked for by name. Otherwise the one named
                default if it will do, or the first that will.
        """
        from framework.core.deviceManager import consoleClass
        consoles = {name: config or {} for each in self._config.get("consoles") or [] for name, config in each.items()}
        consoles = {name: config for name, config in consoles.items() if config.get("enabled") is not False}
        able = {name: config for name, config in consoles.items() if config.get("type") == "ssh"} if runs else consoles
        name = self._args.console
        if name is None:
            if not able:
                raise failure("the box has no SSH console, which this needs" if runs else "the box has no console")
            name = "default" if "default" in able else next(iter(able))
        elif name not in consoles:
            raise failure(f"the box has no console {name}" + (f": it has {', '.join(consoles)}" if consoles else ""))
        elif name not in able:
            raise failure(f"console {name} is not an SSH console, which this needs")
        kind = consoles[name].get("type")
        if kind not in ("ssh", "serial", "telnet"):
            raise failure(f"console {name} has no type that is known: {kind}")
        self._session = consoleClass(self._log, self._folder.name + "/", {name: consoles[name]}).session
        self.consoleName = name
        return self._session

    def shell(self):
        """Return an SSH console of the box, which is open."""
        session = self.console(runs=True)
        session.open(raise_on_error=True, timeout=OPEN_TIMEOUT)
        return session

    def power(self):
        """Return the power control of the box."""
        from framework.core.powerControl import powerControlClass
        config = self._config.get("powerSwitch") or {}
        if str(config.get("type", "none")).lower() == "none":
            raise failure("the box has no powerSwitch in the configuration, so its power cannot be worked")
        control = powerControlClass(self._log, config)
        if not hasattr(control, "powerSwitch"):
            raise failure(f"the type of the powerSwitch is not known: {config['type']}")
        return control

    def remote(self):
        """Return the remote control of the box."""
        from framework.core.commonRemote import commonRemoteClass
        from framework.core.remoteControllerModules import remoteNone
        config = self._config.get("remoteController") or {}
        if str(config.get("type", "none")).lower() == "none":
            raise failure("the box has no remoteController in the configuration, so no key can be sent")
        if config.get("config") and not os.path.exists(config["config"]):
            raise failure(f"the key map file of the remoteController does not exist here: {config['config']}")
        remote = commonRemoteClass(self._log, config)
        if isinstance(remote.remoteController, remoteNone):
            raise failure(f"the type of the remoteController is not known: {config['type']}")
        if config.get("map") and (remote.getKeyMap() or {}).get("name") != config["map"]:
            raise failure(f"the remoteController has no key map {config['map']}")
        return remote


def seconds(text: str) -> float:
    """Read a number of seconds, 0 or more."""
    value = float(text)
    if not 0 <= value < float("inf"):
        raise ValueError
    return int(value) if value.is_integer() else value


def plural(count: int, name: str) -> str:
    """Return a count with its name, such as 1 file or 2 files."""
    return f"{count} {name}{'' if count == 1 else 's'}"


def callersTerminal(out: screen) -> tuple:
    """Return the size and type of the terminal this runs in, or of a usual one."""
    size = 80, 24
    for each in (out.output, out.errors, 0):
        # Through xts only standard input is the terminal.
        with contextlib.suppress(OSError):
            columns, rows = os.get_terminal_size(each)
            size = columns or 80, rows or 24
            break
    return *size, os.environ.get("TERM") or "xterm"


def run(args, target: box, out: screen) -> dict:
    """Run a command on the box, and pass on its output and exit code."""
    from framework.core.commandModules.consoleInterface import consoleTimeoutError
    words = args.words[1:] if args.words[:1] == ["--"] else args.words
    if not words:
        raise failure("there is no command to run")
    # One word is a line for the shell, as ssh takes it. More are the words of one command.
    command = words[0] if len(words) == 1 else shlex.join(words)
    session = target.shell()
    try:
        result = session.run(command, timeout=args.timeout, on_output=None if args.json else out.show, end_command=True,
                             terminal=callersTerminal(out) if args.tty else None)
    except consoleTimeoutError as e:
        raise failure(str(e), TIMED_OUT, stdout=e.stdout, stderr=e.stderr) from None
    given = {"stdout": result.stdout, "stderr": result.stderr}
    if result.exit_code < 0:
        raise failure(f"[{command}] was ended on the box before it was done", RUN_FAILED, **given)
    return {"exit_code": result.exit_code, **given}


def console(args, target: box, out: screen) -> dict:
    """Join this terminal, or what is piped in, to a console of the box."""
    from framework.tools.terminal import LEAVE_HELP, consoleTerminal
    args.console = args.name or args.console
    keys, display = 0, out.output
    if args.config == "-":
        # Standard input held the configuration. The person may still be at a terminal.
        try:
            keys = os.open("/dev/tty", os.O_RDWR | os.O_CLOEXEC)
        except OSError:
            pass
    if os.isatty(keys):
        # xts passes output through a pipe, which would delay it and change bytes that are not text.
        display = out.output if os.isatty(out.output) else os.open(os.ttyname(keys), os.O_WRONLY)
        columns, rows = os.get_terminal_size(keys)
    else:
        columns, rows = 80, 24
    session = target.console()
    stream = session.attach(columns or 80, rows or 24, os.environ.get("TERM", "xterm"))

    def greet():
        out.show("stderr", f"Joined the console {target.consoleName}. To leave, press {LEAVE_HELP}\r\n".encode())

    out.lastError = None
    left = consoleTerminal(stream, keys, display, greet).join()
    if left:
        return {}
    if session.type == "ssh":
        connection = session.console.get_transport()
        connection.join(0.5)  # It ends a moment after its streams.
        if not connection.is_active():
            raise failure("the connection to the box was lost")
    if out.lastError:
        raise failure(out.lastError)
    return {}


def copy(args, target: box, out: screen) -> dict:
    """Copy a file or a folder to or from the box."""
    toBox = args.destination.startswith(":")
    if toBox == args.source.startswith(":"):
        raise failure("one of the two paths, and only one, must start with : to say that it is on the box")

    def path(given):
        return given[1:] or "./" if given.startswith(":") else given

    last, latest, shown = 0, (0, None), None
    atTerminal = os.isatty(out.errors) and not args.progress

    def show():
        nonlocal shown
        shown = latest
        done, total = latest
        if args.progress:
            text = f"progress {done}{'' if total is None else f' {total}'}\n"
        else:
            part = f"{done * 100 // total}% of {total / 1e6:.1f} MB" if total else f"{done / 1e6:.1f} MB"
            text = f"\r\033[K{part}"
        out.show("stderr", text.encode())

    def progress(*figures):
        nonlocal last, latest
        latest = figures
        now = time.monotonic()
        if now - last >= PROGRESS_INTERVAL:
            last = now
            show()

    session = target.shell()
    try:
        files = (session.copy_to if toBox else session.copy_from)(
            path(args.source), path(args.destination), changed_only=args.changed_only, timeout=args.timeout,
            progress=progress if args.progress or atTerminal else None)
        if args.progress and shown is None:
            show()  # There was nothing to copy, which a program is told too.
    finally:
        if args.progress and shown not in (None, latest):
            show()
        if atTerminal and shown:
            out.show("stderr", b"\r\033[K")
    if not args.json:
        out.show("stdout", f"{plural(len(files), 'file')} copied\n".encode())
    return {"files": files}


def switch(state: str, control, out: screen) -> str:
    """Turn the power on or off. Returns why that failed, or None."""
    out.lastError = None
    try:
        with out.quietPrograms():
            if (control.powerOn if state == "on" else control.powerOff)():
                return None
    except Exception as e:
        return str(e) or type(e).__name__
    return out.lastError or "the power switch did not confirm it"


@contextlib.contextmanager
def undisturbed():
    """Put off Ctrl-C and the like, here and in the programs started meanwhile."""
    before = {each: signal.signal(each, signal.SIG_IGN) for each in REQUESTS}
    try:
        yield
    finally:
        for each, handler in before.items():
            signal.signal(each, handler)


def power(args, target: box, out: screen) -> dict:
    """Turn the power of the box on, off, or off and on again."""
    control = target.power()
    if args.state != "cycle":
        problem = switch(args.state, control, out)
        if problem:
            raise failure(f"the power could not be turned {args.state}: {problem}")
        return {"power": args.state}
    # Not the controller's own reboot(): some leave the power off when a step fails.
    offProblem, stopped = "it was interrupted", None
    try:
        offProblem = switch("off", control, out)
        if not offProblem:
            time.sleep(args.wait)
    except KeyboardInterrupt as e:
        stopped = e
    with undisturbed():
        onProblem = switch("on", control, out)
    if onProblem:
        raise failure(f"the power could not be turned on again, so it may be off: {onProblem}")
    if stopped:
        raise stopped
    if offProblem:
        raise failure(f"the power could not be turned off: {offProblem}")
    return {"power": "on"}


def key(args, target: box, out: screen) -> dict:
    """Press keys of the remote control, once all are known to be on it."""
    from framework.core.rcCodes import rcCode
    remote = target.remote()
    keyMap = remote.getKeyMap()
    known = [str(name) for name in keyMap["codes"]] if keyMap else [each.name for each in rcCode]
    keys = [name if name in known else name.upper() for name in args.keys]
    missing = [name for name, given in zip(keys, args.keys) if name not in known]
    if missing:
        where = f"the key map {keyMap['name']}" if keyMap else "python_raft"
        raise failure(f"nothing was sent, as {where} has no key {', '.join(missing)}: it has {', '.join(known)}")
    for done, name in enumerate(keys):
        out.lastError = None
        try:
            good = remote.sendKey(SimpleNamespace(name=name), delay=args.delay)
            problem = out.lastError or "the remote control did not confirm it"
        except Exception as e:
            good, problem = False, str(e) or type(e).__name__
        if not good:
            raise failure(f"key {name} could not be sent: {problem}", sent=keys[:done])
    return {"sent": keys}


def whichStart(session, timeout: float = 10) -> tuple:
    """Return what tells this start of the box from every other, or None if the box cannot say."""
    result = session.run(WHICH_START, timeout=timeout)
    lines = result.stdout.splitlines()
    if result.exit_code or len(lines) < 2:
        return None
    # The name of the process, in brackets, can hold spaces. The start time is 20th after it.
    return lines[0], lines[1].rpartition(")")[2].split()[19]


@contextlib.contextmanager
def closedAfter(session, limit: float):
    """Close a console when the time is over, which ends whatever waits for it."""
    timer = threading.Timer(limit, session.close)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


def reboot(args, target: box, out: screen) -> dict:
    """Reboot the box from its own console, and wait until it has started again."""
    from framework.core.commandModules.consoleInterface import consoleError, consoleTimeoutError
    session = target.shell()
    before = whichStart(session)
    if not before:
        raise failure("the box was not rebooted, as it does not say when it started, so that could not be proven")
    started = time.monotonic()

    def left():
        return max(0, started + args.timeout - time.monotonic())

    try:
        result = session.run(REBOOT, timeout=min(OPEN_TIMEOUT, left()))
        # A signal ends it when the box is quick to go down.
        if 0 < result.exit_code < BY_SIGNAL:
            raise failure(f"the box did not take the reboot: {result.stderr.strip() or f'exit code {result.exit_code}'}")
    except consoleError:
        pass  # Gone already, or too busy going to answer.
    problem, answered = None, False
    while left():
        time.sleep(min(1, left()))
        limit = min(10, left())
        if not limit:
            break
        try:
            session.close()
            with closedAfter(session, left()):
                session.open(raise_on_error=True, timeout=limit)
                now = whichStart(session, min(10, left()))
            if now and now != before and left():
                took = round(time.monotonic() - started, 1)
                if not args.json:
                    out.show("stdout", f"The box is up again after {took:g} seconds\n".encode())
                return {"seconds": took}
            answered = True
            problem = None if now else "it does not say when it started"
        except consoleError as e:
            # One that the time limit cut short says nothing new of a box that has just answered.
            if left() or not answered:
                problem = "it does not run commands" if isinstance(e, consoleTimeoutError) else str(e)
    if problem:
        raise failure(f"the box went away, and was not back after {args.timeout:g} seconds: {problem}")
    raise failure(f"the box had not gone down {args.timeout:g} seconds after it was told to reboot")


def restart(args, target: box, out: screen) -> dict:
    """Restart a systemd service on the box."""
    service = args.service
    result = target.shell().run(RESTART.format(service=shlex.quote(service)), timeout=args.timeout)
    if result.exit_code == 200:
        raise failure(f"{service} was not restarted: the box has no systemd (no systemctl command), which this needs")
    if result.exit_code:
        reason = "it failed as soon as it started" if result.exit_code == 202 else result.stderr
        raise failure(f"{service} could not be restarted: {reason.strip() or f'exit code {result.exit_code}'}")
    return {"service": service}


class parser(argparse.ArgumentParser):
    """Reports wrong use in one line, and writes help to the caller's own standard output."""

    def error(self, message: str) -> None:
        raise failure(f"{message} (see --help)", 2)

    def _print_message(self, message: str, file=None) -> None:
        with contextlib.suppress(OSError):
            os.write(1, message.encode())


def makeParser() -> parser:
    """Describe the commands and their options."""
    common = parser(add_help=False)
    which = common.add_argument_group("which box", "Each can be given by the environment variable named instead.")
    which.add_argument("--config", "-config", metavar="FILE",
                       help='rack configuration, or "-" to read it from standard input (RAFT_CONFIG)')
    which.add_argument("--rack", dest="rackName", metavar="NAME", help="rack, or else the first (RAFT_RACK)")
    which.add_argument("--slot", dest="slotNumber", metavar="NUMBER", type=int,
                       help="slot in the rack, from 1, or else the first (RAFT_SLOT)")
    which.add_argument("--slotName", metavar="NAME", help="slot by its name (RAFT_SLOT_NAME)")
    which.add_argument("--device", metavar="NAME", help="device in the slot, or else dut (RAFT_DEVICE)")
    common.add_argument("--debug", "-debug", action="store_true", help="show the log of python_raft on standard error")
    asJson = parser(add_help=False)
    asJson.add_argument("--json", action="store_true", help="write one JSON object with the result or the error")
    overSsh = parser(add_help=False)
    overSsh.add_argument("--console", metavar="NAME",
                         help="SSH console to use, or else default or the first (RAFT_CONSOLE)")

    top = parser(prog="raft", description="Work a box with the controllers in its rack configuration.")
    commands = top.add_subparsers(dest="command", metavar="command", required=True, parser_class=parser)

    def add(work, *more, **options):
        each = commands.add_parser(work.__name__, parents=[common, *more], description=work.__doc__, help=work.__doc__,
                                   allow_abbrev=False, formatter_class=argparse.RawDescriptionHelpFormatter, **options)
        each.set_defaults(work=work, json=False, console=None)
        return each

    each = add(run, asJson, overSsh, epilog="""\
Options go before the command. One word is a line for the shell of the box: 'ls | wc -l'.
More words are one command, and reach it as they are here: ls "/my folder".

Exits with the exit code of the command, or 255 if it could not be run, 124 if the time ran
out and 130 after Ctrl-C. The last two end the command on the box, and pass on what it still
writes.""")
    each.add_argument("--tty", action="store_true",
                      help="give the command a terminal: programs then show each line as they write it, "
                           "and errors come with the output")
    each.add_argument("--timeout", type=seconds, metavar="SECONDS", help="time limit, or else none")
    each.add_argument("words", nargs=argparse.REMAINDER, metavar="command", help="command to run, with its arguments")
    each = add(console, epilog="""\
To leave, press Ctrl-] then . (Ctrl-] twice sends one to the box). Every other key, Ctrl-C too,
goes to the box. With input that is not a terminal, that is sent, and the console is left once
it has said nothing for 2 seconds.""")
    each.add_argument("name", nargs="?", help="console to join, or else default or the first (RAFT_CONSOLE)")
    each = add(copy, asJson, overSsh, epilog="""\
A path that starts with : is on the box, and without a / after that it is in the home folder.
With / at the end of the destination, it is the folder to copy into.
  copy app.tar :/tmp/          copy :/var/log/messages ./""")
    each.add_argument("--progress", action="store_true",
                      help='write lines on standard error for a program to read: "progress", the bytes copied and, '
                           "where it is known, the bytes in all")
    each.add_argument("--changed-only", action="store_true", help="pass over files that are the same, by checksum")
    each.add_argument("--timeout", type=seconds, metavar="SECONDS", help="time limit, or else none")
    each.add_argument("source", metavar="from", help="file or folder to copy")
    each.add_argument("destination", metavar="to", help="where to copy it")
    each = add(power, asJson)
    each.add_argument("--wait", type=seconds, default=5, metavar="SECONDS",
                      help="how long a cycle leaves the power off (default: 5)")
    each.add_argument("state", choices=("on", "off", "cycle"))
    each = add(key, asJson)
    each.add_argument("--delay", type=seconds, default=1, metavar="SECONDS",
                      help="wait after each key (default: 1)")
    each.add_argument("keys", nargs="+", metavar="key", help="key by its name in the key map, such as HOME")
    each = add(reboot, asJson, overSsh)
    each.add_argument("--timeout", type=seconds, default=300, metavar="SECONDS",
                      help="how long to wait for the box (default: 300)")
    each = add(restart, asJson, overSsh)
    each.add_argument("--timeout", type=seconds, default=120, metavar="SECONDS", help="time limit (default: 120)")
    each.add_argument("service", help="systemd service")
    return top


def fillIn(args) -> None:
    """Take the settings that were not given from the environment."""
    oneSlot = args.slotNumber is not None or args.slotName is not None
    for name, variable in SETTINGS.items():
        value = os.environ.get(variable)
        if getattr(args, name, None) is None and value and not (oneSlot and name.startswith("slot")):
            setattr(args, name, value)
    try:
        args.slotNumber = None if args.slotNumber is None else int(args.slotNumber)
    except ValueError:
        raise failure(f"RAFT_SLOT is not a number: {args.slotNumber}", 2) from None
    args.device = args.device or "dut"


def handleSignals() -> None:
    """Turn a request to end into an exception, unless it is being ignored, as under nohup."""
    last = float("-inf")

    def end(number, _):
        nonlocal last
        before, last = last, time.monotonic()
        if last - before > SAME_REQUEST:
            raise interrupted(number)

    for each in REQUESTS:
        if signal.getsignal(each) != signal.SIG_IGN:
            signal.signal(each, end)


def ignoreSignals() -> None:
    """Take no more requests to end, as what comes of one is settled."""
    for each in REQUESTS:
        signal.signal(each, signal.SIG_IGN)


def work(args, out: screen) -> dict:
    """Do what was asked, and turn what python_raft raises into a failure."""
    target = None
    try:
        if sys.version_info < (3, 10):
            raise ImportError("Python 3.10 or later is needed")
        # The package imports all of its modules as it is loaded, which takes longer than most
        # commands (#256). This stands in for it, so that only what is needed is loaded.
        package = ModuleType("framework.core")
        package.__path__ = [os.path.join(ROOT, "framework", "core")]
        sys.modules["framework.core"] = package
        from framework.core.commandModules.consoleInterface import consoleError
        target = box(args, out)
        try:
            return args.work(args, target, out)
        except consoleError as e:
            raise failure(str(e)) from e
    except ImportError as e:
        raise failure(f"the Python environment is not complete: run xts raft setup ({e})") from None
    finally:
        if target:
            target.close()


def main() -> int:
    """Run one command and return the exit code."""
    given = sys.argv[1:] or ["--help"]
    out = screen()
    handleSignals()
    asJson = "--json" in given
    runs = given[0] == "run"
    result = {"ok": False}
    try:
        args = makeParser().parse_args(given)
        asJson, out.debug = args.json, args.debug
        fillIn(args)
        result.update(work(args, out), ok=True)
        code = result.get("exit_code", 0)
        message = None
    except failure as e:
        result.update(e.fields)
        code, message = RUN_FAILED if runs and e.exitCode < TIMED_OUT else e.exitCode, str(e)
    except BrokenPipeError:
        # Whoever read the output has gone, as after head.
        return BY_SIGNAL + signal.SIGPIPE
    except KeyboardInterrupt as e:
        ignoreSignals()
        code, message = BY_SIGNAL + getattr(e, "number", signal.SIGINT), "interrupted"
        if out.lastError and runs:
            message += f": {out.lastError}"
    except SystemExit as e:
        if not e.code:
            return 0  # The help was shown.
        code, message = RUN_FAILED if runs else 1, out.lastError or "python_raft gave up"
    except Exception as e:
        if out.debug:
            traceback.print_exc()
        code, message = RUN_FAILED if runs else 1, str(e) or type(e).__name__
    if message:
        message = result["error"] = " ".join(out.hide(message).split())
    with contextlib.suppress(OSError):
        if asJson:
            out.show("stdout", (json.dumps(result) + "\n").encode())
        if message:
            out.showLast(f"raft: {message}\n")
    return code


if __name__ == "__main__":
    exitCode = main()
    ignoreSignals()  # One that comes as Python ends would change the exit code.
    sys.exit(exitCode)
