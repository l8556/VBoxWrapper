# -*- coding: utf-8 -*-
from datetime import datetime, timezone

from ..VMExceptions import VirtualMachinException
from ..console import console
from .machine_part import MachinePart

print = console.print


class Snapshot(MachinePart):
    """
    Class to manage snapshots of a virtual machine.

    A snapshot is given by its name or UUID. Several snapshots may have the same name, VirtualBox takes the
    one that comes first in list(), usually the oldest: pass the UUID from get_snapshots_info() to get another.
    """

    def list(self) -> list:
        """
        Get a list of snapshots for the virtual machine.
        :return: List of snapshot names, every snapshot is followed by its children.
        """
        if self.info.machine is None:
            return []
        with self._errors("read the snapshots"):
            return [snapshot.name for snapshot in self._snapshots()]

    def delete(self, name: str) -> None:
        """
        Delete a snapshot.
        :param name: Name or UUID of the snapshot to delete.
        """
        action = f"delete the snapshot {name}"
        with self._session(action) as session:
            snapshot = self._find(session.machine, name, action)
            self._api.wait_progress(session.machine.deleteSnapshot(snapshot.id), self._error(action))
        print(f"[green]|INFO| Snapshot [cyan]{name}[/] deleted.")

    def restore(self, name: str = None) -> None:
        """
        Restore a snapshot.
        :param name: Name or UUID of the snapshot to restore. If None, restore the current snapshot.
        """
        action = f"restore the snapshot {name or ''}".strip()
        with self._session(action) as session:
            snapshot = self._find(session.machine, name, action) if name else session.machine.currentSnapshot
            if snapshot is None:
                raise VirtualMachinException(f"{self._error(action)}: the machine has no snapshots")
            print(f"[green]|INFO|{self.name}| Restoring snapshot: [cyan]{snapshot.name}[/]")
            self._api.wait_progress(session.machine.restoreSnapshot(snapshot), self._error(action))

    def rename(self, old_name: str, new_name: str) -> None:
        """
        Rename a snapshot.
        :param old_name: Current name or UUID of the snapshot.
        :param new_name: New name for the snapshot.
        """
        action = f"rename the snapshot {old_name}"
        with self._session(action) as session:
            self._find(session.machine, old_name, action).name = new_name
        print(f"[green]|INFO| Snapshot [cyan]{old_name}[/] has been renamed to [cyan]{new_name}[/]")

    def take(self, name: str, description: str = '', pause: bool = True) -> None:
        """
        Take a snapshot.
        :param name: Name for the new snapshot.
        :param description: Description of the new snapshot.
        :param pause: True to pause a running machine while the snapshot is taken.
        """
        action = f"take the snapshot {name}"
        with self._session(action) as session:
            progress, _ = session.machine.takeSnapshot(name, description, pause)
            self._api.wait_progress(progress, self._error(action))

    def get_snapshots_info(self) -> list:
        """
        Get information about the snapshots.
        :return: List of dictionaries (uuid, name, created, description), every snapshot is followed by its children.
        """
        if self.info.is_offline():
            return self.info.config_parser.get_snapshots_info()

        with self._errors("read the snapshots"):
            return [self._describe(snapshot) for snapshot in self._snapshots()]

    def get_current_snapshot_info(self) -> dict:
        """
        Get information about the current snapshot.
        :return: Dictionary with snapshot information (uuid, name, created, description), empty without snapshots.
        """
        if self.info.is_offline():
            return self.info.config_parser.get_current_snapshot_info()

        with self._errors("read the current snapshot"):
            snapshot = self.machine.currentSnapshot
            return self._describe(snapshot) if snapshot is not None else {}

    def _find(self, machine, name: str, action: str):
        """
        Find a snapshot.
        :param machine: IMachine object to look in.
        :param name: Name or UUID of the snapshot.
        :param action: What the snapshot is needed for, used in the message of an error.
        :return: ISnapshot object.
        """
        if not name:  # findSnapshot('') is the first snapshot of the machine
            raise VirtualMachinException(f"{self._error(action)}: the name of the snapshot is empty")
        return machine.findSnapshot(name)

    def _snapshots(self):
        """
        Walk the snapshots of the machine from the root one.
        :return: Generator of ISnapshot objects.
        """
        machine = self.machine
        snapshots = [machine.findSnapshot('')] if machine.snapshotCount else []

        while snapshots:
            snapshot = snapshots.pop()
            yield snapshot
            snapshots.extend(reversed(self._api.array(snapshot, 'children')))

    @staticmethod
    def _describe(snapshot) -> dict:
        """
        Describe a snapshot the way the .vbox file does.
        :param snapshot: ISnapshot object.
        :return: Dictionary with snapshot information.
        """
        # timeStamp is in milliseconds, the time in the .vbox file has no fraction of a second
        created = datetime.fromtimestamp(int(snapshot.timeStamp) // 1000, timezone.utc)
        return {
            'uuid': str(snapshot.id).strip('{}'),
            'name': snapshot.name,
            'created': f'{created:%Y-%m-%dT%H:%M:%SZ}',
            'description': snapshot.description,
        }
