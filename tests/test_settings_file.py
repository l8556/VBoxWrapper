# -*- coding: utf-8 -*-
"""Machines VirtualBox does not know are read from their .vbox file."""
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
    images = [type('Image', (), {'id': uuid, 'location': '', 'close': lambda self: closed.append(self.id)})()
              for uuid in ('33', '44', '55')]
    closed = []
    manager.getVirtualBox().DVDImages = images
    manager.openMachineSession.return_value.machine.mediumAttachments = []

    storage.remove_dvd_images()

    assert closed == ['33', '44']
    assert settings.read_text(encoding='utf-8') == SETTINGS


def test_unregistered_machine_without_a_file(settings):
    vm = VirtualMachine('vm')
    assert vm.info.config_path is None and vm.vm_dir is None
    with pytest.raises(ValueError, match='Config path is not found'):
        vm.snapshot.get_current_snapshot_info()
