# -*- coding: utf-8 -*-
from ..VMExceptions import VirtualMachinException
from ..console import console
from .info import ConfigEditor, ConfigParser
from .machine_part import MachinePart

print = console.print


class Storage(MachinePart):
    """
    Class to manage storage of a virtual machine.
    """

    @property
    def config_parser(self) -> ConfigParser:
        return self.info.config_parser

    @property
    def config_editor(self) -> ConfigEditor:
        return self.info.config_editor

    @property
    def get_dvd_images(self) -> list[dict]:
        """
        Get the DVD images recorded in the machine, the ejected ones included.
        They are read from the .vbox file: the API lists the images of the whole VirtualBox and does
        not tell which machine an ejected image belongs to.
        :return: List of dictionaries with uuid and location of DVD images.
        """
        return self.config_parser.get_dvd_images()

    def remove_dvd_images(self, backup: bool = True) -> None:
        """
        Eject the DVD images of the machine and forget them, the image files are kept.
        VirtualBox holds the settings of a registered machine in memory and writes them over the .vbox
        file, so the file is edited only while VirtualBox does not have the machine loaded from it.
        :param backup: Whether to create a backup of the edited .vbox file.
        """
        if self.info.is_offline():
            return self.config_editor.remove_dvd_images(backup=backup)

        uuids = {image['uuid'] for image in self.get_dvd_images}
        if not uuids:
            return

        with self._settings("eject the DVD images") as machine:
            for attachment in self._api.array(machine, 'mediumAttachments'):
                if attachment.medium is not None and attachment.medium.id in uuids:
                    machine.unmountMedium(attachment.controller, attachment.port, attachment.device, True)

        for image in self._api.array(self._api.vbox(), 'DVDImages'):
            try:
                with self._errors("remove a DVD image"):
                    if image.id in uuids:
                        image.close()
            except VirtualMachinException as error:
                # A snapshot or another machine still uses the image, or it is an image of another
                # machine and has just been removed.
                print(f"[yellow]|WARNING|{self.name}| {error}")
