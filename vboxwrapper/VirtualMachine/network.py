# -*- coding: utf-8 -*-
from ..VMExceptions import VirtualMachinException
from ..console import console
from .machine_part import MachinePart

print = console.print


class Network(MachinePart):
    """
    Class for managing the virtual machine network.
    """

    # Connection type: name of its NetworkAttachmentType value and the attribute of INetworkAdapter
    # holding the host interface or the internal network the adapter is connected to.
    _CONNECTIONS = {
        'nat': ('NAT', None),
        'bridged': ('Bridged', 'bridgedInterface'),
        'intnet': ('Internal', 'internalNetwork'),
        'hostonly': ('HostOnly', 'hostOnlyInterface'),
    }

    def set_adapter(
            self,
            turn: bool = True,
            adapter_number: int | str = 1,
            connect_type: str = 'nat',
            adapter_name: str = None
    ) -> None:
        """
        Set network adapter settings.
        :param turn: Whether to turn on the adapter (default: True).
        :param adapter_number: Adapter number (default: 1).
        :param connect_type: Connection type nat, bridged, intnet, hostonly (default: 'nat').
        :param adapter_name: Name of the adapter (default: None).
        """
        connect_type = connect_type.lower()
        if connect_type not in self._CONNECTIONS:
            raise VirtualMachinException(
                f"[red]|ERROR| Please enter correct connection type: {', '.join(self._CONNECTIONS)}"
            )

        attachment, name_attribute = self._CONNECTIONS[connect_type]
        adapter_name = adapter_name if turn and name_attribute else None

        with self._settings(f"set the network adapter {adapter_number}") as machine:
            # Adapters are numbered from 1 in VBoxManage and from 0 in the API.
            adapter = machine.getNetworkAdapter(int(adapter_number) - 1)
            adapter.enabled = turn
            if turn:
                adapter.attachmentType = getattr(self._api.constants(), f'NetworkAttachmentType_{attachment}')
                if adapter_name:
                    setattr(adapter, name_attribute, adapter_name)

        print(
            f'[green]|INFO| Network adapter [cyan]{adapter_number}[/] is turn [cyan]{"on" if turn else "off"}[/]'
            f'{f" in [cyan]{connect_type}[/] mode" if turn else ""}'
            f'{f" adapter name: [cyan]{adapter_name}[/]" if adapter_name else ""}'
        )

    def get_bridged_interfaces(self) -> list[dict]:
        """
        Retrieve a list of bridged network interfaces from VirtualBox.

        The host interfaces are read from the API and returned as a list of dictionaries
        with the same keys as the `VBoxManage list bridgedifs` output, such as `Name`,
        `Status`, `IPAddress`, `MAC` and others.

        :return: A list of dictionaries, each containing details of a bridged network interface.
        :rtype: list[dict]
        """
        with self._api.errors("[red]|ERROR| Unable to list the network interfaces of the host"):
            return [
                {
                    'Name': interface.name,
                    'GUID': str(interface.id).strip('{}'),
                    'DHCP': 'Enabled' if interface.DHCPEnabled else 'Disabled',
                    'IPAddress': interface.IPAddress,
                    'NetworkMask': interface.networkMask,
                    'IPV6Address': interface.IPV6Address,
                    'IPV6NetworkMaskPrefixLength': str(interface.IPV6NetworkMaskPrefixLength),
                    'HardwareAddress': interface.hardwareAddress,
                    'MediumType': 'Ethernet',
                    'Wireless': 'Yes' if interface.wireless else 'No',
                    'Status': self._api.enum_name('HostNetworkInterfaceStatus', interface.status),
                    'VBoxNetworkName': interface.networkName,
                }
                for interface in self._api.array(self._api.host(), 'networkInterfaces')
                if interface.interfaceType == self._api.constants().HostNetworkInterfaceType_Bridged
            ]

    def adapter_list(self) -> None:
        """
        List bridged network interfaces.
        """
        for interface in self.get_bridged_interfaces():
            print(f"[cyan]{interface['Name']}[/]: {interface['IPAddress']} ({interface['Status']})")

    def wait_up(self, timeout: int = 300, status_bar: bool = False, interval: int = 1) -> None:
        """
        Wait for the network adapter to be up.
        :param timeout: Timeout in seconds (default: 300).
        :param status_bar: Whether to show a progress bar (default: False).
        :param interval: Pause between the checks in seconds (default: 1).
        """
        ip_address = self._wait_for(
            self.get_ip,
            message="Waiting for network adapter up",
            error="Waiting time for the virtual machine network adapter to start has expired",
            timeout=timeout,
            status_bar=status_bar,
            interval=interval
        )
        print(f'[green]|INFO|{self.name}| The network adapter is running, ip: [cyan]{ip_address}[/]')

    def get_ip(self) -> str | None:
        """
        Get the IP address of the network adapter.
        :return: IP address or None if not available.
        """
        return self.info.get_guest_property('/VirtualBox/GuestInfo/Net/0/V4/IP') or None
