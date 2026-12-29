# -*- coding: utf-8 -*-
import ctypes
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from conftest import ApiError
from vboxwrapper import FileUtils, VboxApi, VboxException, VirtualMachine, VirtualMachinException


def test_missing_bindings_are_reported(monkeypatch):
    VboxApi.deinit()
    monkeypatch.setitem(sys.modules, 'vboxapi', None)
    with pytest.raises(VboxException, match='not installed'):
        VirtualMachine('vm').is_registered()


def test_virtualbox_that_does_not_start_is_reported(manager):
    sys.modules['vboxapi'].VirtualBoxManager = MagicMock(side_effect=ApiError('Server execution failed'))
    with pytest.raises(VboxException, match='Unable to connect to VirtualBox: Server execution failed'):
        VirtualMachine('vm').is_registered()
    assert 'Server execution failed' in FileUtils('vm', 'user', 'secret', 'linux').run_cmd('ls').stderr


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
    @pytest.mark.parametrize('session, sharing', [('shared_session', True), ('write_session', False)])
    def test_lock(self, manager, session, sharing):
        """Only a shared lock is given on a running machine, only the other one keeps others from the settings."""
        with getattr(VboxApi, session)('machine'):
            manager.openMachineSession.assert_called_once_with('machine', fPermitSharing=sharing)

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

    @pytest.mark.skipif(sys.platform != 'win32', reason='there is no COM')
    def test_text_of_an_error_of_com(self, manager):
        """The address of the object is taken from its printed form, which is up to pywin32."""
        import pythoncom
        alloc = ctypes.WinDLL('oleaut32').SysAllocString
        alloc.restype, alloc.argtypes = ctypes.c_void_p, [ctypes.c_wchar_p]
        out = ctypes.POINTER(ctypes.c_void_p)

        def answer(value):
            def function(_this, *arguments):
                arguments[-1][0] = value() if value else _this
                return 0
            return function

        query = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, out)(answer(None))
        count = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(lambda _this: 1)
        source = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, out)(answer(lambda: alloc('source')))
        description = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, out)(answer(lambda: alloc('Нет сети')))
        # IErrorInfo: QueryInterface, AddRef, Release, GetGUID, GetSource, GetDescription
        functions = (query, count, count, source, source, description)
        table = (ctypes.c_void_p * 6)(*[ctypes.cast(function, ctypes.c_void_p) for function in functions])
        error = ctypes.c_void_p(ctypes.addressof(table))
        info = SimpleNamespace(
            _oleobj_=pythoncom.ObjectFromAddress(ctypes.addressof(error), pythoncom.IID_IDispatch)
        )
        manager.type = 'MSCOM'
        assert VboxApi._progress_error(SimpleNamespace(resultCode=1, errorInfo=info)) == 'Нет сети'
        del info  # it is released while its functions are still there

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


@pytest.mark.parametrize('state, raises', [(6, True), (11, False)])
def test_stop_of_a_machine_that_goes_down_on_its_own(manager, state, raises):
    """Stopping counts as an online state, but it is what stop() is called for."""
    machine = manager.getVirtualBox().findMachine.return_value
    machine.state = state
    manager.openMachineSession.return_value.console.powerDown.side_effect = ApiError('is being powered down')
    if raises:
        with pytest.raises(VirtualMachinException, match='is being powered down'):
            VirtualMachine('vm').stop()
    else:
        VirtualMachine('vm').stop(wait_until_shutdown=False)


@pytest.mark.parametrize('state', [6, 11])
def test_machine_that_is_not_ready_is_not_taken_for_a_started_one(manager, state):
    machine = manager.getVirtualBox().findMachine.return_value
    machine.state = state
    machine.launchVMProcess.side_effect = ApiError('The machine is already locked by a session')
    with pytest.raises(VirtualMachinException, match='already locked'):
        VirtualMachine('vm').run()


@pytest.mark.parametrize('answered', [(), ('accessible',), ('accessible', 'state')])
@pytest.mark.parametrize('call', [
    lambda vm: vm.run(), lambda vm: vm.stop(), lambda vm: vm.shutdown(), lambda vm: vm.wait_until_shutdown(),
    lambda vm: vm.move_to('dir'), lambda vm: (vm.power_status(), vm.name), lambda vm: vm.get_group_name(),
    lambda vm: vm.get_logged_user(), lambda vm: vm.network.get_ip(), lambda vm: vm.snapshot.get_snapshots_info(),
    lambda vm: vm.get_info(machine_readable=True), lambda vm: vm.storage.remove_dvd_images(),
])
def test_errors_of_a_machine_have_the_type_of_the_package(manager, call, answered):
    """VirtualBox may stop answering at any moment, also between two reads."""
    class DeadMachine:
        def __getattr__(self, name):
            if name in answered:
                return 1
            raise ApiError('RPC server is unavailable')

    manager.getVirtualBox().findMachine.return_value = DeadMachine()
    with pytest.raises(VirtualMachinException, match='RPC server is unavailable'):
        call(VirtualMachine('00000000-0000-0000-0000-000000000000'))
