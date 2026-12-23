# -*- coding: utf-8 -*-
"""A stand-in for the vboxapi bindings, so the tests run on hosts without VirtualBox."""
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest

from vboxwrapper import VboxApi


class ApiError(Exception):
    """What COM and XPCOM raise: a status code and a text."""

    def __init__(self, text: str, status: int = 0x80004005):
        super().__init__(text)
        self.status = status


class Constants(SimpleNamespace):
    """Enum values the code compares or orders, any other constant is its own name."""

    VBOX_E_OBJECT_NOT_FOUND = 0x80BB0001
    MachineState_PoweredOff = 1
    MachineState_Running = MachineState_FirstOnline = 5
    MachineState_Paused = 6
    MachineState_Starting = 10
    MachineState_Stopping = MachineState_LastOnline = 11

    def __getattr__(self, name: str) -> str:
        return name

    @staticmethod
    def all_values(enum: str) -> dict:
        return {
            'MachineState': {'PoweredOff': 1, 'Running': 5, 'FirstOnline': 5, 'Stopping': 11},
            'NATProtocol': {'UDP': 0, 'TCP': 1},
        }.get(enum, {})


@pytest.fixture
def manager(monkeypatch):
    """The fake VirtualBoxManager the package gets instead of the real one."""
    manager = MagicMock(type='XPCOM', oXcptClass=ApiError, constants=Constants())
    manager.getSdkDir.return_value = 'no sdk'
    manager.xcptGetMessage.side_effect = str
    manager.xcptToString.side_effect = hex
    manager.xcptIsEqual.side_effect = lambda error, status: error.status == status
    manager.getArray.side_effect = getattr

    bindings = ModuleType('vboxapi')
    bindings.__file__ = 'vboxapi/__init__.py'
    bindings.VirtualBoxManager = lambda: manager
    VboxApi.deinit()
    monkeypatch.setitem(sys.modules, 'vboxapi', bindings)
    yield manager
    VboxApi.deinit()


@pytest.fixture
def no_sleep(monkeypatch) -> list:
    """Make the pauses pass at once and collect them."""
    now, pauses = [0.0], []

    def sleep(seconds: float) -> None:
        now[0] += seconds
        pauses.append(seconds)

    monkeypatch.setattr('time.sleep', sleep)
    monkeypatch.setattr('time.monotonic', lambda: now[0])
    return pauses
