"""A local SSH server that behaves enough like a switch for the tests (127.0.0.1 only)."""
import asyncio

import asyncssh

USER, PASSWORD = "netadmin", "switch-Pass-123"


class FakeSwitch:
    def __init__(self, key=None, cli=None, prompt="SW1>", **opts):
        """cli: {command: output}; then it answers like IOS, with a banner, echo and a prompt."""
        self.cli, self.prompt, self.commands = cli, prompt, []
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

        async def ios(process):
            out = lambda text: process.stdout.write(text.replace("\n", "\r\n").encode())
            out("\nAuthorized staff only #\nCall IT>")       # a banner that looks like a prompt
            await process.stdout.drain()
            await asyncio.sleep(0.1)
            out("\n\n" + sw.prompt)
            while line := await process.stdin.readuntil(b"\r"):
                cmd = line.decode().strip()
                sw.commands.append(cmd)
                if cmd == "exit":
                    break
                out(cmd + "\n")
                text = sw.cli.get(cmd, "" if cmd.startswith("terminal ") else "           ^\n% Invalid input detected at '^' marker.\n")
                for i in range(0, len(text), 700):
                    out(text[i:i + 700])
                    await process.stdout.drain()
                    await asyncio.sleep(0)
                out("\n" + sw.prompt)
            process.exit(0)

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
            Server, "127.0.0.1", 0, server_host_keys=[self.key], process_factory=shell if self.cli is None else ios,
            encoding=None, line_editor=False, **self.opts)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()
