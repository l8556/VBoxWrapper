# -*- coding: utf-8 -*-
"""
Settings of a machine under the names `VBoxManage showvminfo --machinereadable` gives them.

Left out are the password of the teleporter, the cipher and the password id of an encrypted machine, the CPUID
overrides, the debug options of the paravirtualization, the bandwidth groups, the attached host PCI devices,
the GIC ITS of ARM, the settings of the recording and of the remote display, the USB filters and devices,
and what only the console of a running machine knows. Of several NAT adapters only the first one has its
NAT settings reported, as their names have no number of the adapter.
"""
from contextlib import suppress
from datetime import datetime, timezone

from ...api import VboxApi

# Names showvminfo shortens in its own way, the rest of the enum values are reported in lower case.
_STATES = {
    'PoweredOff': 'poweroff',
    'AbortedSaved': 'aborted-saved',
    'Stuck': 'gurumeditation',
    'DeletingSnapshotOnline': 'deletingsnapshotlive',
    'DeletingSnapshotPaused': 'deletingsnapshotlivepaused',
}
_BOOT_DEVICES = {'Null': 'none', 'HardDisk': 'disk', 'Network': 'net'}
# The other cards keep the case of the enum, the Intel ones only lose the first letter: 82540EM for I82540EM.
_ADAPTER_TYPES = {'Virtio': 'virtio', 'UsbNet': 'usbnet', 'ELNK1': '3C501', 'ELNK2': '3C503'}
_ATTACHMENTS = {'Internal': 'intnet', 'Generic': 'Generic', 'Cloud': 'cloudnetwork'}
# Name of the parameter and the attribute of INetworkAdapter holding the network of the attachment type.
_NETWORKS = {
    'Bridged': ('bridgeadapter', 'bridgedInterface'),
    'HostOnly': ('hostonlyadapter', 'hostOnlyInterface'),
    'Internal': ('intnet', 'internalNetwork'),
    'Generic': ('generic', 'genericDriver'),
    'NATNetwork': ('nat-network', 'NATNetwork'),
    'HostOnlyNetwork': ('hostonly-network', 'hostOnlyNetwork'),
    'Cloud': ('cloud-network', 'cloudNetwork'),
}
# Parameters of an x86 machine and the CPU properties behind them
_CPU_PROPERTIES = {
    'pae': 'PAE',
    'longmode': 'LongMode',
    'triplefaultreset': 'TripleFaultReset',
    'apic': 'APIC',
    'x2apic': 'X2APIC',
    'nested-hw-virt': 'HWVirt',
}
_VIRTUALIZATION_PROPERTIES = {
    'hwvirtex': 'Enabled',
    'nestedpaging': 'NestedPaging',
    'largepages': 'LargePages',
    'vtxvpid': 'VPID',
    'vtxux': 'UnrestrictedExecution',
    'virtvmsavevmload': 'VirtVmsaveVmload',
}


def read_parameters(machine) -> dict:
    """
    Read the settings of a machine.
    :param machine: IMachine object of an accessible machine.
    :return: Dictionary with parameter names and their string values.
    """
    properties = VboxApi.vbox().getPlatformProperties(machine.platform.architecture)
    return {
        **_read_system(machine),
        **_read_platform(machine, properties),
        **_read_network(machine, properties),
        **_read_storage(machine),
        **_read_ports(machine, properties),
        **_read_shared_folders(machine),
        **_read_snapshots(machine),
    }


def _on_off(value) -> str:
    return 'on' if value else 'off'


def _enum(enum: str, value: int) -> str:
    return VboxApi.enum_name(enum, value).lower()


def _uuid(value) -> str:
    return str(value).strip('{}')


