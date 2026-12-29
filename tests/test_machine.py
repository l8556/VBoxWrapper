# -*- coding: utf-8 -*-
"""What the classes of a machine ask VirtualBox for."""
import os
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock

import pytest
from conftest import ApiError
from vboxwrapper import Vbox, VboxApi, VboxException, VirtualMachine, VirtualMachinException
from vboxwrapper.console import console


@pytest.fixture
def machine(manager) -> MagicMock:
    """A registered machine that is off."""
    machine = manager.getVirtualBox().findMachine.return_value
    machine.configure_mock(
        name='vm', id='{1}', state=1, accessible=True, sessionState='SessionState_Unlocked', sessionName='',
        settingsFilePath='vm.vbox'
    )
    return machine


@pytest.fixture
def locked(manager, machine) -> MagicMock:
    """The machine of an open session, only its settings can be changed."""
    return manager.openMachineSession.return_value.machine


@pytest.fixture
def finished() -> MagicMock:
    return MagicMock(completed=True, resultCode=0)


class TestPower:
    @pytest.mark.parametrize('headless, frontend, platform, environment', [
        (True, 'headless', 'win32', []), (False, 'gui', 'linux', ['DISPLAY=:1'])
    ])
    def test_run(self, manager, machine, finished, monkeypatch, headless, frontend, platform, environment):
        machine.launchVMProcess.return_value = finished
        monkeypatch.setattr(sys, 'platform', platform)
        monkeypatch.setenv('DISPLAY', ':1')
        monkeypatch.delenv('XAUTHORITY', raising=False)
        VirtualMachine('vm').run(headless=headless)
        machine.launchVMProcess.assert_called_once_with(manager.getSessionObject.return_value, frontend, environment)
        manager.getSessionObject.return_value.unlockMachine.assert_called_once_with()

    def test_running_machine_is_not_started_again(self, machine):
        machine.state = 5
        VirtualMachine('vm').run()
        machine.launchVMProcess.assert_not_called()

    @pytest.mark.parametrize('state, pressed', [(5, 1), (1, 0)])
    def test_shutdown_presses_the_button_of_a_running_machine(self, manager, machine, state, pressed):
        machine.state = state
        VirtualMachine('vm').shutdown()
        assert manager.openMachineSession.return_value.console.powerButton.call_count == pressed

    def test_stop_waits_until_the_machine_is_off(self, manager, machine, finished, monkeypatch):
        machine.state = 5

        def power_down():
            machine.state = 11
            return finished

        manager.openMachineSession.return_value.console.powerDown.side_effect = power_down
        monkeypatch.setattr('time.sleep', lambda _seconds: machine.configure_mock(state=1))
        VirtualMachine('vm').stop()
        assert machine.state == 1

    def test_stop_during_a_start_waits_for_its_end(self, manager, machine, finished, monkeypatch):
        """Ctrl+C in run() leaves the machine to VirtualBox, which goes on starting it."""
        machine.sessionState, machine.sessionName = 'SessionState_Spawning', 'headless'
        later = [(1, 'SessionState_Locked'), (10, 'SessionState_Locked'), (5, 'SessionState_Locked')]

        def sleep(_seconds):
            machine.state, machine.sessionState = later.pop(0)

        def power_down():
            assert machine.state == 5
            machine.configure_mock(state=1, sessionState='SessionState_Unlocked', sessionName='')
            return finished

        manager.openMachineSession.return_value.console.powerDown.side_effect = power_down
        monkeypatch.setattr('time.sleep', sleep)
        VirtualMachine('vm').stop()
        assert not later and machine.state == 1

    @pytest.mark.parametrize('state, pauses', [('Spawning', 1), ('Unlocked', 0)])
    def test_stop_of_a_start_that_fails(self, manager, machine, no_sleep, monkeypatch, state, pauses):
        """VirtualBox unlocks the machine, but keeps the name of its session."""
        machine.sessionState, machine.sessionName = f'SessionState_{state}', 'headless'
        pause = time.sleep

        def sleep(seconds):
            machine.sessionState = 'SessionState_Unlocked'
            pause(seconds)

        monkeypatch.setattr('time.sleep', sleep)
        VirtualMachine('vm').stop()
        assert len(no_sleep) == pauses
        manager.openMachineSession.assert_not_called()

    @pytest.mark.parametrize('session, name, seconds', [('Spawning', 'headless', 120), ('Locked', '', 0)])
    def test_stop_does_not_wait_forever(self, manager, machine, no_sleep, session, name, seconds):
        machine.sessionState, machine.sessionName = f'SessionState_{session}', name
        VirtualMachine('vm').stop(wait_until_shutdown=False)
        assert sum(no_sleep) == seconds
        manager.openMachineSession.assert_not_called()

    @pytest.mark.parametrize('state, warned', [('Locked', True), ('Unlocked', False)])
    def test_stop_tells_when_the_machine_is_not_free(self, machine, no_sleep, capsys, state, warned):
        machine.sessionState = f'SessionState_{state}'
        VirtualMachine('vm').stop()
        assert ('WARNING|vm|' in capsys.readouterr().out) is warned

    def test_stop_of_a_machine_that_is_off(self, manager, machine):
        VirtualMachine('vm').stop()
        manager.openMachineSession.assert_not_called()

    @pytest.mark.parametrize('call', [lambda vm: vm.stop(wait_until_shutdown=False), lambda vm: vm.shutdown()])
    def test_machine_between_two_states_has_no_console(self, manager, machine, capsys, call):
        machine.state = 5
        manager.openMachineSession.return_value.console = None
        call(VirtualMachine('vm'))
        assert 'No console' in capsys.readouterr().out

    def test_machine_that_does_not_go_down(self, machine, no_sleep):
        machine.state = 5
        assert VirtualMachine('vm').wait_until_shutdown(timeout=3) is False
        assert sum(no_sleep) == 3

    @pytest.mark.parametrize('state, running', [(5, True), (6, False), (1, False)])
    def test_power_status(self, machine, state, running):
        machine.state = state
        assert VirtualMachine('vm').power_status() is running


