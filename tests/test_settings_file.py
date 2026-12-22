# -*- coding: utf-8 -*-
"""The .vbox file: read for the machines VirtualBox does not know, left to VirtualBox for the others."""
from unittest.mock import MagicMock, PropertyMock

import pytest
from conftest import ApiError
from vboxwrapper import VirtualMachine

SETTINGS = '''<?xml version="1.0"?>
<VirtualBox xmlns="http://www.virtualbox.org/" version="1.19-windows">
  <Machine uuid="{1}" name="vm" currentSnapshot="{22}">
    <MediaRegistry>
      <DVDImages>
        <Image uuid="{33}" location="D:/a.iso"/>
        <Image uuid="{44}" location="D:/b.iso"/>
      </DVDImages>
    </MediaRegistry>
    <Snapshot uuid="{11}" name="clean" timeStamp="2026-12-10T10:00:00Z">
      <Snapshots>
        <Snapshot uuid="{22}" name="ready" timeStamp="2026-12-12T19:50:03Z">
          <Description>- Updates
- Fonts</Description>
        </Snapshot>
      </Snapshots>
    </Snapshot>
  </Machine>
</VirtualBox>
'''


@pytest.fixture
def settings(manager, tmp_path):
    manager.getVirtualBox().findMachine.side_effect = ApiError('Could not find', 0x80BB0001)
    path = tmp_path / 'vm.vbox'
    path.write_text(SETTINGS, encoding='utf-8')
    return path


def test_snapshots(settings):
    snapshot = VirtualMachine('vm', config_path=str(settings)).snapshot
    ready = {'uuid': '22', 'name': 'ready', 'created': '2026-12-12T19:50:03Z', 'description': '- Updates\n- Fonts'}
    assert snapshot.get_current_snapshot_info() == ready
    assert [info['name'] for info in snapshot.get_snapshots_info()] == ['clean', 'ready']


def test_dvd_images_are_removed_from_the_file(settings):
    storage = VirtualMachine('vm', config_path=str(settings)).storage
    assert [image['location'] for image in storage.get_dvd_images] == ['D:/a.iso', 'D:/b.iso']
    storage.remove_dvd_images()
    assert storage.get_dvd_images == []
    assert settings.with_suffix('.vbox.bak').read_text(encoding='utf-8') == SETTINGS


def test_file_of_a_registered_machine_is_left_to_virtualbox(manager, settings):
    """VirtualBox would write the settings it holds in memory over the edited file."""
    machine = manager.getVirtualBox().findMachine
    machine.side_effect = None
    machine.return_value.settingsFilePath = str(settings)
    machine.return_value.accessible = True
    storage = VirtualMachine('vm').storage
    images = [MagicMock(id=uuid) for uuid in ('33', '44', '55')]
    images[0].close.side_effect = ApiError('still attached to 1 virtual machines')
    removed_meanwhile = MagicMock()
    type(removed_meanwhile).id = PropertyMock(side_effect=ApiError('The object is not ready'))
    manager.getVirtualBox().DVDImages = [removed_meanwhile, *images]
    manager.openMachineSession.return_value.machine.mediumAttachments = []

    storage.remove_dvd_images()

    assert [image.close.called for image in images] == [True, True, False]
    assert settings.read_text(encoding='utf-8') == SETTINGS


def test_registered_file_replaces_the_one_known_before(manager, settings, tmp_path):
    """The old copy of the machine is still on the disk, its snapshots are not the ones to read."""
    vm = VirtualMachine('vm', config_path=str(settings))
    new = tmp_path / 'new' / 'vm.vbox'

    def register(_machine) -> None:
        manager.getVirtualBox().findMachine.side_effect = None
        manager.getVirtualBox().findMachine.return_value.settingsFilePath = str(new)

    manager.getVirtualBox().registerMachine.side_effect = register
    vm.register(str(new))
    assert vm.info.config_path == str(new)


def test_move_leaves_the_given_copy_alone(manager, tmp_path):
    """The caller works with a copy of the machine, VirtualBox moves the one it has loaded."""
    for name in ('live', 'copy', 'new'):
        (tmp_path / name).mkdir()
        (tmp_path / name / 'vm.vdi').write_text(name)
        (tmp_path / name / 'vm.vbox').write_text(SETTINGS)
    (tmp_path / 'live' / 'notes.txt').write_text('live')
    (tmp_path / 'live' / 'vm.vdi').unlink()  # moved by VirtualBox

    machine = manager.getVirtualBox().findMachine.return_value
    machine.state, machine.settingsFilePath = 1, str(tmp_path / 'live' / 'vm.vbox')

    def move(_directory, _type):
        machine.settingsFilePath = str(tmp_path / 'new' / 'vm.vbox')
        return MagicMock(completed=True, resultCode=0)

    manager.openMachineSession.return_value.machine.moveTo.side_effect = move
    vm = VirtualMachine('vm', config_path=str(tmp_path / 'copy' / 'vm.vbox'))
    vm.move_to(str(tmp_path), move_remaining_files=True, delete_old_directory=True)

    assert (tmp_path / 'new' / 'vm.vdi').read_text() == 'new'
    assert (tmp_path / 'new' / 'notes.txt').read_text() == 'live'
    assert (tmp_path / 'copy' / 'vm.vdi').exists() and not (tmp_path / 'live').exists()


def test_files_that_cannot_be_moved_stay(manager, tmp_path, monkeypatch, capsys):
    for name in ('old', 'new'):
        (tmp_path / name).mkdir()
        (tmp_path / name / 'vm.vbox').write_text(SETTINGS)
    (tmp_path / 'old' / 'notes.txt').write_text('old')
    machine = manager.getVirtualBox().findMachine.return_value
    machine.state, machine.settingsFilePath = 1, str(tmp_path / 'old' / 'vm.vbox')

    def move(_directory, _type):
        machine.settingsFilePath = str(tmp_path / 'new' / 'vm.vbox')
        return MagicMock(completed=True, resultCode=0)

    manager.openMachineSession.return_value.machine.moveTo.side_effect = move
    monkeypatch.setattr('shutil.move', MagicMock(side_effect=PermissionError('in use')))
    VirtualMachine('vm').move_to(str(tmp_path), move_remaining_files=True, delete_old_directory=True)

    assert (tmp_path / 'old' / 'notes.txt').read_text() == 'old'
    printed = capsys.readouterr().out
    assert 'Could not move notes.txt: in use' in printed and '2 files are left' in printed


def test_unregistered_machine_without_a_file(settings):
    vm = VirtualMachine('vm')
    assert vm.info.config_path is None and vm.vm_dir is None
    with pytest.raises(ValueError, match='Config path is not found'):
        vm.snapshot.get_current_snapshot_info()