def _read_system(machine) -> dict:
    constants = VboxApi.constants()
    graphics, audio = machine.graphicsAdapter, machine.audioSettings.adapter
    state = VboxApi.state_name(machine.state)
    changed = datetime.fromtimestamp(int(machine.lastStateChange) / 1000, timezone.utc)
    usb_types = [
        VboxApi.enum_name('USBControllerType', controller.type)
        for controller in VboxApi.array(machine, 'USBControllers')
    ]
    try:
        machine.getEncryptionSettings()
        encryption = 'enabled'
    except VboxApi.manager().oXcptClass:  # raised for a machine that is not encrypted
        encryption = 'disabled'
    os_type = machine.OSTypeId
    with suppress(VboxApi.manager().oXcptClass):  # raised for a type this VirtualBox does not know
        os_type = VboxApi.vbox().getGuestOSType(os_type).description

    parameters = {
        'name': machine.name,
        'encryption': encryption,
        'groups': ','.join(VboxApi.array(machine, 'groups')),
        'ostype': os_type,
        'UUID': _uuid(machine.id),
        'CfgFile': machine.settingsFilePath,
        'SnapFldr': machine.snapshotFolder,
        'LogFldr': machine.logFolder,
        'hardwareuuid': _uuid(machine.hardwareUUID),
        'memory': str(machine.memorySize),
        'pagefusion': _on_off(machine.pageFusionEnabled),
        'vram': str(graphics.VRAMSize),
        'cpuexecutioncap': str(machine.CPUExecutionCap),
        'cpu-profile': machine.CPUProfile,
        'cpuid-portability-level': str(machine.CPUIDPortabilityLevel),
        'cpus': str(machine.CPUCount),
        'paravirtprovider': _enum('ParavirtProvider', machine.paravirtProvider),
        'effparavirtprovider': _enum('ParavirtProvider', machine.getEffectiveParavirtProvider()),
        'VMState': _STATES.get(state, state.lower()),
        'VMStateChangeTime': f"{changed.isoformat(timespec='milliseconds')[:23]}000000",
        'graphicscontroller': _enum('GraphicsControllerType', graphics.graphicsControllerType),
        'monitorcount': str(graphics.monitorCount),
        'accelerate3d': _on_off(graphics.isFeatureEnabled(constants.GraphicsFeature_Acceleration3D)),
        'teleporterenabled': _on_off(machine.teleporterEnabled),
        'teleporterport': str(machine.teleporterPort),
        'teleporteraddress': machine.teleporterAddress,
        'tracing-enabled': _on_off(machine.tracingEnabled),
        'tracing-allow-vm-access': _on_off(machine.allowTracingToAccessVM),
        'tracing-config': machine.tracingConfig,
        'autostart-enabled': _on_off(machine.autostartEnabled),
        'autostart-delay': str(machine.autostartDelay),
        'vmprocpriority': _enum('VMProcPriority', machine.VMProcessPriority),
        'hidpointing': _enum('PointingHIDType', machine.pointingHIDType),
        'hidkeyboard': _enum('KeyboardHIDType', machine.keyboardHIDType).replace('keyboard', 'kbd'),
        'audio': _enum('AudioDriverType', audio.audioDriver).replace('directsound', 'dsound') if audio.enabled else 'none',
        'audio_out': _on_off(audio.enabledOut),
        'audio_in': _on_off(audio.enabledIn),
        'clipboard': _enum('ClipboardMode', machine.clipboardMode),
        'clipboard_file_transfers': _on_off(machine.clipboardFileTransfersEnabled),
        'draganddrop': _enum('DnDMode', machine.dnDMode),
        'vrde': _on_off(machine.VRDEServer.enabled),
        'usb': _on_off('OHCI' in usb_types),
        'ehci': _on_off('EHCI' in usb_types),
        'xhci': _on_off('XHCI' in usb_types),
        'defaultfrontend': machine.defaultFrontend,
        'GuestMemoryBalloon': str(machine.memoryBalloonSize),
    }
    optional = {
        # a start that has failed leaves the name
        'SessionName': machine.sessionName if machine.sessionState != constants.SessionState_Unlocked else '',
        'VMStateFile': machine.stateFilePath,
        'description': machine.description,
    }
    return parameters | {name: value for name, value in optional.items() if value}


