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

* `run` raises `consoleTimeoutError`, which holds the output so far, when the command does not finish in time. It is also a `TimeoutError`. The command may still be running on the device.
* `run` and `attach` open an SSH connection that is not open. Each uses its own channel, so the shell behind `write` is not disturbed.
* `read` on a stream returns empty bytes once the stream has ended, and raises `TimeoutError` when nothing came in time.
* One thread may read a stream while another writes, and any thread may close it.
* `attach` on a Telnet console that is not open connects without logging in, and leaves that to the person. The connection closes with the stream.
* A serial or Telnet stream takes what the console receives, so `read_until` and `read_all` are not to be used until it is closed.
* Only SSH uses the size of the terminal. The others ignore it.

**Optional console settings in the rack configuration:**

| Setting | Consoles | Value | Default |
| --- | --- | --- | --- |
| `known_hosts` | SSH | Path of a known hosts file. A host whose key is not in it, or has changed, is refused | Any key is accepted |
| `proxy` | SSH, Telnet | A SOCKS5 proxy, `socks5h://[user:password@]host[:port]`. It looks up the host name | None |
| `dataBits` | serial | 5, 6, 7 or 8 | 8 |
| `parity` | serial | `None`, `Even`, `Odd`, `Mark` or `Space` | `None` |
| `stopBits` | serial | 1, 1.5 or 2 | 1 |
| `flowControl` | serial | `None`, `xonxoff`, `rtscts` or `dsrdtr` | `None` |

---