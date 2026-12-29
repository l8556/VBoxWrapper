# -*- coding: utf-8 -*-
import time
from contextlib import contextmanager, nullcontext
from typing import Any, Callable

from ..VMExceptions import VirtualMachinException
from ..api import VboxApi
from ..console import console
from .info import Info


class MachinePart:
    """
    Base of the classes that manage a part of a virtual machine: its power, snapshots, network and others.

    They all reach the machine the same way: find it through its Info, lock it for the time of the
    change and report a refusal of VirtualBox as VirtualMachinException.
    """

    _api = VboxApi

    def __init__(self, info: Info):
        """
        :param info: Information about the virtual machine.
        """
        self.info = info

    @property
    def name(self) -> str:
        """
        Get the name of the virtual machine.
        :return: Name of the virtual machine, its ID while the machine has no name to read.
        """
        return self.info.name or self.info.vm_id

    @property
    def machine(self):
        """
        Get the IMachine object of the virtual machine.
        :return: IMachine object.
        """
        machine = self.info.machine
        if machine is None:
            raise VirtualMachinException(f"[red]|ERROR| The Virtual Machine {self.name} not exists.")
        return machine

    def _state(self) -> int:
        """
        Read the state of the machine.
        :return: Value of the MachineState enum.
        """
        with self._errors("read the state of the virtual machine"):
            return self.machine.state

    def _error(self, action: str) -> str:
        """
        Build the message of a failed action.
        :param action: What could not be done, e.g. 'take the snapshot'.
        :return: Text of the message.
        """
        return f"[red]|ERROR|{self.name}| Unable to {action}"

    def _errors(self, action: str):
        """
        Raise the API errors of a block as VirtualMachinException.
        :param action: What the block does, e.g. 'take the snapshot'.
        """
        return self._api.errors(self._error(action), VirtualMachinException)

    @contextmanager
    def _settings(self, action: str):
        """
        Lock the powered off machine and save its settings when the block ends.
        :param action: What the block does, used in the message of an error.
        :return: Mutable IMachine object.
        """
        with self._errors(action), self._api.write_session(self.machine) as machine:
            yield machine

    @contextmanager
    def _session(self, action: str):
        """
        Lock the machine for an operation that is allowed while it is running.
        :param action: What the block does, used in the message of an error.
        :return: Locked ISession object.
        """
        with self._errors(action), self._api.shared_session(self.machine) as session:
            yield session

    def _wait_for(
            self,
            getter: Callable[[], Any],
            message: str,
            error: str,
            timeout: int,
            status_bar: bool,
            interval: int = 1
    ) -> Any:
        """
        Call the getter until it returns something.
        :param getter: Function reading the awaited value.
        :param message: Message shown while waiting.
        :param error: Text of the exception raised when the time runs out.
        :param timeout: Time to wait in seconds.
        :param status_bar: True to show the elapsed time in a status bar, False to print the message once.
        :param interval: Pause between the calls in seconds.
        :return: Value the getter has returned.
        """
        message = f"[cyan]|INFO|{self.name}| {message}"
        if not status_bar:
            console.print(message)

        start_time = time.monotonic()
        with console.status('') if status_bar else nullcontext() as status:
            while (elapsed := time.monotonic() - start_time) < timeout:
                if status:
                    status.update(console.render_str(f"{message}: {elapsed:.0f}/{timeout}", highlight=False))
                if value := getter():
                    return value
                time.sleep(interval)
        raise VirtualMachinException(f"[red]|ERROR|{self.name}| {error}")
