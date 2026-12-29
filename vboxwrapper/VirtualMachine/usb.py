# -*- coding: utf-8 -*-
from ..console import console
from .machine_part import MachinePart

print = console.print


class USB(MachinePart):
    """
    Class for managing USB controllers of a virtual machine.
    """

    def controller(self, turn: bool) -> None:
        """
        Enable or disable USB controller (USB 1.1).
        :param turn: True to enable, False to disable.
        """
        self._set_controller('OHCI', 'USB', turn)

    def ehci_controller(self, turn: bool) -> None:
        """
        Enable or disable USB 2.0 (EHCI) controller.
        :param turn: True to enable, False to disable.
        """
        self._set_controller('EHCI', 'USB 2.0 (EHCI)', turn)

    def xhci_controller(self, turn: bool) -> None:
        """
        Enable or disable USB 3.0 (xHCI) controller.
        :param turn: True to enable, False to disable.
        """
        self._set_controller('XHCI', 'USB 3.0 (xHCI)', turn)

    def _set_controller(self, name: str, title: str, turn: bool) -> None:
        """
        Add or remove a USB controller of the given type.
        :param name: Name of the type in the USBControllerType enum, the controller gets the same name.
        :param title: Name of the controller shown in the messages.
        :param turn: True to add the controller, False to remove all controllers of this type.
        """
        controller_type = getattr(self._api.constants(), f'USBControllerType_{name}')

        with self._settings(f"turn {'on' if turn else 'off'} the {title} controller") as machine:
            existing = [
                controller.name for controller in self._api.array(machine, 'USBControllers')
                if controller.type == controller_type
            ]
            if turn and not existing:
                machine.addUSBController(name, controller_type)
            elif not turn:
                for controller_name in existing:
                    machine.removeUSBController(controller_name)

        print(f"[green]|INFO|{self.name}| {title} controller is [cyan]{'on' if turn else 'off'}[/]")
