# -*- coding: utf-8 -*-
import re
from os.path import basename

from . import VirtualMachine
from .VMExceptions import VboxException
from .commands import Commands as cmd


class Vbox:
    """
    Class for interacting with VirtualBox and managing virtual machines.
    """
    # A line of `vboxmanage list vms`: "<name>" {<uuid>}. The name may contain spaces.
    _vm_line = re.compile(r'"(?P<name>.*)" \{(?P<uuid>[0-9a-fA-F-]+)\}')

    def vm_list(self, group_name: str = None) -> list[list[str]]:
        """
        Get a list of virtual machines along with their UUIDs.
        :param group_name: Filter virtual machines by group name.
        :return: List of virtual machine names and UUIDs. [[name, uuid]]
        """
        vm_list = [
            [match['name'], match['uuid']]
            for match in map(self._vm_line.fullmatch, self._vboxmanage_lines(cmd.list))
            if match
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

    @staticmethod
    def get_group_list() -> list:
        """
        Get a list of available groups.
        :return: List of group names.
        """
        return [basename(group.replace('"', '')) for group in Vbox._vboxmanage_lines(cmd.group_list)]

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
        vm_list = self.vm_list()
        for vm_name, vm_uuid in vm_list:
            if vm_name_or_uuid in (vm_name, vm_uuid):
                return True
        return False

    @staticmethod
    def _vboxmanage_lines(command: str) -> list[str]:
        """
        Run a vboxmanage command and get the lines of its output.
        vboxmanage writes UTF-8, so the output is read as UTF-8 and not in the locale encoding
        (cp1251 and the like on Windows), which garbles non-ASCII names.
        :param command: Command to run.
        :return: Lines of the standard output.
        """
        result = cmd.run(command, stdout=False, stderr=False)
        if result.returncode != 0:
            raise VboxException(f"[red]|ERROR| {command} failed with exit code {result.returncode}: {result.stderr}")
        return result.stdout.splitlines()
