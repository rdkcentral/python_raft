# Work a Box from the Command Line

The commands in [`xts/raft.xts`](../xts/raft.xts) work a box through [xts](https://github.com/rdkcentral/xts_core), with the controllers in its rack configuration and no Python to write. They need xts 2.1 or later and run on Linux and macOS.

## Setting Up

From a clone of this repository:

```bash
xts alias add xts/raft.xts --name raft
xts raft setup
```

`setup` makes the Python environment in `installation/VENV`, or brings it up to date. To use another one, set `RAFT_PYTHON` to its `python`.

## Commands

| Command | What it does | Asks first |
| --- | --- | --- |
| `xts raft run <command>` | Runs a command on the box, with its output as it comes, and ends with its exit code | |
| `xts raft console [name]` | Joins the SSH, serial or Telnet console. `Ctrl-]` then `.` leaves | |
| `xts raft copy <from> <to>` | Copies a file or a folder. A path that starts with `:` is on the box | |
| `xts raft key <key>...` | Presses keys of the remote control, such as `HOME` | |
| `xts raft power on` | Turns the power on | |
| `xts raft power off` | Turns the power off | Yes |
| `xts raft power cycle` | Turns the power off, and on again after 5 seconds | Yes |
| `xts raft reboot` | Reboots the box from its console, and waits until it has started again | Yes |
| `xts raft restart <service>` | Restarts a systemd service | Yes |

The commands that ask first are `safety: destructive` in xts. Give `--yes` after the name of the command to run one without the question, as a script must.

`xts raft help <command>` shows every option of a command.

## Which Box

| Option | Environment variable | Meaning |
| --- | --- | --- |
| `--config <file>` | `RAFT_CONFIG` | [Rack configuration](../examples/configs/example_rack_config.yml). `-` reads it from standard input |
| `--rack <name>` | `RAFT_RACK` | Rack. The first one if not given |
| `--slot <number>` | `RAFT_SLOT` | Slot in the rack, from 1. The first one if not given |
| `--slotName <name>` | `RAFT_SLOT_NAME` | Slot by its name. `--slot` goes before it |
| `--device <name>` | `RAFT_DEVICE` | Device in the slot. `dut` if not given |
| `--console <name>` | `RAFT_CONSOLE` | Console to use. If not given, the one named `default` if it will do, or the first that will |

An option goes before its environment variable, and options go after the name of the command:

```bash
export RAFT_CONFIG=~/racks/desk.yml
xts raft run --slot 2 uname -a
```

A configuration with a password in it need not be written to disk: `get-config | xts raft run --config - uname -a`. xts does not pass on other open files, so `/dev/fd/3` or `<(...)` works only with `xts/raft.sh`, which takes the same commands without xts.

Relative paths, such as that of a key map in the configuration, start from the current folder.

## Results

* A command that fails ends with a code that is not 0, and one line on standard error that says why. `--debug` shows the log of python_raft there too.
* `--json`, on every command but `console`, writes one JSON object to standard output: `{"ok": true, ...}`, or `{"ok": false, "error": "..."}`. For `run` it holds `exit_code`, `stdout` and `stderr`, and the output comes only at the end.
* Passwords in the configuration are taken out of errors and the log.

| Exit code | Meaning |
| --- | --- |
| Any | For `run`, the exit code of the command |
| 1 | The command failed |
| 2 | Wrong use |
| 255 | `run` could not run the command, or it ended without an exit code |
| 124 | The `--timeout` of `run` ran out |
| 130, 143 | Stopped by Ctrl-C, or told to end |

## Notes on Each Command

### run

It needs an SSH console. One word is a line for the shell of the box, and more words are one command, which reach it as they were typed:

```bash
xts raft run 'dmesg | tail -5'
xts raft run ls -l "/opt/my folder"
```

Ctrl-C, or `--timeout <seconds>` running out, ends the command on the box and all that it started. It is asked first, and made to end after a few seconds. What it still writes in that time is passed on.

What it left running in the background is ended too. That is found by the variable `RAFT_COMMAND`, which the command has in its environment, so two things are missed once the program that started them has ended: what was started with an environment cleared, as by `su -`, and everything on a box with no `/proc`.

`--tty` gives the command a terminal, of the size of yours, or 80 by 24 if you have none. Many programs hold their output back until they end unless it goes to a terminal, so use this to see each line as it is written:

```bash
xts raft run --tty ./my-test
```

Output and errors then come as one, on standard output (in `stdout` with `--json`), and each line ends with a carriage return and a line feed. Nothing can be typed to the command. For that, use `console`.

If the connection drops, nothing can tell the box. The command goes on there until it next writes output, and one that writes none goes on to its end.

### console

Every key goes to the box, Ctrl-C too, except `Ctrl-]` then `.`, which leaves. `Ctrl-]` twice sends one. The terminal is put back as it was however the command ends.

Input that is not a terminal is sent to the console. When it has ended, the console is left once it has said nothing for 2 seconds, or for 10 if it never answers. To run a command from a script use `run`, which knows when it has ended.

### copy

It needs an SSH console. `/` at the end of the destination means into that folder, and a path on the box without `/` at the start is in the home folder. `--changed-only` passes over files that are the same. [Copying files](modules/command_modules.md) says what happens to what is there.

```bash
xts raft copy --changed-only build/rootfs :/
xts raft copy :/var/log/messages logs/
```

Progress shows when standard error is a terminal, which it is with `xts/raft.sh` and not through xts. For a program, `--progress` writes it to standard error as lines, with xts too:

```text
progress 1048576 20971520
progress 20971520 20971520
```

These are the bytes copied and the bytes in all, which are left out for a folder from the box, as they are not known. A line comes at most five times a second, and one always comes at the end. Other lines there are errors, which start with `raft: `.

A copy that is stopped, by Ctrl-C, a request to end or `--timeout`, first removes what it had written, if the box still answers.

### power

`cycle` turns the power on again even if turning it off failed or it was interrupted. `--wait <seconds>` changes how long it stays off.

### key

Every key is looked up in the key map of the remote control first, and nothing is sent if one is missing. `--delay <seconds>` changes the wait of 1 second after each.

### reboot

The box has rebooted once its kernel, or for a container its first process, is not the one from before. A box that only drops the connection has not. `--timeout <seconds>` changes the limit of 300.
