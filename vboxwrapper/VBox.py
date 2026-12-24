# -*- coding: utf-8 -*-
from os.path import basename

from .VirtualMachine import VirtualMachine
from .VMExceptions import VboxException
from .api import VboxApi


class Vbox:
    """
    Class for interacting with VirtualBox and managing virtual machines.
    """

    _api = VboxApi
    # VirtualBox cannot read the name of a machine whose .vbox file is missing or broken.
    _INACCESSIBLE_NAME = '<inaccessible>'

    def vm_list(self, group_name: str = None) -> list[list[str]]:
        """
        Get a list of virtual machines along with their UUIDs.
        :param group_name: Filter virtual machines by group name.
        :return: List of virtual machine names and UUIDs. [[name, uuid]]
        """
        with self._api.errors("[red]|ERROR| Unable to list the virtual machines"):
            vm_list = [
                [machine.name if machine.accessible else self._INACCESSIBLE_NAME, str(machine.id).strip('{}')]
                for machine in self._api.array(self._api.vbox(), 'machines')
            ]
        if isinstance(group_name, str):
            group_name = self.check_group_name(group_name)
            return [vm for vm in vm_list if group_name in VirtualMachine(vm[1]).get_group_names()]
        return vm_list

    def check_vm_names(self, vm_names: list | str) -> list | str:
        """
        Check if the provided virtual machine names exist.
        :param vm_names: List or string of virtual machine names.
        :return: List or string of virtual machine names.
        """
        existing_names = self.get_vm_names()
        for name in [vm_names] if isinstance(vm_names, str) else vm_names:
            if name not in existing_names:
                raise VboxException(f"[red]|ERROR| The Virtual Machine {name} not exists. Vm list:\n{existing_names}")
        return vm_names

    def get_vm_names(self, group_name: str = None) -> list:
        """
        Get a list of virtual machine names.
        :param group_name: Filter virtual machines by group name.
        :return: List of virtual machine names.
        """
        return [vm[0] for vm in self.vm_list(group_name)]

    def get_vm_uuids(self, group_name: str = None) -> list:
        """
        Get a list of virtual machine UUIDs.
        :param group_name: Filter virtual machines by group name.
        :return: List of virtual machine UUIDs.
        """
        return [vm[1] for vm in self.vm_list(group_name)]

    @classmethod
    def get_group_list(cls) -> list:
        """
        Get a list of available groups.
        :return: List of group names.
        """
        with cls._api.errors("[red]|ERROR| Unable to list the groups"):
            return [basename(group) for group in cls._api.array(cls._api.vbox(), 'machineGroups')]

    def check_group_name(self, group_name: str) -> str:
        """
        Checks if the group exists in the Vbox
        :param group_name: Group name to check.
        :return: Group name if exists.
        """
        existing_names = self.get_group_list()
        if group_name in existing_names:
            return group_name
        raise VboxException(
            f"[red]|ERROR| The group name {group_name} does not exist. Existing groups:\n{existing_names}"
        )

    def is_vm_registered(self, vm_name_or_uuid: str) -> bool:
        """
        Check if virtual machine is registered in VirtualBox.
        :param vm_name_or_uuid: Virtual machine name or UUID.
        :return: True if the virtual machine is registered, False otherwise.
        """
        return self._api.get_machine(vm_name_or_uuid) is not None
