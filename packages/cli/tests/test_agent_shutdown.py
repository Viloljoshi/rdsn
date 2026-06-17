"""Ctrl-C (KeyboardInterrupt) must always tear down cleanly — no traceback.

Covers the agent's idempotent / interrupt-safe ``stop()`` and the top-level
``run()`` guard that turns any stray KeyboardInterrupt into a clean exit 130.
"""

import pytest

from radiantshield_cli import __main__ as cli
from radiantshield_cli.agent import Agent
from radiantshield_cli.config import load_config


def _agent(rs_home):
    return Agent(load_config(), listen_port=0, edge_ae="RS_TEST")


def test_stop_is_idempotent(rs_home):
    """A second stop() (e.g. double Ctrl-C) must be a no-op, not a crash."""
    a = _agent(rs_home)
    a.stop()
    assert a._stopped is True
    a.stop()  # must not raise (was: RuntimeError: release unlocked lock)


def test_stop_swallows_keyboardinterrupt_during_teardown(rs_home):
    """If a teardown step is interrupted by a second Ctrl-C, stop() absorbs it."""
    a = _agent(rs_home)

    class _Boom:
        def stop(self):
            raise KeyboardInterrupt  # simulate Ctrl-C landing inside scp.stop()

    a._scp = _Boom()
    a.stop()  # must NOT propagate the KeyboardInterrupt
    assert a._stopped is True


def test_stop_continues_past_a_failing_step(rs_home):
    """One failing teardown step must not skip the others."""
    a = _agent(rs_home)
    closed = {"stow": False, "client": False}

    class _BadScp:
        def stop(self):
            raise RuntimeError("scp teardown blew up")

    class _Stow:
        def shutdown(self):
            closed["stow"] = True

    class _Client:
        def close(self):
            closed["client"] = True

    a._scp = _BadScp()
    a._stow_server = _Stow()
    a._client = _Client()
    a.stop()  # swallows the RuntimeError, still closes the rest
    assert closed == {"stow": True, "client": True}


def test_run_converts_keyboardinterrupt_to_clean_exit(monkeypatch):
    """The top-level run() turns a KeyboardInterrupt into SystemExit(130),
    never a traceback."""
    monkeypatch.setattr(cli, "app", lambda: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(SystemExit) as exc:
        cli.run()
    assert exc.value.code == 130
