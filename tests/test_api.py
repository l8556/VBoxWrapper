# -*- coding: utf-8 -*-
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from conftest import ApiError
from vboxwrapper import VboxApi, VboxException, VirtualMachine, VirtualMachinException


def test_missing_bindings_are_reported(monkeypatch):
    VboxApi.deinit()
    monkeypatch.setitem(sys.modules, 'vboxapi', None)
    with pytest.raises(VboxException, match='not installed'):
        VirtualMachine('vm').is_registered()


@pytest.mark.parametrize('built, warns', [('old', True), ('new', False)])
def test_bindings_of_another_virtualbox_are_reported(manager, tmp_path, recwarn, built, warns):
    sdk = tmp_path / 'installer' / 'python' / 'vboxapi' / 'src' / 'vboxapi'
    sdk.mkdir(parents=True)
    (sdk / 'VirtualBox_constants.py').write_text('new')
    (tmp_path / 'VirtualBox_constants.py').write_text(built)
    manager.getSdkDir.return_value = str(tmp_path)
    sys.modules['vboxapi'].__file__ = str(tmp_path / '__init__.py')

    VboxApi.manager()

    assert any('another version of VirtualBox' in str(warning.message) for warning in recwarn) == warns


class TestGetMachine:
    def test_unregistered_machine_is_none(self, manager):
        manager.getVirtualBox().findMachine.side_effect = ApiError('Could not find', 0x80BB0001)
        assert VboxApi.get_machine('vm') is None
        with pytest.raises(VirtualMachinException, match='vm not exists'):
            VirtualMachine('vm').set_cpus(1)

    def test_other_errors_do_not_look_like_an_unregistered_machine(self, manager):
        manager.getVirtualBox().findMachine.side_effect = ApiError('RPC server is unavailable')
        with pytest.raises(VboxException, match='RPC server is unavailable'):
            VirtualMachine('vm').is_registered()


class TestSessions:
    def test_changes_are_saved_and_the_machine_is_unlocked(self, manager):
        with VboxApi.write_session(MagicMock()) as machine:
            machine.CPUCount = 2
        session = manager.openMachineSession.return_value
        session.machine.saveSettings.assert_called_once_with()
        session.unlockMachine.assert_called_once_with()

    def test_refused_change_is_not_saved_and_its_reason_is_kept(self, manager):
        session = manager.openMachineSession.return_value
        # the lock may be gone together with the machine
        session.unlockMachine.side_effect = ApiError('The session is not locked')
        with pytest.raises(VboxException, match='CPU: Invalid count'):
            with VboxApi.errors('CPU'), VboxApi.write_session(MagicMock()):
                raise ApiError('Invalid count')
        session.machine.saveSettings.assert_not_called()


class TestWaitProgress:
    def test_failure_has_the_text_of_virtualbox(self, manager):
        progress = MagicMock(completed=True, resultCode=1, errorInfo=SimpleNamespace(text='No such interface'))
        with pytest.raises(VirtualMachinException, match='Unable to start: No such interface'):
            VboxApi.wait_progress(progress, 'Unable to start')

    def test_failure_without_a_text_has_the_status(self, manager):
        progress = MagicMock(completed=True, resultCode=0x10, errorInfo=None)
        with pytest.raises(VirtualMachinException, match='Unable to start: 0x10'):
            VboxApi.wait_progress(progress, 'Unable to start')

    def test_timeout(self, manager, no_sleep):
        progress = MagicMock(completed=False)
        progress.waitForCompletion.side_effect = lambda milliseconds: time.sleep(milliseconds / 1000)
        with pytest.raises(VirtualMachinException, match='not finished in 2 sec'):
            VboxApi.wait_progress(progress, 'Unable to start', timeout=2000)


def test_machine_is_off_only_after_it_is_unlocked(manager, monkeypatch):
    """VirtualBox refuses to restore a snapshot while the machine is stopping or still locked."""
    machine = manager.getVirtualBox().findMachine.return_value
    machine.state, machine.sessionState = 11, 'SessionState_Locked'
    later = [(1, 'SessionState_Unlocking'), (1, 'SessionState_Unlocked')]

    def sleep(_seconds: float) -> None:
        machine.state, machine.sessionState = later.pop(0)

    monkeypatch.setattr('time.sleep', sleep)
    assert VirtualMachine('vm').wait_until_shutdown()
    assert not later


def test_failed_start_reports_its_reason(manager):
    machine = manager.getVirtualBox().findMachine.return_value
    machine.state = 1
    machine.launchVMProcess.return_value = MagicMock(
        completed=True, resultCode=1, errorInfo=SimpleNamespace(text='No such interface')
    )
    # the session of a machine that has not started is not locked, so closing it fails as well
    manager.getSessionObject.return_value.unlockMachine.side_effect = ApiError('The session is not locked')
    with pytest.raises(VirtualMachinException, match='No such interface'):
        VirtualMachine('vm').run(headless=True)
