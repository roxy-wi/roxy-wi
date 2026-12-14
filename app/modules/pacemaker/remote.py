"""Bounded, non-PTY SSH execution using Roxy-WI's existing credentials."""
import codecs
import select
import shlex
import time


class RemoteError(RuntimeError):
    pass


class Remote:
    def __init__(self, server):
        self.server = server

    def run(self, argv, *, data=None, timeout=45, allowed=(0,), on_stdout=None, sudo=True, cred_id=None):
        from app.modules.server.ssh import ssh_connect

        if cred_id is not None and sudo:
            raise ValueError('Alternate credentials cannot run privileged commands')
        options = {} if cred_id is None else {'cred_id': cred_id}
        command = ['sudo', '-n', '--', *argv] if sudo else argv
        with ssh_connect(self.server.ip, connect_timeout=8, banner_timeout=15, **options) as connection:
            channel = connection.ssh.get_transport().open_session(timeout=8)
            channel.settimeout(timeout)
            try:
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
                        raise RemoteError('Remote output exceeded the size limit')
                    if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                        break
                    if time.monotonic() >= deadline:
                        raise RemoteError('Remote operation timed out; inspect cluster state before retrying')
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