class TestWaiting:
    @pytest.mark.parametrize('status_bar', [True, False])
    @pytest.mark.parametrize('wait', [
        lambda vm, **options: vm.wait_logged_user(**options),
        lambda vm, **options: vm.network.wait_up(**options),
    ])
    def test_value_of_the_guest_is_waited_for(self, machine, no_sleep, wait, status_bar):
        answers = ['', '', 'value']
        machine.getGuestPropertyValue.side_effect = lambda _name: answers.pop(0)
        wait(VirtualMachine('vm'), status_bar=status_bar)
        assert not answers and sum(no_sleep) == 2

    def test_value_that_never_comes(self, machine, no_sleep):
        machine.getGuestPropertyValue.return_value = ''
        with pytest.raises(VirtualMachinException, match='Logged In Users List has expired'):
            VirtualMachine('vm').wait_logged_user(timeout=5)
        assert sum(no_sleep) == 5


class TestSettings:
    def test_processor_memory_and_audio(self, manager, locked):
        vm = VirtualMachine('vm')
        vm.set_cpus(3)
        vm.set_memory(2048)
        vm.nested_virtualization(True)
        vm.speculative_execution_control(False)
        assert (locked.CPUCount, locked.memorySize) == (3, 2048)
        assert [call.args for call in locked.platform.x86.setCPUProperty.call_args_list] == [
            ('CPUPropertyTypeX86_HWVirt', True), ('CPUPropertyTypeX86_SpecCtrl', False)
        ]
        for turn, driver in ((True, 'AudioDriverType_Default'), (False, 'AudioDriverType_Null')):
            vm.audio(turn)
            adapter = locked.audioSettings.adapter
            assert (adapter.enabled, adapter.audioDriver) == (turn, driver)
        assert locked.saveSettings.call_count == 6

    @pytest.mark.parametrize('method, name', [
        ('controller', 'OHCI'), ('ehci_controller', 'EHCI'), ('xhci_controller', 'XHCI')
    ])
    def test_usb_controller(self, locked, method, name):
        turn = getattr(VirtualMachine('vm').usb, method)
        other = SimpleNamespace(name='other', type='USBControllerType_other')
        locked.USBControllers = [other]
        turn(True)
        locked.addUSBController.assert_called_once_with(name, f'USBControllerType_{name}')

        locked.USBControllers = [other, SimpleNamespace(name='mine', type=f'USBControllerType_{name}')]
        turn(True)
        assert locked.addUSBController.call_count == 1
        turn(False)
        locked.removeUSBController.assert_called_once_with('mine')