def _read_platform(machine, properties) -> dict:
    constants = VboxApi.constants()
    platform, firmware, store = machine.platform, machine.firmwareSettings, machine.nonVolatileStore
    firmware_type = VboxApi.enum_name('FirmwareType', firmware.firmwareType)
    parameters = {
        'platformArchitecture': VboxApi.enum_name('PlatformArchitecture', platform.architecture),
        'chipset': _enum('ChipsetType', platform.chipsetType),
        'iommu': _enum('IommuType', platform.iommuType),
        'rtcuseutc': _on_off(platform.RTCUseUTC),
        'firmware': firmware_type,
        'bootmenu': _enum('FirmwareBootMenuMode', firmware.bootMenuMode),
        'acpi': _on_off(firmware.ACPIEnabled),
        'ioapic': _on_off(firmware.IOAPICEnabled),
        'biosapic': _enum('APICMode', firmware.APICMode),
        'biossystemtimeoffset': str(firmware.timeOffset),
    }
    for position in range(1, properties.maxBootPosition + 1):
        device = VboxApi.enum_name('DeviceType', machine.getBootOrder(position))
        parameters[f'boot{position}'] = _BOOT_DEVICES.get(device, device.lower())
    if store.nonVolatileStorageFile:
        parameters['NvramFile'] = store.nonVolatileStorageFile
    if firmware_type.startswith('EFI'):
        with suppress(VboxApi.manager().oXcptClass):  # raised until the store is created by the first boot
            parameters['SecureBoot'] = _on_off(store.uefiVariableStore.secureBootEnabled)
    if platform.architecture == constants.PlatformArchitecture_x86:
        x86 = platform.x86
        parameters['hpet'] = _on_off(x86.HPETEnabled)
        for name, cpu_property in _CPU_PROPERTIES.items():
            parameters[name] = _on_off(x86.getCPUProperty(getattr(constants, f'CPUPropertyTypeX86_{cpu_property}')))
        for name, cpu_property in _VIRTUALIZATION_PROPERTIES.items():
            parameters[name] = _on_off(
                x86.getHWVirtExProperty(getattr(constants, f'HWVirtExPropertyType_{cpu_property}'))
            )
    return parameters


def _read_network(machine, properties) -> dict:
    parameters = {}
    # Adapters are numbered from 1 in VBoxManage and from 0 in the API.
    for number in range(1, properties.getMaxNetworkAdapters(machine.platform.chipsetType) + 1):
        adapter = machine.getNetworkAdapter(number - 1)
        if not adapter.enabled:
            parameters[f'nic{number}'] = 'none'
            continue

        attachment = VboxApi.enum_name('NetworkAttachmentType', adapter.attachmentType)
        adapter_type = VboxApi.enum_name('NetworkAdapterType', adapter.adapterType)
        if attachment in _NETWORKS:
            name, attribute = _NETWORKS[attachment]
            parameters[f'{name}{number}'] = getattr(adapter, attribute)
        elif attachment == 'NAT':
            parameters[f'natnet{number}'] = adapter.NATEngine.network or 'nat'
            if 'mtu' not in parameters:  # the settings of the first NAT adapter are kept
                parameters |= _read_nat(adapter.NATEngine)
        parameters |= {
            f'macaddress{number}': adapter.MACAddress,
            f'cableconnected{number}': _on_off(adapter.cableConnected),
            f'nic{number}': _ATTACHMENTS.get(attachment, attachment.lower()),
            f'nictype{number}': _ADAPTER_TYPES.get(adapter_type, adapter_type.replace('I8', '8')),
            f'nicspeed{number}': str(adapter.lineSpeed),
        }
    return parameters


def _read_nat(engine) -> dict:
    mtu, *buffers = engine.getNetworkSettings()
    parameters = {
        'mtu': str(mtu),
        **{name: str(size or 64) for name, size in zip(('sockSnd', 'sockRcv', 'tcpWndSnd', 'tcpWndRcv'), buffers)},
        'localhostReachable': str(int(engine.localhostReachable)),
        'forwardBroadcast': str(int(engine.forwardBroadcast)),
        'enableTFTP': str(int(engine.enableTFTP)),
    }
    for index, rule in enumerate(VboxApi.array(engine, 'redirects')):
        name, protocol, addresses = rule.split(',', 2)
        protocol = _enum('NATProtocol', int(protocol))
        parameters[f'Forwarding({index})'] = f'{name},{protocol},{addresses}'
    return parameters


def _read_storage(machine) -> dict:
    parameters, slots = {}, {}
    for number, controller in enumerate(VboxApi.array(machine, 'storageControllers')):
        parameters |= {
            f'storagecontrollername{number}': controller.name,
            f'storagecontrollertype{number}': VboxApi.enum_name('StorageControllerType', controller.controllerType),
            f'storagecontrollerinstance{number}': str(controller.instance),
            f'storagecontrollermaxportcount{number}': str(controller.maxPortCount),
            f'storagecontrollerportcount{number}': str(controller.portCount),
            f'storagecontrollerbootable{number}': _on_off(controller.bootable),
        }
        slots |= {
            f'{controller.name}-{port}-{device}': 'none'
            for port in range(controller.portCount) for device in range(controller.maxDevicesPerPortCount)
        }

    for attachment in VboxApi.array(machine, 'mediumAttachments'):
        slots |= _read_attachment(attachment)
    return parameters | slots


