"""Bounded, non-PTY SSH execution using Roxy-WI's existing credentials."""
import codecs
import select
import shlex
import time
from contextlib import contextmanager
from functools import partial


class RemoteError(RuntimeError):
    pass


class RemoteTimeout(RemoteError):
    pass


class RemoteOutputLimit(RemoteError):
    pass


class Remote:
    def __init__(self, server):
        self.server = server

    @contextmanager
    def session(self):
        """Share authentication across commands, keeping each channel independent."""
        from app.modules.server.ssh import ssh_connect

        with ssh_connect(self.server.ip, connect_timeout=8, banner_timeout=15) as connection:
            yield partial(_run, connection)

    def run(self, argv, *, data=None, timeout=45, allowed=(0,), on_stdout=None, sudo=True):
        with self.session() as run:
            return run(argv, data=data, timeout=timeout, allowed=allowed, on_stdout=on_stdout, sudo=sudo)


def _run(connection, argv, *, data=None, timeout=45, allowed=(0,), on_stdout=None, sudo=True):
    command = ['sudo', '-n', '--', *argv] if sudo else argv
    channel = connection.ssh.get_transport().open_session(timeout=8)
    try:
        channel.settimeout(timeout)
        channel.exec_command(shlex.join(command))
        if data is not None:
            channel.sendall(data.encode('utf-8'))
        channel.shutdown_write()
        output, errors = bytearray(), bytearray()
        decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        deadline = time.monotonic() + timeout
        while True:
            if channel.recv_ready():
                chunk = channel.recv(65536)
                output.extend(chunk)
                if on_stdout is not None:
                    on_stdout(decoder.decode(chunk))
            if channel.recv_stderr_ready():
                errors.extend(channel.recv_stderr(65536))
            if len(output) + len(errors) > 2 * 1024 * 1024:
                raise RemoteOutputLimit('Remote output exceeded the size limit')
            if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                break
            if time.monotonic() >= deadline:
                raise RemoteTimeout('Remote operation timed out; inspect cluster state before retrying')
            select.select([channel], [], [], 0.1)
        code = channel.recv_exit_status()
        if on_stdout is not None:
            on_stdout(decoder.decode(b'', final=True))
        if code not in allowed:
            # stderr may contain resource passwords or complete CIB fragments.
            raise RemoteError(f'Cluster command failed (exit {code}); inspect the node journal')
        return output.decode('utf-8', errors='replace')
    finally:
        channel.close()