class TestNetwork:
    @pytest.mark.parametrize('kind, attachment, attribute', [
        ('nat', 'NAT', None), ('Bridged', 'Bridged', 'bridgedInterface'),
        ('intnet', 'Internal', 'internalNetwork'), ('hostonly', 'HostOnly', 'hostOnlyInterface'),
    ])
    def test_adapter(self, locked, kind, attachment, attribute):
        adapter = locked.getNetworkAdapter.return_value = SimpleNamespace()
        VirtualMachine('vm').network.set_adapter(adapter_number='2', connect_type=kind, adapter_name='net')
        locked.getNetworkAdapter.assert_called_once_with(1)
        expected = {'enabled': True, 'attachmentType': f'NetworkAttachmentType_{attachment}'}
        assert vars(adapter) == expected | ({attribute: 'net'} if attribute else {})

    def test_adapter_that_is_turned_off_keeps_its_connection(self, locked):
        adapter = locked.getNetworkAdapter.return_value = SimpleNamespace()
        VirtualMachine('vm').network.set_adapter(turn=False, connect_type='bridged', adapter_name='net')
        assert vars(adapter) == {'enabled': False}

    def test_unknown_connection_changes_nothing(self, manager, machine):
        with pytest.raises(VirtualMachinException, match='nat, bridged, intnet, hostonly'):
            VirtualMachine('vm').network.set_adapter(connect_type='wifi')
        manager.openMachineSession.assert_not_called()

    def test_bridged_interfaces(self, manager, machine, capsys):
        bridged = MagicMock(interfaceType='HostNetworkInterfaceType_Bridged', id='{7}', IPAddress='10.0.0.1', status=1)
        bridged.name = 'Ethernet'
        manager.getVirtualBox().host.networkInterfaces = [bridged, MagicMock(interfaceType='other')]
        network = VirtualMachine('vm').network
        interface, = network.get_bridged_interfaces()
        assert (interface['Name'], interface['GUID'], interface['IPAddress']) == ('Ethernet', '7', '10.0.0.1')
        network.adapter_list()
        assert 'Ethernet: 10.0.0.1' in capsys.readouterr().out


