"""SSH core: host keys, one login attempt, old algorithms, settings. Local fake switch only."""
import asyncio

import asyncssh
import pytest
import yaml

from fake_switch import PASSWORD, USER, FakeSwitch
from netmon.config import Device, load_config
from netmon.credentials import Secret
from netmon.db import Database
from netmon.ssh import HostKeyProblem, HostKeys, SshConnector, SshError


def dev(sw, legacy=False):
    return Device("SW1", "127.0.0.1", ssh_port=sw.port, ssh_legacy=legacy)


def connector(tmp_path):
    return SshConnector(HostKeys(Database(str(tmp_path / "s.db"))), timeout=10)


async def trusted_open(c, d, password=PASSWORD):
    with pytest.raises(HostKeyProblem) as e:
        await c.open(d, USER, Secret(password), 80, 24)
    c.keys.accept(d.name, e.value.key, "admin1")
    return await c.open(d, USER, Secret(password), 80, 24)


async def read_until(shell, what: bytes, seconds=5):
    out = b""
    async with asyncio.timeout(seconds):
        while what not in out:
            chunk = await shell.read()
            assert chunk, f"closed before {what!r}: {out!r}"
            out += chunk
    return out


def test_unknown_key_is_asked_before_any_password_is_sent(tmp_path):
    async def run():
        async with FakeSwitch() as sw:
            c = connector(tmp_path)
            with pytest.raises(HostKeyProblem) as e:
                await c.open(dev(sw), USER, Secret(PASSWORD), 80, 24)
            assert e.value.fingerprint == sw.key.get_fingerprint()
            assert not e.value.changed and sw.logins == []
    asyncio.run(run())


def test_shell_works_after_accepting_the_key(tmp_path):
    async def run():
        async with FakeSwitch() as sw:
            c = connector(tmp_path)
            sh = await trusted_open(c, dev(sw))
            await read_until(sh, b"SW1#")
            await sh.write(b"show clock\r")
            await read_until(sh, b"show clock")
            sh.resize(120, 40)
            await sh.write(b"x")
            await read_until(sh, b"x")
            assert sw.sizes == [(80, 24), (120, 40)]
            await sh.write(b"exit\r")
            while await sh.read():
                pass
            await sh.close()
            assert sw.logins == [(USER, PASSWORD)]
    asyncio.run(run())


@pytest.mark.parametrize("new_type", ["ssh-rsa", "ssh-ed25519"])
def test_changed_key_blocks_until_accepted(tmp_path, new_type):
    async def run():
        c = connector(tmp_path)
        async with FakeSwitch() as sw:
            await (await trusted_open(c, dev(sw))).close()
            old = sw.key.get_fingerprint()
        async with FakeSwitch(asyncssh.generate_private_key(new_type)) as sw2:
            with pytest.raises(HostKeyProblem) as e:
                await c.open(dev(sw2), USER, Secret(PASSWORD), 80, 24)
            assert e.value.changed and e.value.previous == old
            assert e.value.fingerprint == sw2.key.get_fingerprint()
            assert sw2.logins == []
            c.keys.accept("SW1", e.value.key, "admin1")
            await (await c.open(dev(sw2), USER, Secret(PASSWORD), 80, 24)).close()
    asyncio.run(run())


def test_wrong_password_is_tried_once_and_never_shown(tmp_path):
    async def run():
        async with FakeSwitch() as sw:
            c = connector(tmp_path)
            with pytest.raises(SshError) as e:
                await trusted_open(c, dev(sw), "wrong-Pass-999")
            assert e.value.code == "login"
            assert "wrong-Pass-999" not in str(e.value) and e.value.__cause__ is None
            assert sw.logins == [(USER, "wrong-Pass-999")]
    asyncio.run(run())


@pytest.mark.parametrize("old", [
    {"encryption_algs": ["aes128-cbc", "3des-cbc"]},
    {"kex_algs": ["diffie-hellman-group14-sha1"]},
    {"kex_algs": ["diffie-hellman-group1-sha1"]},
    {"server_host_key_algs": ["ssh-rsa"]},
], ids=["cbc", "group14-sha1", "group1-sha1", "ssh-rsa"])
def test_old_switch_needs_ssh_legacy(tmp_path, old):
    async def run():
        async with FakeSwitch(**old) as sw:
            c = connector(tmp_path)
            with pytest.raises(SshError) as e:
                await c.open(dev(sw), USER, Secret(PASSWORD), 80, 24)
            assert e.value.code == "algorithms" and "ssh_legacy" in str(e.value)
            sh = await trusted_open(c, dev(sw, legacy=True))
            await read_until(sh, b"SW1#")
            await sh.close()
    asyncio.run(run())


def test_nothing_listening(tmp_path):
    async def run():
        async with FakeSwitch() as sw:
            d = dev(sw)
        with pytest.raises(SshError) as e:
            await connector(tmp_path).open(d, USER, Secret(PASSWORD), 80, 24)
        assert e.value.code == "unreachable"
    asyncio.run(run())


def test_silent_host_times_out(tmp_path):
    async def run():
        server = await asyncio.start_server(lambda r, w: asyncio.sleep(30), "127.0.0.1", 0)
        d = Device("SW1", "127.0.0.1", ssh_port=server.sockets[0].getsockname()[1])
        c = SshConnector(HostKeys(Database(str(tmp_path / "s.db"))), timeout=0.5)
        with pytest.raises(SshError) as e:
            await c.open(d, USER, Secret(PASSWORD), 80, 24)
        assert e.value.code == "unreachable"
        server.close()
    asyncio.run(run())


BASE = {"devices": [{"name": "SW1", "host": "10.0.0.1"}]}


def cfg_of(tmp_path, **extra):
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump({**BASE, **extra}))
    return load_config(p)


def test_settings(tmp_path):
    c = cfg_of(tmp_path)
    assert c.ssh.terminal is False and (c.devices[0].ssh_port, c.devices[0].ssh_legacy) == (22, False)
    c = cfg_of(tmp_path, ssh={"terminal": True, "idle_minutes": 5},
               devices=[{"name": "OLD", "host": "10.0.0.2", "ssh_legacy": True, "ssh_port": 2222}])
    assert c.ssh.terminal and c.ssh.idle_minutes == 5
    assert c.devices[0].ssh_legacy and c.devices[0].ssh_port == 2222
    with pytest.raises(ValueError, match="auth.enabled"):
        cfg_of(tmp_path, ssh={"terminal": True}, auth={"enabled": False})
    for bad in ({"idle_minutes": 0}, {"max_per_user": 0}, {"max_total": 500}, {"nope": 1}, {"password": "x"}):
        with pytest.raises(ValueError):
            cfg_of(tmp_path, ssh=bad)