def _read_attachment(attachment) -> dict:
    medium, controller = attachment.medium, attachment.controller
    slot = f'{attachment.port}-{attachment.device}'
    is_dvd = attachment.type == VboxApi.constants().DeviceType_DVD
    parameters = {f'{controller}-{slot}': medium.location if medium is not None else 'emptydrive'}
    if is_dvd:
        parameters[f'{controller}-IsEjected-{slot}'] = _on_off(attachment.isEjected)
    if medium is None:
        return parameters

    parameters[f'{controller}-ImageUUID-{slot}'] = _uuid(medium.id)
    if is_dvd:
        parameters[f'{controller}-tempeject-{slot}'] = _on_off(attachment.temporaryEject)
    if attachment.passthrough:
        parameters[f'{controller}-dvdpassthrough-{slot}'] = 'on'
    if controller.upper() in ('SATA', 'USB'):  # showvminfo goes by the name of the controller too
        parameters[f'{controller}-hot-pluggable-{slot}'] = _on_off(attachment.hotPluggable)
    return parameters | {
        f'{controller}-nonrotational-{slot}': _on_off(attachment.nonRotational),
        f'{controller}-discard-{slot}': _on_off(attachment.discard),
    }


def _read_ports(machine, properties) -> dict:
    parameters = {}
    for number in range(1, properties.serialPortCount + 1):
        port = machine.getSerialPort(number - 1)
        parameters[f'uart{number}'] = f'{port.IOAddress:#06x},{port.IRQ}' if port.enabled else 'off'
        if port.enabled:
            parameters |= {
                f'uartmode{number}': _uart_mode(port),
                f'uarttype{number}': VboxApi.enum_name('UartType', port.uartType).removeprefix('U'),
            }
    for number in range(1, properties.parallelPortCount + 1):
        port = machine.getParallelPort(number - 1)
        parameters[f'lpt{number}'] = f'{port.IOBase:#06x},{port.IRQ}' if port.enabled else 'off'
        if port.enabled:
            parameters[f'lptmode{number}'] = port.path
    return parameters


def _uart_mode(port) -> str:
    mode = VboxApi.enum_name('PortMode', port.hostMode)
    if mode == 'Disconnected':
        return 'disconnected'
    if mode == 'HostDevice':
        return port.path
    if mode == 'RawFile':
        return f'file,{port.path}'
    role = 'server' if port.server else 'client'
    return f'tcp{role},{port.path}' if mode == 'TCP' else f'{role},{port.path}'


def _read_shared_folders(machine) -> dict:
    parameters = {}
    for kind, owner in (('Global', VboxApi.vbox()), ('Machine', machine)):
        for number, folder in enumerate(VboxApi.array(owner, 'sharedFolders'), 1):
            parameters |= {
                f'SharedFolderName{kind}Mapping{number}': folder.name,
                f'SharedFolderPath{kind}Mapping{number}': folder.hostPath,
            }
    return parameters


def _read_snapshots(machine) -> dict:
    """The children of a snapshot are numbered after it: -1, -1-1, -1-2."""
    current = machine.currentSnapshot
    if current is None:
        return {}

    parameters = {}
    snapshots = [('', machine.findSnapshot(''))]  # the empty name is the first snapshot
    for node, snapshot in snapshots:
        parameters |= {f'SnapshotName{node}': snapshot.name, f'SnapshotUUID{node}': _uuid(snapshot.id)}
        if snapshot.description:
            parameters[f'SnapshotDescription{node}'] = snapshot.description
        if snapshot.id == current.id:
            parameters |= {
                'CurrentSnapshotName': snapshot.name,
                'CurrentSnapshotUUID': _uuid(snapshot.id),
                'CurrentSnapshotNode': f'SnapshotName{node}',
            }
        children = enumerate(VboxApi.array(snapshot, 'children'), 1)
        snapshots.extend((f'{node}-{number}', child) for number, child in children)
    return parameters