class TestSnapshots:
    @staticmethod
    def tree() -> MagicMock:
        """clean -> (ready -> fonts, other)"""
        def snapshot(name, *children):
            result = MagicMock(id=f'{{{name}}}', timeStamp='1797105356123', description='', children=list(children))
            result.name = name
            return result

        return snapshot('clean', snapshot('ready', snapshot('fonts')), snapshot('other'))

    def test_list_follows_the_tree(self, machine):
        machine.findSnapshot.return_value = self.tree()
        machine.snapshotCount = 4
        assert VirtualMachine('vm').snapshot.list() == ['clean', 'ready', 'fonts', 'other']
        machine.snapshotCount = 0
        assert VirtualMachine('vm').snapshot.list() == []

    def test_info(self, machine, tmp_path):
        path = tmp_path / 'vm.vbox'
        path.touch()
        machine.settingsFilePath, machine.snapshotCount = str(path), 4
        machine.findSnapshot.return_value = machine.currentSnapshot = self.tree()
        snapshot = VirtualMachine('vm').snapshot
        clean = {'uuid': 'clean', 'name': 'clean', 'created': '2026-12-12T19:55:56Z', 'description': ''}
        assert snapshot.get_current_snapshot_info() == clean
        assert [info['name'] for info in snapshot.get_snapshots_info()] == ['clean', 'ready', 'fonts', 'other']
        machine.currentSnapshot = None
        assert snapshot.get_current_snapshot_info() == {}

    def test_restore(self, locked, finished):
        locked.restoreSnapshot.return_value = finished
        snapshot = VirtualMachine('vm').snapshot
        snapshot.restore()
        locked.restoreSnapshot.assert_called_with(locked.currentSnapshot)
        snapshot.restore('ready')
        locked.findSnapshot.assert_called_once_with('ready')
        locked.restoreSnapshot.assert_called_with(locked.findSnapshot.return_value)

    def test_restore_without_snapshots(self, locked):
        locked.currentSnapshot = None
        with pytest.raises(VirtualMachinException, match='has no snapshots'):
            VirtualMachine('vm').snapshot.restore()

    def test_changes(self, locked, finished):
        locked.takeSnapshot.return_value = finished, 'id'
        locked.deleteSnapshot.return_value = finished
        snapshot = VirtualMachine('vm').snapshot
        snapshot.take('new', 'why', pause=False)
        locked.takeSnapshot.assert_called_once_with('new', 'why', False)
        snapshot.rename('new', 'newer')
        assert locked.findSnapshot.return_value.name == 'newer'
        snapshot.delete('newer')
        locked.findSnapshot.assert_called_with('newer')
        locked.deleteSnapshot.assert_called_once_with(locked.findSnapshot.return_value.id)

    @pytest.mark.parametrize('name', ['', None])
    @pytest.mark.parametrize('change', [
        lambda snapshot, name: snapshot.delete(name), lambda snapshot, name: snapshot.rename(name, 'new')
    ])
    def test_empty_name_is_not_the_first_snapshot(self, locked, name, change):
        with pytest.raises(VirtualMachinException, match='name of the snapshot is empty'):
            change(VirtualMachine('vm').snapshot, name)
        locked.findSnapshot.assert_not_called()
        locked.deleteSnapshot.assert_not_called()

    def test_failure_is_reported(self, locked):
        locked.takeSnapshot.return_value = MagicMock(
            completed=True, resultCode=1, errorInfo=SimpleNamespace(text='No space left')
        ), 'id'
        with pytest.raises(VirtualMachinException, match='take the snapshot new: No space left'):
            VirtualMachine('vm').snapshot.take('new')


