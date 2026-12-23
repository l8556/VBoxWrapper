# -*- coding: utf-8 -*-
"""The settings under the names of showvminfo. The fake enums know no values, so a name stands for its value."""
from types import SimpleNamespace as Object
from unittest.mock import MagicMock

import pytest
from conftest import ApiError
from vboxwrapper import VirtualMachine


def snapshot(name: str, *children, description: str = '') -> Object:
    return Object(id=f'{{{name}}}', name=name, description=description, children=list(children))


@pytest.fixture
def machine(manager) -> MagicMock:
    """A machine with one disk, an empty drive and no network."""
    vbox = manager.getVirtualBox()
    properties = vbox.getPlatformProperties.return_value
    properties.configure_mock(maxBootPosition=4, serialPortCount=2, parallelPortCount=1)
    properties.getMaxNetworkAdapters.return_value = 2
    vbox.sharedFolders = []

    machine = vbox.findMachine.return_value
    machine.configure_mock(
        state=1, accessible=True, lastStateChange='1797105356012', stateFilePath='', description='', sessionName='',
        groups=['/a', '/b'], USBControllers=[Object(type='XHCI')], sharedFolders=[], currentSnapshot=None,
        keyboardHIDType='PS2Keyboard', dnDMode='HostToGuest', id='{1}', settingsFilePath=__file__,
        storageControllers=[Object(
            name='SATA', controllerType='IntelAhci', instance=0, maxPortCount=30, portCount=3,
            maxDevicesPerPortCount=1, bootable=True
        )],
        mediumAttachments=[
            Object(controller='SATA', port=0, device=0, type='DeviceType_HardDisk', passthrough=False, hotPluggable=False,
                   nonRotational=True, discard=False, medium=Object(location='D:/vm.vdi', id='{9}')),
            Object(controller='SATA', port=1, device=0, type='DeviceType_DVD', isEjected=True, medium=None),
        ],
    )
    machine.getEncryptionSettings.side_effect = ApiError('This VM is not encrypted')
    machine.getBootOrder.side_effect = ['', 'Floppy', 'HardDisk', 'Network', 'Null'].__getitem__
    machine.getNetworkAdapter.return_value = Object(enabled=False)
    machine.getSerialPort.return_value = machine.getParallelPort.return_value = Object(enabled=False)
    machine.platform.architecture = 'PlatformArchitecture_x86'
    machine.firmwareSettings.firmwareType = 'BIOS'
    machine.nonVolatileStore.nonVolatileStorageFile = ''
    machine.audioSettings.adapter.audioDriver = 'DirectSound'
    machine._prop_map_get_ = {'groups': 1, 'state': 2}
    vbox.getGuestOSType.return_value.description = 'Ubuntu (64-bit)'
    return machine


def read(_machine) -> dict:
    return VirtualMachine('vm').info._get_settings()


def test_system(machine):
    # COM finds DnDMode as well, XPCOM only the exact name
    settings = read(machine)
    assert {
        'VMState': 'poweroff', 'VMStateChangeTime': '2026-12-12T19:55:56.012000000', 'encryption': 'disabled',
        'groups': '/a,/b', 'usb': 'off', 'xhci': 'on', 'hidkeyboard': 'ps2kbd',
        'draganddrop': 'hosttoguest', 'UUID': '1',
        'boot1': 'floppy', 'boot2': 'disk', 'boot3': 'net', 'boot4': 'none',
        'uart1': 'off', 'uart2': 'off', 'lpt1': 'off', 'nic1': 'none', 'nic2': 'none',
    }.items() <= settings.items()
    # showvminfo leaves these out when there is nothing to tell
    assert not {'SecureBoot', 'NvramFile', 'description', 'VMStateFile', 'SessionName', 'CurrentSnapshotName'} & {*settings}


@pytest.mark.parametrize('state, name', [('Locked', 'headless'), ('Unlocked', None)])
def test_session_name(machine, state, name):
    """A start that has failed leaves the name on the machine."""
    machine.sessionName, machine.sessionState = 'headless', f'SessionState_{state}'
    assert read(machine).get('SessionName') == name


