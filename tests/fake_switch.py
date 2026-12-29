"""A local SSH server that behaves enough like a switch for the tests (127.0.0.1 only)."""
import asyncssh

USER, PASSWORD = "netadmin", "switch-Pass-123"


class FakeSwitch:
    def __init__(self, key=None, **opts):
        self.key = key or asyncssh.generate_private_key("ssh-rsa", key_size=2048)
        self.opts = opts
        self.logins: list[tuple[str, str]] = []
        self.connections = 0
        self.received = b""
        self.sizes: list[tuple[int, int]] = []
        self.port = None

    async def __aenter__(self):
        sw = self

        class Server(asyncssh.SSHServer):
            def connection_made(self, conn):
                sw.connections += 1

            def begin_auth(self, username):
                return True

            def password_auth_supported(self):
                return True

            def validate_password(self, username, password):
                sw.logins.append((username, password))
                return (username, password) == (USER, PASSWORD)

        async def shell(process):
            sw.sizes.append(process.term_size[:2])
            process.stdout.write(b"SW1#")
            while True:
                try:
                    data = await process.stdin.read(4096)
                except asyncssh.TerminalSizeChanged as e:
                    sw.sizes.append((e.width, e.height))
                    continue
                if not data:
                    break
                sw.received += data
                process.stdout.write(data)
                if b"exit\r" in sw.received:
                    break
            process.exit(0)

        self.server = await asyncssh.create_server(
            Server, "127.0.0.1", 0, server_host_keys=[self.key], process_factory=shell,
            encoding=None, line_editor=False, **self.opts)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()