class TestInfo:
    def test_name_and_uuid(self, machine):
        uuid = '00000000-0000-0000-0000-000000000000'
        assert (VirtualMachine('vm').info.name, VirtualMachine('vm').info.uuid) == ('vm', '1')
        assert (VirtualMachine(uuid).info.name, VirtualMachine(uuid).info.uuid) == ('vm', uuid)
        machine.accessible = False
        # the messages still have to name the machine
        assert (VirtualMachine(uuid).info.name, VirtualMachine(uuid).name) == (None, uuid)

    def test_guest_properties(self, machine):
        machine.enumerateGuestProperties.return_value = (['/a', '/b'], ['1', '2'], [0, 0], ['', ''])
        machine.getGuestPropertyValue.return_value = None
        vm = VirtualMachine('vm')
        assert vm.get_guest_properties() == {'/a': '1', '/b': '2'}
        assert vm.get_info() == '/a="1"\n/b="2"'
        assert vm.get_parameter('/B', machine_readable_info=False) == '2'
        assert (vm.get_logged_user(), vm.network.get_ip(), vm.get_os_type()) == (None, None, '')

    def test_parameters_are_read_from_the_bindings(self, manager):
        class Machine:
            """What the bindings of Windows expose: a map of the properties next to the methods."""
            _prop_map_get_ = {'name': 1, 'OSTypeId': 2, 'method': 3, 'broken': 4, 'InternalAndReserved1': 5,
                              'TeleporterPassword': 6}
            name, OSTypeId, TeleporterPassword, accessible = 'vm', 'Ubuntu_64', 'secret', False

            def method(self):
                pass

            @property
            def broken(self):
                raise ApiError('The machine is not running')

        manager.getVirtualBox().findMachine.return_value = Machine()
        vm = VirtualMachine('vm')
        assert vm.get_parameters() == {'name': 'vm', 'OSTypeId': 'Ubuntu_64'}
        assert vm.get_parameter('ostypeid') == 'Ubuntu_64'

    def test_parameters_of_xpcom(self, manager):
        """What xpcom.client keeps on an object: (methods, getters, setters, constants) of every interface."""
        getters = {'name': (3, [()]), 'OSTypeId': (4, [()]), 'teleporterPassword': (5, [()]), 'groups': (6, [(), ()])}
        machine = SimpleNamespace(_interface_infos_={'a': ({'saveSettings': 7}, getters, {}, {}), 'b': None},
                                  name='vm', OSTypeId='Ubuntu_64', teleporterPassword='secret', accessible=False)
        manager.getVirtualBox().findMachine.return_value = machine
        assert VirtualMachine('vm').get_parameters() == {'name': 'vm', 'OSTypeId': 'Ubuntu_64'}

    @pytest.mark.parametrize('groups, first, names', [
        (['/Tests', '/Other/Tests'], 'Tests', ['Tests', 'Tests']), (['/'], None, ['']), ([], None, [])
    ])
    def test_groups(self, machine, groups, first, names):
        machine.groups = groups
        vm = VirtualMachine('vm')
        assert (vm.get_group_name(), vm.get_group_names()) == (first, names)

    def test_inaccessible_machine(self, machine):
        machine.accessible = False
        vm = VirtualMachine('vm')
        assert (vm.power_status(), vm.get_guest_properties(), vm.get_group_names()) == (False, {}, [])
        assert (vm.get_logged_user(), vm.get_info(machine_readable=True), vm.info.is_offline()) == (None, '', True)

    def test_default_machine_folder(self, manager, machine):
        manager.getVirtualBox().systemProperties.defaultMachineFolder = 'D:/vms'
        assert VirtualMachine('vm').info.default_vm_dir == 'D:/vms'

        type(manager.getVirtualBox()).systemProperties = PropertyMock(side_effect=ApiError('RPC server is unavailable'))
        with pytest.raises(VboxException, match='RPC server is unavailable'):
            VirtualMachine('vm').info.default_vm_dir

    def test_given_file_has_to_exist(self, machine):
        with pytest.raises(ValueError, match='not a file'):
            VirtualMachine('vm').info.config_path = 'nope.vbox'


def test_registered_machine_is_not_registered_again(manager, machine):
    VirtualMachine('vm').register('vm.vbox')
    manager.getVirtualBox().registerMachine.assert_not_called()


@pytest.mark.parametrize('state, call', [
    (5, lambda vm: vm.stop(wait_until_shutdown=False)), (1, lambda vm: vm.snapshot.restore('ready')),
    (1, lambda vm: vm.snapshot.delete('ready')), (1, lambda vm: vm.move_to('dir')),
])
def test_operation_is_waited_for(manager, machine, locked, state, call):
    """The calls return at once, an error comes only with the end of the operation."""
    failed = MagicMock(completed=True, resultCode=1, errorInfo=SimpleNamespace(text='No space left'))
    console = manager.openMachineSession.return_value.console
    for operation in (console.powerDown, locked.restoreSnapshot, locked.deleteSnapshot, locked.moveTo):
        operation.return_value = failed
    machine.state = state
    with pytest.raises(VirtualMachinException, match='No space left'):
        call(VirtualMachine('vm'))