def test_parameter(machine):
    """IMachine has groups as well, but as a list."""
    names = ('groups', 'ostype', 'cfgfile', 'vmstate', 'audio', 'pae', 'platformArchitecture', 'STATE')
    assert [VirtualMachine('vm').get_parameter(name) for name in names] == [
        '/a,/b', 'Ubuntu (64-bit)', __file__, 'poweroff', 'dsound', 'on', 'PlatformArchitecture_x86', '1'
    ]


def test_unknown_os_type(manager, machine):
    machine.OSTypeId = 'Future_64'
    manager.getVirtualBox().getGuestOSType.side_effect = ApiError("'Future_64' is not a valid Guest OS type")
    assert VirtualMachine('vm').get_parameter('ostype') == 'Future_64'


def test_unknown_parameter(machine):
    assert VirtualMachine('vm').get_parameter('nope') is None


def test_password_is_not_shown(machine):
    machine.teleporterPassword = 'secret'
    assert 'secret' not in read(machine).values()


@pytest.mark.parametrize('created', [True, False])
def test_secure_boot(machine, created):
    machine.firmwareSettings.firmwareType = 'EFI'
    machine.nonVolatileStore = MagicMock(nonVolatileStorageFile='vm.nvram')
    if created:
        machine.nonVolatileStore.uefiVariableStore.secureBootEnabled = 1
    else:
        machine.nonVolatileStore = type('Store', (), {
            'nonVolatileStorageFile': 'vm.nvram',
            'uefiVariableStore': property(MagicMock(side_effect=ApiError('The UEFI NVRAM is not initialized')))
        })()
    settings = read(machine)
    assert (settings['NvramFile'], settings.get('SecureBoot')) == ('vm.nvram', 'on' if created else None)


def test_storage(machine):
    settings = read(machine)
    assert {name: value for name, value in settings.items() if name.startswith('SATA')} == {
        'SATA-0-0': 'D:/vm.vdi', 'SATA-ImageUUID-0-0': '9', 'SATA-hot-pluggable-0-0': 'off',
        'SATA-nonrotational-0-0': 'on', 'SATA-discard-0-0': 'off',
        'SATA-1-0': 'emptydrive', 'SATA-IsEjected-1-0': 'on', 'SATA-2-0': 'none',
    }
    assert (settings['storagecontrollername0'], settings['storagecontrollerbootable0']) == ('SATA', 'on')


def test_mounted_image(machine):
    machine.mediumAttachments = [Object(
        controller='IDE', port=1, device=0, type='DeviceType_DVD', passthrough=True, isEjected=False,
        temporaryEject=True, nonRotational=False, discard=False, medium=Object(location='a.iso', id='{8}')
    )]
    assert {
        'IDE-1-0': 'a.iso', 'IDE-IsEjected-1-0': 'off', 'IDE-tempeject-1-0': 'on', 'IDE-dvdpassthrough-1-0': 'on',
    }.items() <= read(machine).items()


@pytest.mark.parametrize('attachment, attribute, expected', [
    ('Bridged', 'bridgedInterface', {'nic1': 'bridged', 'bridgeadapter1': 'net'}),
    ('HostOnly', 'hostOnlyInterface', {'nic1': 'hostonly', 'hostonlyadapter1': 'net'}),
    ('Internal', 'internalNetwork', {'nic1': 'intnet', 'intnet1': 'net'}),
    ('NATNetwork', 'NATNetwork', {'nic1': 'natnetwork', 'nat-network1': 'net'}),
    ('Generic', 'genericDriver', {'nic1': 'Generic', 'generic1': 'net'}),
])
def test_network(machine, attachment, attribute, expected):
    adapter = Object(
        enabled=True, attachmentType=attachment, MACAddress='080027D62410', cableConnected=True,
        adapterType='I82540EM', lineSpeed=0, **{attribute: 'net'}
    )
    machine.getNetworkAdapter.side_effect = [adapter, Object(enabled=False)].__getitem__
    common = {'macaddress1': '080027D62410', 'cableconnected1': 'on', 'nictype1': '82540EM', 'nicspeed1': '0'}
    assert (common | expected | {'nic2': 'none'}).items() <= read(machine).items()


