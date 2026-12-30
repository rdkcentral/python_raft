# Command Modules

**Directory:** `framework/core/commandModules`

**Purpose:**

The command modules facilitate seamless interaction with various console-based systems, including SSH, serial, and Telnet.
They offer a comprehensive set of essential methods, such as `write`, `read_all`, `read_until`, `open`, and `close`, which are 
universally applicable across different types of consoles. These methods streamline the execution of commands, retrieval of data 
and management of sessions within tests.

**Running a command and attaching:**

| Method | Consoles | Gives |
| --- | --- | --- |
| `run(command, timeout=60)` | SSH | A result with `exit_code`, `stdout` and `stderr` |
| `attach(columns=80, rows=24, term="xterm")` | SSH, serial, Telnet | A stream of raw bytes, for a person at a terminal or a program |
| `open(raise_on_error=True)` | SSH, serial, Telnet | `consoleOpenError` with the reason, instead of only a log entry |

```python
result = session.run("systemctl is-active my-service", timeout=20)
if result.exit_code != 0:
    log.error(result.stderr)

with session.attach(columns=100, rows=30) as stream:
    stream.write(b"top\n")
    stream.resize(132, 50)
    screen = stream.read(timeout=5)
```

* `run` raises `consoleTimeoutError`, which holds the output so far, when the command does not finish in time. It is also a `TimeoutError`. The command may still be running on the device, unless `end_command=True` was given.
* `run(command, on_output=...)` calls `on_output("stdout" or "stderr", data)` with the bytes as they come, one call at a time but from other threads than the caller's. The result then holds no output. If it raises, `run` stops waiting and raises the same.
* `run(command, end_command=True)` ends the command on the device, with all that it started, when `run` stops waiting for it: at the time limit, at Ctrl-C, or when `on_output` raises. What it still writes is kept or handed on, except to an `on_output` that raised. That needs the connection. [Work a Box from the Command Line](../xts_commands.md#run) says what can be missed.
* `run(command, terminal=(80, 24, "xterm"))` gives the command a terminal, by its columns, rows and type. Programs then write each line at once. Output and errors come as one, as `stdout`, with `\r\n` at the end of each line.
* `open` on an SSH console takes a `timeout` in seconds for each step of connecting and logging in.
* `run` and `attach` open an SSH connection that is not open. Each uses its own channel, so the shell behind `write` is not disturbed.
* `read` on a stream returns empty bytes once the stream has ended, and raises `TimeoutError` when nothing came in time.
* One thread may read a stream while another writes, and any thread may close it.
* `attach` on a Telnet console that is not open connects without logging in, and leaves that to the person. The connection closes with the stream.
* A serial or Telnet stream takes what the console receives, so `read_until` and `read_all` are not to be used until it is closed.
* Only SSH uses the size of the terminal. The others ignore it.

**Copying files:**

| Method | Consoles | Gives |
| --- | --- | --- |
| `copy_to(local, remote)` | SSH | The paths on the device of the files that were sent |
| `copy_from(remote, local)` | SSH | The paths on this computer of the files that were written |

```python
session.copy_to("build/app", "/opt/app")                 # /opt/app is the copy
session.copy_to("build/app", "/opt/")                    # so is this: "/" at the end means into
session.copy_to("build/rootfs", "/", changed_only=True)  # merged into what is there
session.copy_from("/var/log", "logs/", timeout=120, progress=lambda done, total: print(done, total))
```

Both take a file or a folder, and go over the connection of the console, so its key, proxy and `known_hosts` apply.

| Option | Meaning | Default |
| --- | --- | --- |
| `changed_only` | Files with the same content on both sides are not copied again | `False` |
| `timeout` | Time limit for the whole copy, in seconds | No limit |
| `progress` | Called, on another thread, with the bytes copied and the bytes in all. The second is `None` for a folder from the device. If it raises, the copy is given up | None |

*What the device needs:* a shell, `tar`, `chmod`, `mkdir`, `mv`, `rm`, `rmdir`, `ln` and `sync`, and, to copy from it, `find`, `ls` and `cat`. BusyBox has them all. No SFTP server is needed, and none is used if there is one, so a copy does the same on every device. `changed_only` also needs `sha256sum` or `md5sum`, and `ls`: without a checksum program every file is copied.

*What happens to what is already there,* the same in both directions:

| Copied | Destination | Result |
| --- | --- | --- |
| File | Nothing, or a file | The file is there, with the permissions of the source |
| File | Folder | `consoleError`. End the destination with `/` to copy into the folder |
| Folder | Nothing | The folder is made, with the permissions of the source |
| Folder | Folder | Merged. Files of the same name are replaced; other files, and the permissions of folders that exist, stay |
| Folder | File | `consoleError` |

* Folders above the destination are made if they are missing.
* The whole destination is looked at first. If one name inside a folder does not fit, nothing is changed.
* A path on the device that does not start with `/` is in the home folder. `~/` works too.
* A link given as the source is followed. Links inside a folder are copied as links.
* A link at the final name of a file is replaced, not followed.
* `copy_from` does not write through a link inside the local folder: it raises `consoleError`.
* Permissions are kept, setuid included. Owners and time stamps are not: files belong to the user who logs in.

*Changes* are told by content, by checksum. Time stamps are not looked at, as the clock of a device is often wrong. Permissions are set even when the content is the same.

*When a copy fails* it raises `consoleError` with the reason, or `consoleTimeoutError`.

* Files are written beside the final names, in folders named `.raft-` and a random number, and renamed once all have arrived. A final name never holds part of a file, and a program that is running can be replaced.
* The device needs room for the new files beside the old ones.
* If the renaming itself is cut off, some files of a folder can be new and others old.
* If the connection is lost, a `.raft-` folder can stay on the device. After any other failure it is removed.

**Optional console settings in the rack configuration:**

| Setting | Consoles | Value | Default |
| --- | --- | --- | --- |
| `key` | SSH | Path of the private key to log in with, for a device that refuses passwords | The password |
| `key_only` | SSH | `true` to offer that key and nothing else: no key from `~/.ssh` or an SSH agent, and no password. For a device that refuses after a few tries. `password` then only unlocks the key file | `false` |
| `known_hosts` | SSH | Path of a known hosts file. A host whose key is not in it, or has changed, is refused | Any key is accepted |
| `proxy` | SSH, Telnet | A SOCKS5 proxy, `socks5h://[user:password@]host[:port]`. It looks up the host name | None |
| `dataBits` | serial | 5, 6, 7 or 8 | 8 |
| `parity` | serial | `None`, `Even`, `Odd`, `Mark` or `Space` | `None` |
| `stopBits` | serial | 1, 1.5 or 2 | 1 |
| `flowControl` | serial | `None`, `xonxoff`, `rtscts` or `dsrdtr` | `None` |

---