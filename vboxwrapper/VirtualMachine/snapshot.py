# -*- coding: utf-8 -*-
from datetime import datetime, timezone

from ..VMExceptions import VirtualMachinException
from ..console import console
from .machine_part import MachinePart

print = console.print


class Snapshot(MachinePart):
    """
    Class to manage snapshots of a virtual machine.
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
        :param name: Name of the snapshot to delete.
        """
        action = f"delete the snapshot {name}"
        with self._session(action) as session:
            snapshot = session.machine.findSnapshot(name)
            self._api.wait_progress(session.machine.deleteSnapshot(snapshot.id), self._error(action))
        print(f"[green]|INFO| Snapshot [cyan]{name}[/] deleted.")

    def restore(self, name: str = None) -> None:
        """
        Restore a snapshot.
        :param name: Name of the snapshot to restore. If None, restore the most recent snapshot.
        """
        action = f"restore the snapshot {name or ''}".strip()
        with self._session(action) as session:
            # findSnapshot('') is the first snapshot of the machine, while no name means the current one
            snapshot = session.machine.findSnapshot(name) if name else session.machine.currentSnapshot
            if snapshot is None:
                raise VirtualMachinException(f"{self._error(action)}: the machine has no snapshots")
            print(f"[green]|INFO|{self.name}| Restoring snapshot: [cyan]{snapshot.name}[/]")
            self._api.wait_progress(session.machine.restoreSnapshot(snapshot), self._error(action))

    def rename(self, old_name: str, new_name: str) -> None:
        """
        Rename a snapshot.
        :param old_name: Current name of the snapshot.
        :param new_name: New name for the snapshot.
        """
        with self._session(f"rename the snapshot {old_name}") as session:
            session.machine.findSnapshot(old_name).name = new_name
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