@pytest.mark.parametrize('name, expected', [('Virtio', 'virtio'), ('Am79C973', 'Am79C973'), ('ELNK1', '3C501'), ('I82543GC', '82543GC')])
def test_network_card(machine, name, expected):
    machine.getNetworkAdapter.return_value = MagicMock(attachmentType='Null', adapterType=name)
    assert read(machine)['nictype1'] == expected


def test_nat(machine):
    engine = MagicMock(
        network='', localhostReachable=1, forwardBroadcast=0, enableTFTP=0, redirects=['ssh,1,127.0.0.1,2222,,22']
    )
    engine.getNetworkSettings.return_value = (0, 0, 128, 0, 0)
    machine.getNetworkAdapter.return_value = MagicMock(attachmentType='NAT', NATEngine=engine)
    assert {
        'nic1': 'nat', 'natnet1': 'nat', 'mtu': '0', 'sockSnd': '64', 'sockRcv': '128', 'tcpWndRcv': '64',
        'localhostReachable': '1', 'enableTFTP': '0', 'Forwarding(0)': 'ssh,tcp,127.0.0.1,2222,,22',
    }.items() <= read(machine).items()


def test_rules_of_two_nat_adapters_are_not_mixed(machine):
    adapters = []
    for rules in (['ssh,1,,2222,,22'], ['rdp,1,,3390,,3389', 'web,1,,8080,,80']):
        engine = MagicMock(network='', localhostReachable=1, forwardBroadcast=0, enableTFTP=0, redirects=rules)
        engine.getNetworkSettings.return_value = (0, 0, 0, 0, 0)
        adapters.append(MagicMock(attachmentType='NAT', NATEngine=engine))
    machine.getNetworkAdapter.side_effect = adapters.__getitem__
    settings = read(machine)
    assert settings['Forwarding(0)'] == 'ssh,tcp,,2222,,22' and 'Forwarding(1)' not in settings


@pytest.mark.parametrize('mode, server, expected', [
    ('Disconnected', False, 'disconnected'), ('HostDevice', False, 'path'), ('RawFile', False, 'file,path'),
    ('HostPipe', True, 'server,path'), ('HostPipe', False, 'client,path'),
    ('TCP', True, 'tcpserver,path'), ('TCP', False, 'tcpclient,path'),
])
def test_ports(machine, mode, server, expected):
    machine.getSerialPort.return_value = Object(
        enabled=True, IOAddress=0x3F8, IRQ=4, hostMode=mode, server=server, path='path', uartType='U16550A'
    )
    machine.getParallelPort.return_value = Object(enabled=True, IOBase=0x378, IRQ=7, path='lpt')
    assert {
        'uart1': '0x03f8,4', 'uartmode1': expected, 'uarttype1': '16550A', 'lpt1': '0x0378,7', 'lptmode1': 'lpt'
    }.items() <= read(machine).items()


def test_shared_folders(manager, machine):
    manager.getVirtualBox().sharedFolders = [Object(name='all', hostPath='D:/all')]
    machine.sharedFolders = [Object(name='one', hostPath='D:/one'), Object(name='two', hostPath='D:/two')]
    assert {
        'SharedFolderNameGlobalMapping1': 'all', 'SharedFolderPathGlobalMapping1': 'D:/all',
        'SharedFolderNameMachineMapping2': 'two', 'SharedFolderPathMachineMapping2': 'D:/two',
    }.items() <= read(machine).items()


def test_snapshots(machine):
    fonts = snapshot('fonts', description='why')
    machine.currentSnapshot = fonts
    machine.findSnapshot.return_value = snapshot('clean', snapshot('ready', fonts), snapshot('other'))
    settings = read(machine)
    assert {name: value for name, value in settings.items() if 'SnapshotName' in name} == {
        'SnapshotName': 'clean', 'SnapshotName-1': 'ready', 'SnapshotName-1-1': 'fonts', 'SnapshotName-2': 'other',
        'CurrentSnapshotName': 'fonts',
    }
    assert (settings['CurrentSnapshotNode'], settings['CurrentSnapshotUUID']) == ('SnapshotName-1-1', 'fonts')
    assert settings['SnapshotDescription-1-1'] == 'why' and 'SnapshotDescription' not in settings
