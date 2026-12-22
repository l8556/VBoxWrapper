# -*- coding: utf-8 -*-
"""Settings of a machine under the names `VBoxManage showvminfo --machinereadable` gives them."""
from ...api import VboxApi

# Names showvminfo shortens in its own way, the rest of the enum values are reported in lower case.
_STATES = {'PoweredOff': 'poweroff', 'AbortedSaved': 'aborted-saved', 'Stuck': 'gurumeditation'}
_ATTACHMENTS = {'Internal': 'intnet'}
# Name of the parameter and the attribute of INetworkAdapter holding the network of the attachment type.
_NETWORKS = {
    'Bridged': ('bridgeadapter', 'bridgedInterface'),
    'HostOnly': ('hostonlyadapter', 'hostOnlyInterface'),
    'Internal': ('intnet', 'internalNetwork'),
    'NATNetwork': ('nat-network', 'NATNetwork'),
}


def read_parameters(machine) -> dict:
    """
    Read the main settings of a machine.
    :param machine: IMachine object of an accessible machine.
    :return: Dictionary with parameter names and their string values.
    """
    return {**_read_system(machine), **_read_network(machine), **_read_storage(machine)}


def _on_off(value) -> str:
    return 'on' if value else 'off'


def _enum(enum: str, value: int) -> str:
    return VboxApi.enum_name(enum, value).lower()


def _read_system(machine) -> dict:
    constants = VboxApi.constants()
    platform, graphics, audio = machine.platform, machine.graphicsAdapter, machine.audioSettings.adapter
    state = VboxApi.state_name(machine.state)
    usb_types = [
        VboxApi.enum_name('USBControllerType', controller.type)
        for controller in VboxApi.array(machine, 'USBControllers')
    ]
    snapshot = machine.currentSnapshot

    parameters = {
        'name': machine.name,
        'groups': ','.join(VboxApi.array(machine, 'groups')),
        'platformArchitecture': _enum('PlatformArchitecture', platform.architecture),
        'ostype': VboxApi.vbox().getGuestOSType(machine.OSTypeId).description,
        'UUID': str(machine.id).strip('{}'),
        'CfgFile': machine.settingsFilePath,
        'SnapFldr': machine.snapshotFolder,
        'LogFldr': machine.logFolder,
        'hardwareuuid': str(machine.hardwareUUID).strip('{}'),
        'memory': str(machine.memorySize),
        'vram': str(graphics.VRAMSize),
        'cpuexecutioncap': str(machine.CPUExecutionCap),
        'chipset': _enum('ChipsetType', platform.chipsetType),
        'firmware': VboxApi.enum_name('FirmwareType', machine.firmwareSettings.firmwareType),
        'cpus': str(machine.CPUCount),
        'rtcuseutc': _on_off(platform.RTCUseUTC),
        'VMState': _STATES.get(state, state.lower()),
        'graphicscontroller': _enum('GraphicsControllerType', graphics.graphicsControllerType),
        'monitorcount': str(graphics.monitorCount),
        'accelerate3d': _on_off(graphics.isFeatureEnabled(constants.GraphicsFeature_Acceleration3D)),
        'audio': _enum('AudioDriverType', audio.audioDriver) if audio.enabled else 'none',
        'audio_out': _on_off(audio.enabledOut),
        'audio_in': _on_off(audio.enabledIn),
        'clipboard': _enum('ClipboardMode', machine.clipboardMode),
        'draganddrop': _enum('DnDMode', machine.DnDMode),
        'usb': _on_off('OHCI' in usb_types),
        'ehci': _on_off('EHCI' in usb_types),
        'xhci': _on_off('XHCI' in usb_types),
        'defaultfrontend': machine.defaultFrontend,
        'SessionName': machine.sessionName,
    }
    if platform.architecture == constants.PlatformArchitecture_x86:
        parameters['nested-hw-virt'] = _on_off(platform.x86.getCPUProperty(constants.CPUPropertyTypeX86_HWVirt))
    if snapshot is not None:
        parameters |= {
            'CurrentSnapshotName': snapshot.name,
            'CurrentSnapshotUUID': str(snapshot.id).strip('{}'),
        }
    return parameters


def _read_network(machine) -> dict:
    platform = machine.platform
    count = VboxApi.vbox().getPlatformProperties(platform.architecture).getMaxNetworkAdapters(platform.chipsetType)
    parameters = {}

    # Adapters are numbered from 1 in VBoxManage and from 0 in the API.
    for number in range(1, count + 1):
        adapter = machine.getNetworkAdapter(number - 1)
        if not adapter.enabled:
            parameters[f'nic{number}'] = 'none'
            continue

        attachment = VboxApi.enum_name('NetworkAttachmentType', adapter.attachmentType)
        if attachment in _NETWORKS:
            name, attribute = _NETWORKS[attachment]
            parameters[f'{name}{number}'] = getattr(adapter, attribute)
        parameters |= {
            f'macaddress{number}': adapter.MACAddress,
            f'cableconnected{number}': _on_off(adapter.cableConnected),
            f'nic{number}': _ATTACHMENTS.get(attachment, attachment.lower()),
            # the enum calls the Intel cards I82540EM, showvminfo calls them 82540EM
            f'nictype{number}': VboxApi.enum_name('NetworkAdapterType', adapter.adapterType).replace('I8', '8'),
        }
    return parameters


def _read_storage(machine) -> dict:
    parameters = {}
    for number, controller in enumerate(VboxApi.array(machine, 'storageControllers')):
        parameters |= {
            f'storagecontrollername{number}': controller.name,
            f'storagecontrollertype{number}': VboxApi.enum_name('StorageControllerType', controller.controllerType),
            f'storagecontrollerportcount{number}': str(controller.portCount),
        }

    for attachment in VboxApi.array(machine, 'mediumAttachments'):
        medium, slot = attachment.medium, f'{attachment.port}-{attachment.device}'
        parameters[f'{attachment.controller}-{slot}'] = medium.location if medium is not None else 'emptydrive'
        if medium is not None:
            parameters[f'{attachment.controller}-ImageUUID-{slot}'] = str(medium.id).strip('{}')
    return parameters
