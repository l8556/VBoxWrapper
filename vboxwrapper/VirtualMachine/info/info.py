# -*- coding: utf-8 -*-
import re
from os.path import basename, dirname, isfile, normcase, realpath
from typing import Optional

from ...VMExceptions import VirtualMachinException
from ...api import VboxApi
from ...console import console
from .parameters import read_parameters
from .vm_config import ConfigEditor, ConfigParser

print = console.print


class Info:
    """
    Class to find the virtual machine and to read its state.
    """

    _api = VboxApi
    _UUID_PATTERN = re.compile(
        r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
    )

    def __init__(self, vm_id: str, config_path: str = None):
        """
        :param vm_id: Virtual machine ID (name or uuid).
        :param config_path: Path to the virtual machine configuration file.
        """
        self.vm_id = vm_id
        self.__vm_id_is_uuid = self._is_uuid(vm_id)
        self.__machine = None
        self.__name = None
        self.__uuid = None
        self.__config_path = None
        self.__default_vm_dir = None
        self.config_path = config_path

    @property
    def machine(self):
        """
        Get the IMachine object of the virtual machine.
        Lazily resolved on first access, returns None if the machine is not registered.
        :return: IMachine object or None.
        """
        if self.__machine is None:
            self.__machine = self._api.get_machine(self.vm_id)
        return self.__machine

    @property
    def name(self) -> Optional[str]:
        """
        Get the name of the virtual machine.
        Lazily resolved on first access.
        :return: Name of the virtual machine, None when only the UUID of the machine is known.
        """
        if self.__name is None:
            if not self.__vm_id_is_uuid:
                self.__name = self.vm_id
            elif not self.is_inaccessible():
                with self._errors("read the name"):
                    self.__name = self.machine.name
        return self.__name

    @property
    def uuid(self) -> Optional[str]:
        """
        Get the UUID of the virtual machine.
        Lazily resolved on first access.
        :return: UUID of the virtual machine.
        """
        if self.__uuid is None:
            if self.__vm_id_is_uuid:
                self.__uuid = self.vm_id
            elif self.machine is not None:
                with self._errors("read the UUID"):
                    self.__uuid = str(self.machine.id).strip('{}')
        return self.__uuid

    @property
    def default_vm_dir(self) -> Optional[str]:
        """
        Get the default machine folder from VirtualBox system properties.
        :return: Path to the default machine folder or None if not found.
        """
        if self.__default_vm_dir is None:
            self.__default_vm_dir = self.get_default_machine_folder()
        return self.__default_vm_dir

    @property
    def config_parser(self) -> ConfigParser:
        """
        Get the config parser for the virtual machine configuration .vbox file.
        :return: Config parser for the virtual machine configuration .vbox file.
        """
        return ConfigParser(self._get_config_path())

    @property
    def config_editor(self) -> ConfigEditor:
        """
        Get the config editor for the virtual machine configuration .vbox file.
        :return: Config editor for the virtual machine configuration .vbox file.
        """
        return ConfigEditor(self._get_config_path())

    @property
    def config_path(self) -> Optional[str]:
        """
        Get the path to the virtual machine configuration .vbox file.
        :return: Path to the virtual machine configuration file.
        """
        if self.__config_path is None or not isfile(self.__config_path) and not self.is_inaccessible():
            self.update_config_path()
        return self.__config_path

    @config_path.setter
    def config_path(self, config_path: Optional[str]) -> None:
        """
        Set the path to the virtual machine configuration .vbox file.
        :param config_path: Path to the virtual machine configuration file.
        """
        if config_path and not isfile(config_path):
            raise ValueError("Config path is not a file")
        self.__config_path = config_path

    def update_config_path(self) -> None:
        """
        Read the path of the virtual machine configuration .vbox file from VirtualBox.
        The path is reported for inaccessible machines as well.
        """
        self.refresh()
        self.__config_path = self.loaded_config_path if self.machine is not None else None

    @property
    def loaded_config_path(self) -> str:
        """
        Get the path of the .vbox file VirtualBox has loaded the registered machine from.
        Unlike config_path it is never the file given by the caller.
        :return: Path to the virtual machine configuration file.
        """
        with self._errors("read the path of the .vbox file"):
            return self.machine.settingsFilePath

    def refresh(self) -> None:
        """
        Drop the cached IMachine object, so the next call reads the current state from VirtualBox.
        """
        self.__machine = None

    @property
    def vm_dir(self) -> Optional[str]:
        """
        Get the directory of the virtual machine.
        Works for both accessible and inaccessible VMs.
        :return: Directory of the virtual machine.
        """
        cfg_path = self.config_path
        return dirname(cfg_path) if cfg_path else None

    def is_inaccessible(self) -> bool:
        """
        Check if the virtual machine is inaccessible.
        :return: True if the VM is inaccessible, False otherwise.
        """
        if self.machine is None:
            return True
        with self._errors("read the state"):
            return not self.machine.accessible

    def is_offline(self) -> bool:
        """
        Check if the settings are only available in the .vbox file: the machine is not registered or
        is inaccessible, or the given file is not the one VirtualBox has loaded the machine from.
        :return: True if the .vbox file has to be used instead of the API, False otherwise.
        """
        if self.is_inaccessible():
            return True
        return normcase(realpath(self.loaded_config_path)) != normcase(realpath(self.config_path))

    def get(self, machine_readable: bool = False) -> str:
        """
        Get information about the virtual machine as text.
        :param machine_readable: If True, the settings of the machine under the names of
        `VBoxManage showvminfo --machinereadable`, the guest properties otherwise.
        :return: Lines with the names and the values, empty if the machine is not registered.
        """
        values = self._get_settings() if machine_readable else self.get_guest_properties()
        return '\n'.join(f'{name}="{value}"' for name, value in values.items())

    def get_parameter(self, parameter: str, machine_readable_info: bool = True) -> Optional[str]:
        """
        Get a specific parameter of the virtual machine.
        :param parameter: Name of the parameter in any case: a name used by `VBoxManage showvminfo
        --machinereadable`, e.g. VMState or bridgeadapter1, or else a property of IMachine, e.g. OSTypeId.
        The names of showvminfo that are left out are listed in parameters.py.
        :param machine_readable_info: If False, the guest properties are searched instead of the names
        of showvminfo.
        :return: Value of the parameter or None if the machine has no such parameter or it is not known.
        """
        sources = (self._get_settings if machine_readable_info else self.get_guest_properties, self.get_parameters)
        for read in sources:
            for name, value in read().items():
                if name.lower() == parameter.lower():
                    return value
        return None

    def get_parameters(self) -> dict:
        """
        Get all machine parameters, generated from the properties the API exposes on IMachine.
        Values are converted to strings, the password of the teleporter is left out, on Linux and macOS
        the lists as well.
        :return: Dictionary with parameter names and their values, empty if the machine is not registered.
        """
        machine = self.machine
        if machine is None:
            return {}

        parameters = {}
        for name in self._property_names(machine):
            if name.lower() == 'teleporterpassword':
                continue
            try:
                value = getattr(machine, name)
            except self._api.manager().oXcptClass:  # some properties exist only in certain states
                continue
            if not callable(value):
                parameters[name] = str(value)
        return parameters

    def get_guest_properties(self) -> dict:
        """
        Get all guest properties reported by the Guest Additions, e.g. the IP and the logged-in users.
        :return: Dictionary with guest property names and their values, empty without Guest Additions.
        """
        if self.is_inaccessible():
            return {}
        with self._errors("read the guest properties"):
            names, values, _, _ = self.machine.enumerateGuestProperties('*')
        return dict(zip(names, values))

    def get_guest_property(self, parameter: str) -> str:
        """
        Get a specific guest property of the virtual machine.
        :param parameter: Parameter to retrieve, get_guest_properties() returns all of them.
        :return: Value of the guest property, empty if there is no such property.
        """
        if self.is_inaccessible():
            return ''
        with self._errors(f"read the guest property {parameter}"):
            return self.machine.getGuestPropertyValue(parameter) or ''

    def get_os_type(self) -> str:
        """
        Retrieve the operating system the Guest Additions report, e.g. Linux or Windows 10.
        :return: The operating system type as a string, empty if unavailable.
        """
        return self.get_guest_property('/VirtualBox/GuestInfo/OS/Product')

    def power_status(self) -> bool:
        """
        Check the power status of the virtual machine.
        :return: True if the virtual machine is running, False otherwise.
        """
        if self.is_inaccessible():
            print(f"[red]|INFO|{self.name or self.vm_id}| Unable to determine virtual machine status")
            return False
        with self._errors("read the state"):
            return self.machine.state == self._api.constants().MachineState_Running

    def get_logged_user(self) -> Optional[str]:
        """
        Get the logged-in user.
        :return: Logged-in user.
        """
        return self.get_guest_property('/VirtualBox/GuestInfo/OS/LoggedInUsersList') or None

    def get_group_name(self) -> Optional[str]:
        """
        Get the group name of the virtual machine.
        :return: Group name of the virtual machine.
        """
        groups = self._get_groups()
        return groups[0].replace('/', '') or None if groups else None

    def get_group_names(self) -> list[str]:
        """
        Get the names of all groups of the virtual machine, named as Vbox.get_group_list names them:
        the last part of the group path, an empty string for the root group "/".
        :return: Group names of the virtual machine.
        """
        return [basename(group) for group in self._get_groups()]

    @classmethod
    def get_default_machine_folder(cls) -> Optional[str]:
        """
        Get the default machine folder from VirtualBox system properties.
        This is the folder where new VMs are created by default.
        :return: Path to the default machine folder or None if not found.
        """
        with cls._api.errors("[red]|ERROR| Unable to read the default machine folder"):
            return cls._api.vbox().systemProperties.defaultMachineFolder or None

    def _errors(self, action: str):
        """
        Raise the API errors of a block as VirtualMachinException.
        :param action: What the block does, e.g. 'read the guest properties'.
        """
        # vm_id and not name: reading the name may be the very thing that fails
        return self._api.errors(f"[red]|ERROR|{self.vm_id}| Unable to {action}", VirtualMachinException)

    def _get_config_path(self) -> str:
        """
        Get the path to the .vbox file, which has to exist for the file to be read.
        :return: Path to the virtual machine configuration file.
        """
        config_path = self.config_path
        if config_path is None:
            raise ValueError("Config path is not found")
        return config_path

    def _get_groups(self) -> list[str]:
        """
        Get the paths of the groups. The groups of an inaccessible VM cannot be read, so it has none.
        :return: List of group paths, e.g. ['/DesktopTests'].
        """
        if self.is_inaccessible():
            return []
        with self._errors("read the groups"):
            return [group.strip() for group in self._api.array(self.machine, 'groups')]

    def _get_settings(self) -> dict:
        """
        Get the main settings of the machine under the names of showvminfo.
        :return: Dictionary with parameter names and their values, empty if the machine cannot be read.
        """
        if self.is_inaccessible():
            return {}
        with self._errors("read the settings"):
            return read_parameters(self.machine)

    @staticmethod
    def _property_names(obj) -> list:
        """
        List the property names the bindings expose on an API object.
        :param obj: API object to inspect.
        :return: Sorted property names.
        """
        # MSCOM keeps the property map on the generated wrapper.
        names = getattr(obj, '_prop_map_get_', None)
        if names is None:
            # XPCOM keeps (methods, getters, setters, constants) of every interface, None for an unknown one.
            # A getter is its index and its parameters: only the result, unless it returns a list.
            names = [
                name for interface in obj._interface_infos_.values() if interface
                for name, (_, parameters) in interface[1].items() if len(parameters) == 1
            ]
        return sorted(name for name in names if not name.startswith('_') and 'InternalAndReserved' not in name)

    @classmethod
    def _is_uuid(cls, value: str) -> bool:
        """
        Check if the given value is a valid UUID format.
        :param value: String to check.
        :return: True if valid UUID format, False otherwise.
        """
        return bool(cls._UUID_PATTERN.match(value))
