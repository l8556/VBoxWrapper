# -*- coding: utf-8 -*-
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Optional

from ..VMExceptions import VboxException, VirtualMachinException
from ..console import console
from .info import ConfigEditor, Info
from .machine_part import MachinePart
from .network import Network
from .snapshot import Snapshot
from .storage import Storage
from .usb import USB

print = console.print


class VirtualMachine(MachinePart):
    """
    Class representing a virtual machine and its operations.

    An object belongs to the thread that uses it: machines can be driven in parallel by giving
    every thread its own object and its own machine. A worker thread should end its work with
    VboxApi.deinit_thread() or run inside a VboxApi.thread_context() block.
    """

    def __init__(self, vm_id: str, config_path: str = None):
        """
        Initialize VirtualMachine with the virtual machine ID.
        :param vm_id: Virtual machine ID (name or uuid).
        :param config_path: Path to the virtual machine configuration file.
        """
        super().__init__(Info(vm_id, config_path=config_path))
        self.snapshot = Snapshot(self.info)
        self.storage = Storage(self.info)
        self.network = Network(self.info)
        self.usb = USB(self.info)

    @property
    def config_editor(self) -> ConfigEditor:
        return self.info.config_editor

    @property
    def vm_dir(self) -> str:
        return self.info.vm_dir

    def run(self, headless: bool = False) -> None:
        """
        Start the virtual machine.
        :param headless: True to start in headless mode, False otherwise.
        """
        # Any other online state, such as Paused or Stopping, is left to VirtualBox to refuse: the machine
        # is not going to be ready, so the caller must not take it for a started one.
        if self._state() == self._api.constants().MachineState_Running:
            return print(f"[red]|INFO|{self.name}| VirtualMachine already is running")

        print(f"[green]|INFO|{self.name}| Starting VirtualMachine")
        action = "start VirtualMachine"
        # The window is opened by VBoxSVC, which may have been started outside the desktop of the user.
        display = ('DISPLAY', 'XAUTHORITY') if sys.platform == 'linux' else ()
        environment = [f'{name}={os.environ[name]}' for name in display if name in os.environ]
        with self._errors(action):
            session = self._api.manager().getSessionObject()
            try:
                progress = self.machine.launchVMProcess(session, 'headless' if headless else 'gui', environment)
                self._api.wait_progress(progress, self._error(action))
            finally:
                self._api.close_session(session)

    def shutdown(self) -> None:
        """
        Ask the guest OS to shut down by pressing the ACPI power button.
        """
        state = self._state()
        if not self._api.is_online(state):
            return print(
                f"[red]|ERROR|{self.name}| VirtualMachine already is powered off "
                f"(state: {self._api.state_name(state)})."
            )
        with self._session("shut down the virtual machine") as session:
            if session.console is None:
                return print(f"[yellow]|WARNING|{self.name}| No console in session; skip powerButton")
            session.console.powerButton()

    def stop(self, wait_until_shutdown: bool = True) -> None:
        """
        Power off the virtual machine without asking the guest OS.
        A machine that is being started is powered off as soon as it is running.

        :param wait_until_shutdown: If True, the method waits until the virtual machine
        has shut down completely before returning. If False, it returns immediately after sending the poweroff command.
        :return: None
        """
        self._wait_until_started()
        state = self._state()
        if self._api.is_online(state):
            print(f"[green]|INFO|{self.name}| Shutting down the virtual machine")
            self._power_down()
        else:
            print(
                f"[green]|INFO|{self.name}| VirtualMachine already is powered off "
                f"(state: {self._api.state_name(state)})"
            )

        if wait_until_shutdown and not self.wait_until_shutdown():
            print(f"[yellow]|WARNING|{self.name}| VirtualMachine is still running or locked by another program")

    def _wait_until_started(self) -> None:
        """
        Wait until a start of the machine is over, e.g. the one Ctrl+C has interrupted run() in.
        VirtualBox goes on with the start: for some seconds the machine is reported as powered off, only the
        session name tells that it has a process already, and it can not be powered off until it is running.
        A failed start unlocks the machine, but leaves the name.
        """
        constants = self._api.constants()
        starting = (constants.MachineState_Starting, constants.MachineState_Restoring)
        deadline = time.monotonic() + 120

        with self._errors("wait until the virtual machine has started"):
            while (
                    self.machine.sessionName
                    and self.machine.sessionState != constants.SessionState_Unlocked
                    and time.monotonic() < deadline
            ):
                state = self.machine.state
                if self._api.is_online(state) and state not in starting:
                    return
                time.sleep(0.5)

    def _power_down(self) -> None:
        """
        Power off the running machine. It may go down on its own meanwhile, which is not an error.
        """
        action = "power off the virtual machine"
        try:
            with self._session(action) as session:
                if session.console is None:
                    # The machine is between two states, it has no console to power it off with.
                    return print(
                        f"[yellow]|WARNING|{self.name}| No console on session "
                        f"(state: {self._api.state_name(self._state())}); skip powerDown"
                    )
                self._api.wait_progress(session.console.powerDown(), self._error(action))
        except VboxException:
            state = self._state()
            if self._api.is_online(state) and state != self._api.constants().MachineState_Stopping:
                raise
            print(f"[green]|INFO|{self.name}| VirtualMachine powers off on its own.")

    def wait_until_shutdown(self, timeout: int = 120, interval: int = 1) -> bool:
        """
        Wait until the virtual machine is off and can be changed again.
        VirtualBox unlocks the machine a moment after it reports it as powered off, and refuses to
        restore a snapshot or to change the settings until then.
        :param timeout: Timeout duration in seconds.
        :param interval: Pause between the checks in seconds.
        :return: True if the virtual machine shuts down within the timeout, False otherwise.
        """
        print(f"[green]|INFO|{self.name}| Waiting until shutdown.")
        unlocked = self._api.constants().SessionState_Unlocked
        deadline = time.monotonic() + timeout

        with self._errors("wait until the virtual machine is off"):
            while self._api.is_online(self.machine.state) or self.machine.sessionState != unlocked:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(interval)

        print(f"[green]|INFO|{self.name}| Is Power Off.")
        return True

    def power_status(self) -> bool:
        """
        Check the power status of the virtual machine.
        :return: True if the virtual machine is running, False otherwise.
        """
        return self.info.power_status()

    def wait_logged_user(self, timeout: int = 300, status_bar: bool = False) -> None:
        """
        Wait until a user is logged in.
        :param timeout: Timeout duration in seconds.
        :param status_bar: True to show progress as a status bar, False otherwise.
        """
        user_name = self._wait_for(
            self.get_logged_user,
            message="Waiting for Logged In Users List",
            error=f"Waiting time for the virtual machine {self.name} Logged In Users List has expired",
            timeout=timeout,
            status_bar=status_bar
        )
        print(f'[green]|INFO|{self.name}| List of logged-in user [cyan]{user_name}[/].')

    def change_guest_password(self, new_password: str, username: str, password: str) -> None:
        """
        Change the password of a user of a Linux guest.
        Both passwords travel through the standard input of passwd, so they show up neither on
        the command line of the host nor on the one of the guest.
        :param new_password: New password.
        :param username: Username.
        :param password: Current password.
        """
        from .FileUtils import FileUtils  # imported here as FileUtils needs this module

        # passwd asks root for no current password, and some guests let nobody else give a name to it
        current = '' if username == 'root' else f'{password}\n'
        result = FileUtils(vm_id=self, username=username, password=password).run_cmd(
            'passwd',
            stdout=False,
            stderr=False,
            stdin=f'{current}{new_password}\n{new_password}'
        )

        if result.returncode != 0:
            return print(f"[red]|ERROR|{self.name}| Unable to change the password of {username}: {result.stderr}")
        print(f"[green]|INFO|{self.name}| The password of {username} is changed")

    def speculative_execution_control(self, turn_on: bool = True) -> None:
        """
        Speculative Execution Control is a mechanism
        used to reduce the vulnerability of Spectre and Meltdown at the level of the host operating system.
        Spectre and Meltdown are vulnerabilities associated with the use of speculative execution by processors,
        which can lead to potential data leaks.
        :param turn_on: True to enable, False to disable.
        """
        with self._settings("set Speculative Execution Control") as machine:
            machine.platform.x86.setCPUProperty(self._api.constants().CPUPropertyTypeX86_SpecCtrl, turn_on)
        print(f"[green]|INFO|{self.name}| Speculative Execution Control is [cyan]{'on' if turn_on else 'off'}[/]")

    def nested_virtualization(self, turn: bool) -> None:
        """
        Enable or disable nested virtualization.
        :param turn: True to enable, False to disable.
        """
        with self._settings("set the nested virtualization") as machine:
            machine.platform.x86.setCPUProperty(self._api.constants().CPUPropertyTypeX86_HWVirt, turn)
        print(f"[green]|INFO|{self.name}| Nested VT-x/AMD-V is [cyan]{'on' if turn else 'off'}[/]")

    def audio(self, turn: bool) -> None:
        """
        Enable or disable audio interface.
        :param turn: True to enable, False to disable.
        """
        constants = self._api.constants()
        with self._settings("set the audio interface") as machine:
            adapter = machine.audioSettings.adapter
            adapter.audioDriver = constants.AudioDriverType_Default if turn else constants.AudioDriverType_Null
            adapter.enabled = turn
        print(f"[green]|INFO|{self.name}| Audio interface is [cyan]{'on' if turn else 'off'}[/]")

    def set_cpus(self, num: int) -> None:
        """
        Set the number of CPU cores.
        :param num: Number of CPU cores.
        """
        with self._settings("set the number of processor cores") as machine:
            machine.CPUCount = num
        print(f"[green]|INFO|{self.name}| The number of processor cores is set to [cyan]{num}[/]")

    def set_memory(self, num: int) -> None:
        """
        Set the amount of memory.
        :param num: Amount of memory in megabytes.
        """
        with self._settings("set the amount of memory") as machine:
            machine.memorySize = num
        print(f"[green]|INFO|{self.name}| Installed RAM quantity: [cyan]{num}[/]")

    def get_logged_user(self) -> Optional[str]:
        return self.info.get_logged_user()

    def get_os_type(self) -> str:
        return self.info.get_os_type()

    def get_parameter(self, *args, **kwargs) -> Optional[str]:
        return self.info.get_parameter(*args, **kwargs)

    def get_parameters(self) -> dict:
        return self.info.get_parameters()

    def get_guest_properties(self) -> dict:
        return self.info.get_guest_properties()

    def get_info(self, *args, **kwargs) -> str:
        return self.info.get(*args, **kwargs)

    def get_group_name(self) -> Optional[str]:
        return self.info.get_group_name()

    def get_group_names(self) -> list[str]:
        return self.info.get_group_names()

    def is_registered(self) -> bool:
        """
        Check if the current virtual machine is registered in VirtualBox.
        :return: True if the virtual machine is registered, False otherwise.
        """
        self.info.refresh()
        return self.info.machine is not None

    def register(self, vbox_file_path: str) -> None:
        """
        Register a virtual machine in VirtualBox from .vbox file.
        :param vbox_file_path: Path to the .vbox file.
        """
        if self.is_registered():
            return print(f"[cyan]|INFO|{self.name}| Virtual machine already is registered: {self.info.config_path}")

        with self._errors(f"register virtual machine {vbox_file_path}"):
            vbox = self._api.vbox()
            vbox.registerMachine(vbox.openMachine(os.path.abspath(vbox_file_path), ''))
        self.info.update_config_path()
        print(f"[green]|INFO|{self.name}| Virtual machine registered successfully: {vbox_file_path}")

    def move_to(self, dir: str, move_remaining_files: bool = False, delete_old_directory: bool = False) -> None:
        """
        Move virtual machine to another directory.
        The VM must be powered off before moving.
        VirtualBox moves only the files it knows, the rest stays in the old directory.
        :param dir: Target directory path where VM will be moved.
        :param move_remaining_files: If True, automatically moves remaining files from old directory.
        :param delete_old_directory: If True, deletes old directory after moving (only if empty or after moving files).
        """
        if self._api.is_online(self._state()):
            raise VirtualMachinException(
                f"[red]|ERROR|{self.name}| Virtual machine must be powered off before moving"
            )

        # Not vm_dir: it is the directory of the .vbox file given by the caller, which may be another copy
        # of the machine, and its files would replace the moved ones.
        old_dir = os.path.dirname(self.info.loaded_config_path)
        print(f"[cyan]|INFO|{self.name}| Moving virtual machine from {old_dir} to {dir}")
        action = f"move virtual machine to {dir}"
        with self._settings(action) as machine:
            self._api.wait_progress(machine.moveTo(os.path.abspath(dir), 'basic'), self._error(action))

        self.info.update_config_path()
        print(f"[green]|INFO|{self.name}| Virtual machine moved successfully to {self.vm_dir}")

        if os.path.isdir(old_dir):
            self._clean_old_directory(old_dir, move_remaining_files, delete_old_directory)

    def _clean_old_directory(self, old_dir: str, move_files: bool, delete: bool) -> None:
        """
        Deal with the directory the virtual machine was moved from.
        :param old_dir: Old directory of the virtual machine.
        :param move_files: True to move the files left there to the new directory.
        :param delete: True to delete the directory when nothing is left in it.
        """
        new_dir = Path(self.vm_dir).resolve()
        for item in os.listdir(old_dir) if move_files else []:
            old_path, new_path = os.path.join(old_dir, item), os.path.join(self.vm_dir, item)
            if new_dir.is_relative_to(Path(old_path).resolve()):  # it would be copied into itself without an end
                continue
            try:
                if os.path.isdir(old_path):
                    shutil.copytree(old_path, new_path, dirs_exist_ok=True)
                    shutil.rmtree(old_path)
                else:
                    shutil.move(old_path, new_path)
                print(f"[green]|INFO|{self.name}| Moved: {item}")
            except OSError as error:
                print(f"[yellow]|WARNING|{self.name}| Could not move {item}: {error}")

        remaining_files = os.listdir(old_dir)
        if remaining_files:
            print(f"[yellow]|WARNING|{self.name}| {len(remaining_files)} files are left in the old directory {old_dir}")
        elif delete:
            try:
                os.rmdir(old_dir)
                print(f"[green]|INFO|{self.name}| Removed empty old directory")
            except OSError as error:
                print(f"[yellow]|WARNING|{self.name}| Could not remove old directory: {error}")