def test_paths_do_not_depend_on_the_directory_of_virtualbox(manager, machine, locked, finished):
    """VirtualBox is another process with a working directory of its own."""
    vbox = manager.getVirtualBox()
    locked.moveTo.return_value = finished
    VirtualMachine('vm').move_to('new')
    locked.moveTo.assert_called_once_with(os.path.abspath('new'), 'basic')

    vbox.findMachine.side_effect = ApiError('Could not find', 0x80BB0001)
    VirtualMachine('vm').register('vms/vm.vbox')
    vbox.openMachine.assert_called_once_with(os.path.abspath('vms/vm.vbox'), '')


@pytest.mark.parametrize('name', ['vm [/tmp]', 'vm [old]', 'vm :x:', 'C:\\vms\\[new]', 'vms\\'])
def test_names_are_not_markup(machine, locked, finished, no_sleep, capsys, name):
    """rich raises for a closing tag it does not know and leaves out an opening one."""
    locked.restoreSnapshot.return_value = finished
    locked.findSnapshot.return_value.name = name
    machine.getGuestPropertyValue.side_effect = ['', name] * 2
    vm = VirtualMachine(name)
    vm.set_cpus(1)
    vm.snapshot.restore(name)
    for status_bar in (True, False):
        vm.wait_logged_user(status_bar=status_bar)
    vm.snapshot.rename(name, 'new')
    lines = capsys.readouterr().out.replace('\n', ' ')
    assert f'|INFO|{name}| Restoring snapshot: {name}' in lines and f'Snapshot {name} has been renamed to new' in lines
    assert console.render_str(f'[green]to {name}').plain == f'to {name}'  # as the last word too
    assert '[/]' not in lines and '[cyan]' not in lines


@pytest.mark.parametrize('outside', [False, True])
def test_remaining_files_follow_the_machine(machine, locked, tmp_path, outside):
    """The new directory may be inside of the old one, it must not be moved into itself."""
    old = tmp_path / 'vm'
    new = (tmp_path if outside else old) / 'group' / 'vm'
    (old / 'logs').mkdir(parents=True)
    for name in ('vm.vbox', 'notes.txt', 'logs/1.log'):
        (old / name).touch()
    machine.settingsFilePath = str(old / 'vm.vbox')

    def move(_directory, _kind):
        new.mkdir(parents=True)
        machine.settingsFilePath = str((old / 'vm.vbox').rename(new / 'vm.vbox'))
        return MagicMock(completed=True, resultCode=0)

    locked.moveTo.side_effect = move
    VirtualMachine('vm').move_to(str(new.parent), move_remaining_files=True, delete_old_directory=True)
    assert sorted(path.relative_to(new).as_posix() for path in new.rglob('*')) == [
        'logs', 'logs/1.log', 'notes.txt', 'vm.vbox'
    ]
    assert old.exists() is not outside
    assert outside or os.listdir(old) == ['group']


def test_running_machine_is_not_moved(manager, machine):
    machine.state = 5
    with pytest.raises(VirtualMachinException, match='must be powered off'):
        VirtualMachine('vm').move_to('dir')
    manager.openMachineSession.assert_not_called()


@pytest.mark.parametrize('inserted', [True, False])
def test_dvd_images_are_ejected_and_forgotten(manager, machine, locked, tmp_path, inserted):
    path = tmp_path / 'vm.vbox'
    path.write_text('<VirtualBox xmlns="http://www.virtualbox.org/"><Machine><MediaRegistry><DVDImages>'
                    '<Image uuid="{33}" location="a.iso"/></DVDImages></MediaRegistry></Machine></VirtualBox>')
    machine.settingsFilePath = str(path)
    # an image used by several machines is recorded in one of them, here in another one
    own, shared = MagicMock(id='33', hostDrive=False), MagicMock(id='44', hostDrive=False)
    manager.getVirtualBox().DVDImages = [own, shared]
    media = [('HardDisk', MagicMock(hostDrive=False)), ('DVD', None), ('DVD', MagicMock(hostDrive=True))]
    if inserted:
        media += [('DVD', own), ('DVD', shared)]
    machine.mediumAttachments = [
        SimpleNamespace(type=f'DeviceType_{kind}', medium=medium, controller='IDE', port=port, device=0)
        for port, (kind, medium) in enumerate(media)
    ]
    VirtualMachine('vm').storage.remove_dvd_images()
    ejected = [call.args for call in locked.unmountMedium.call_args_list]
    assert ejected == ([('IDE', 3, 0, True), ('IDE', 4, 0, True)] if inserted else [])
    assert manager.openMachineSession.called is inserted
    own.close.assert_called_once_with()
    shared.close.assert_not_called()


class TestVbox:
    @pytest.fixture(autouse=True)
    def machines(self, manager):
        machines = {
            'a': MagicMock(id='{1}', accessible=True, groups=['/Tests']),
            'b': MagicMock(id='{2}', accessible=True, groups=['/']),
            'broken': MagicMock(id='{3}', accessible=False),
        }
        for name, machine in machines.items():
            machine.name = name
        by_id = {machine.id.strip('{}'): machine for machine in machines.values()}
        vbox = manager.getVirtualBox()
        vbox.machines, vbox.machineGroups = list(machines.values()), ['/', '/Tests']

        def find(vm_id):
            if vm_id in by_id:
                return by_id[vm_id]
            raise ApiError('Could not find', 0x80BB0001)

        vbox.findMachine.side_effect = find

    def test_lists(self):
        vbox = Vbox()
        assert vbox.vm_list() == [['a', '1'], ['b', '2'], ['<inaccessible>', '3']]
        assert (vbox.get_vm_names('Tests'), vbox.get_vm_uuids('')) == (['a'], ['2'])
        assert vbox.get_group_list() == ['', 'Tests']
        assert (vbox.is_vm_registered('1'), vbox.is_vm_registered('nope')) == (True, False)

    def test_unknown_names_are_refused(self):
        vbox = Vbox()
        assert (vbox.check_vm_names('a'), vbox.check_vm_names(['a', 'b'])) == ('a', ['a', 'b'])
        with pytest.raises(VboxException, match='nope not exists'):
            vbox.check_vm_names(['a', 'nope'])
        with pytest.raises(VboxException, match='nope does not exist'):
            vbox.vm_list('nope')


class TestThreads:
    @staticmethod
    def run_in_thread(target) -> None:
        thread = threading.Thread(target=target)
        thread.start()
        thread.join()

    def test_worker_is_attached_once_and_detached(self, manager):
        VboxApi.manager()

        def work():
            with VboxApi.thread_context():
                VboxApi.vbox()

        self.run_in_thread(work)
        manager.initPerThread.assert_called_once_with()
        manager.deinitPerThread.assert_called_once_with()

        # the thread that owns the manager keeps it
        with VboxApi.thread_context():
            pass
        VboxApi.deinit_thread()
        assert manager.deinitPerThread.call_count == 1

    @pytest.mark.filterwarnings('ignore::RuntimeWarning')
    def test_worker_outlives_the_manager(self, manager):
        """deinit() of one thread must not leave another one with no manager."""
        def work():
            VboxApi.manager()
            self.run_in_thread(VboxApi.deinit)
            managers.append(VboxApi.manager())

        managers = []
        VboxApi.manager()
        self.run_in_thread(work)
        assert managers == [manager]
        VboxApi.deinit()
        assert manager.deinit.call_count == 2  # the worker has made a new one

        def end():
            VboxApi.manager()
            self.run_in_thread(VboxApi.deinit)
            VboxApi.deinit_thread()

        self.run_in_thread(end)
        manager.deinitPerThread.assert_not_called()

    @pytest.mark.filterwarnings('ignore::RuntimeWarning')
    def test_manager_made_outside_the_main_thread_is_reported(self, manager, recwarn):
        with pytest.warns(RuntimeWarning, match='from the main thread'):
            self.run_in_thread(VboxApi.manager)
