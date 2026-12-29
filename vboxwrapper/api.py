# -*- coding: utf-8 -*-
"""
Access layer to the VirtualBox API (vboxapi), the only module that talks to the bindings directly.

It owns what is common to every call: the connection of the process, the threads attached to it,
the machine locks, the asynchronous operations and the translation of the API errors.
"""
import atexit
import ctypes
import filecmp
import re
import threading
import time
import warnings
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from .VMExceptions import VboxException, VirtualMachinException

if TYPE_CHECKING:
    from vboxapi import VirtualBoxManager


class VboxApi:
    """
    Process wide entry point to the VirtualBox API.

    A single VirtualBoxManager is kept for the whole process, as the VirtualBox SDK asks for.
    Threads are supported: every thread that reaches the API is attached to it on first use, so
    machines can be driven in parallel as long as each thread works on a machine of its own.
    A worker thread should release its attachment with deinit_thread() or the thread_context()
    block before it ends, otherwise the COM resources of the thread stay allocated.
    """

    # A wait for an operation is split into steps, a single long one could not be interrupted with Ctrl+C.
    _WAIT_STEP = 500

    __manager = None
    __owner_thread = None
    __at_exit_registered = False
    __lock = threading.RLock()
    __local = threading.local()

    @classmethod
    def manager(cls) -> "VirtualBoxManager":
        """
        Get the shared VirtualBox manager, creating it on first use and attaching the calling
        thread to it.
        :return: Initialized VirtualBox manager.
        """
        # another thread may have ended the manager this one was attached to
        attached = getattr(cls.__local, 'manager', None)
        if attached is not None and attached is cls.__manager:
            return attached

        with cls.__lock:
            if cls.__manager is None:
                cls.__warn_outside_main_thread()
                # The thread creating the manager is attached by the API itself.
                cls.__manager = cls.__new_manager()
                cls.__owner_thread = threading.get_ident()
                if not cls.__at_exit_registered:
                    atexit.register(cls.deinit)
                    cls.__at_exit_registered = True
            elif threading.get_ident() != cls.__owner_thread:
                cls.__manager.initPerThread()

            cls.__local.manager = cls.__manager
            return cls.__manager

    @classmethod
    def __new_manager(cls) -> "VirtualBoxManager":
        """
        Create a VirtualBox manager from the SDK bindings.
        The bindings are built from the SDK of the locally installed VirtualBox, so they are
        imported on first use only and the package stays importable on a host without VirtualBox.
        :return: New VirtualBox manager.
        """
        try:
            from vboxapi import VirtualBoxManager, __file__ as bindings
            manager = VirtualBoxManager()  # imports pywin32 or xpcom
        except ImportError as error:
            raise VboxException(
                f"[red]|ERROR| The VirtualBox API bindings (vboxapi) are not installed: {error}. "
                "Install VirtualBox and add the bindings: with uv by the 'api' extra of this package, "
                "'vboxwrapper[api]', with pip by 'pip install \"vboxapi @ git+https://github.com/l8556/"
                "VBoxWrapper.git#subdirectory=vendor/vboxapi\"'."
            ) from error
        except Exception as error:  # the class COM or XPCOM raises is not known before there is a manager
            raise VboxException(f"[red]|ERROR| Unable to connect to VirtualBox: {error}") from error

        cls.__warn_outdated_bindings(Path(bindings).parent, Path(manager.getSdkDir()))
        return manager

    @staticmethod
    def __warn_outdated_bindings(bindings: Path, sdk: Path) -> None:
        """
        Warn when the bindings were built from the SDK of another VirtualBox.
        They are a copy of the SDK made at the installation, so they stay behind when VirtualBox is
        upgraded, and the enums and the error codes they hold no longer match the running version.
        :param bindings: Directory of the imported vboxapi package.
        :param sdk: SDK directory of the installed VirtualBox.
        """
        constants = 'VirtualBox_constants.py'
        current = sdk / 'installer' / 'python' / 'vboxapi' / 'src' / 'vboxapi' / constants
        if current.is_file() and not filecmp.cmp(current, bindings / constants, shallow=False):
            warnings.warn(
                "The VirtualBox API bindings (vboxapi) were built from another version of VirtualBox. "
                "Rebuild them with 'uv sync --extra api --reinstall-package vboxapi' in a checkout of vboxwrapper, "
                "with 'uv cache clean vboxapi' and 'uv sync --reinstall-package vboxapi' in another project, "
                "with 'pip install --force-reinstall --no-deps' and the source of vboxapi for pip.",
                RuntimeWarning,
                stacklevel=5
            )

    @classmethod
    def __warn_outside_main_thread(cls) -> None:
        """
        Warn when the API is about to be initialized outside the main thread.
        The objects of the API stop working once the thread that created them ends, which takes
        the whole process down, so the first call has to come from a thread that lives on.
        """
        if threading.current_thread() is threading.main_thread():
            return

        warnings.warn(
            f"The VirtualBox API is being initialized in the thread "
            f"{threading.current_thread().name!r}. Call VboxApi.manager() from the main thread "
            f"before starting the workers, otherwise the API breaks when this thread ends.",
            RuntimeWarning,
            stacklevel=4
        )

    @classmethod
    def deinit_thread(cls) -> None:
        """
        Release the API resources of the calling thread, keeping the manager for the other threads.
        """
        attached, cls.__local.manager = getattr(cls.__local, 'manager', None), None
        if attached is not None and attached is cls.__manager and threading.get_ident() != cls.__owner_thread:
            attached.deinitPerThread()

    @classmethod
    @contextmanager
    def thread_context(cls):
        """
        Attach the calling thread to the API and detach it when the block ends.
        Meant for worker threads, the thread that created the manager is left untouched.
        """
        cls.manager()
        try:
            yield
        finally:
            cls.deinit_thread()

    @classmethod
    def deinit(cls) -> None:
        """
        Release the shared VirtualBox manager, ending the API access of the whole process.
        """
        with cls.__lock:
            if cls.__manager is not None:
                cls.__manager.deinit()
                cls.__manager = None
                cls.__owner_thread = None
        cls.__local.manager = None

    @classmethod
    @contextmanager
    def errors(cls, message: str, exception: type[VboxException] = VboxException):
        """
        Raise the API errors of the block as exceptions of this package.
        COM and XPCOM raise types of their own; the text VirtualBox gives for the error is kept.
        :param message: Message put before the text of the error.
        :param exception: Exception to raise.
        """
        manager = cls.manager()
        try:
            yield
        except manager.oXcptClass as error:
            raise exception(f"{message}: {manager.xcptGetMessage(error)}") from error

    @classmethod
    def vbox(cls):
        """
        Get the IVirtualBox singleton.
        :return: IVirtualBox object.
        """
        with cls.errors("[red]|ERROR| Unable to connect to VirtualBox"):
            return cls.manager().getVirtualBox()

    @classmethod
    def constants(cls):
        """
        Get the API enum constants, e.g. constants.MachineState_Running.
        :return: VirtualBox reflection info with all the enum values.
        """
        return cls.manager().constants

    @classmethod
    def host(cls):
        """
        Get the host of the local VirtualBox installation.
        :return: IHost object.
        """
        return cls.vbox().host

    @classmethod
    def array(cls, obj, attribute: str) -> list:
        """
        Read an attribute holding an array of an API object.
        COM hands such attributes out directly while XPCOM only exposes them through a getter,
        so they have to be read through the manager to work on every platform.
        :param obj: API object owning the attribute.
        :param attribute: Name of the attribute, e.g. networkInterfaces.
        :return: List with the values of the attribute.
        """
        return list(cls.manager().getArray(obj, attribute) or [])

    @classmethod
    def enum_name(cls, enum: str, value: int) -> str:
        """
        Get the readable name of an enum value.
        :param enum: Name of the enum, e.g. MachineState.
        :param value: Value of the enum.
        :return: Name of the value, e.g. Running, or the value itself when the enum does not know it.
        """
        for name, known_value in cls.constants().all_values(enum).items():
            if known_value == value:
                return name
        return str(value)

    @classmethod
    def state_name(cls, state: int) -> str:
        """
        Get the readable name of a MachineState value.
        :param state: Value of the MachineState enum.
        :return: Name of the state, e.g. Running.
        """
        return cls.enum_name('MachineState', state)

    @classmethod
    def is_online(cls, state: int) -> bool:
        """
        Check whether a MachineState value means the machine is up.
        :param state: Value of the MachineState enum.
        :return: True if the machine is running, paused or in another online state.
        """
        return cls.constants().MachineState_FirstOnline <= state <= cls.constants().MachineState_LastOnline

    @classmethod
    def get_machine(cls, vm_id: str) -> Optional[object]:
        """
        Find a registered virtual machine by name or UUID without raising if it is missing.
        Any other failure raises: a machine must not look unregistered because VirtualBox did not answer.
        :param vm_id: Name or UUID of the virtual machine.
        :return: IMachine object or None if the machine is not registered.
        """
        manager, vbox = cls.manager(), cls.vbox()
        with cls.errors(f"[red]|ERROR| Unable to look for the Virtual Machine {vm_id}"):
            try:
                return vbox.findMachine(vm_id)
            except manager.oXcptClass as error:
                if manager.xcptIsEqual(error, manager.constants.VBOX_E_OBJECT_NOT_FOUND):
                    return None
                raise

    @classmethod
    @contextmanager
    def shared_session(cls, machine):
        """
        Lock the machine in shared mode, which works while it is running and gives access to its console.
        A shared lock behaves as a write lock when the machine is powered off.
        :param machine: IMachine object to lock.
        :return: Locked ISession object.
        """
        session = cls.manager().openMachineSession(machine, fPermitSharing=True)
        try:
            yield session
        finally:
            cls.close_session(session)

    @classmethod
    @contextmanager
    def write_session(cls, machine):
        """
        Lock the machine for writing and save the changed settings when the block ends.
        The changes are dropped when the block raises.
        :param machine: IMachine object to modify.
        :return: Mutable IMachine object of the locked session.
        """
        session = cls.manager().openMachineSession(machine, fPermitSharing=False)
        try:
            yield session.machine
            session.machine.saveSettings()
        finally:
            cls.close_session(session)

    @classmethod
    def close_session(cls, session) -> None:
        """
        Unlock the machine of a session.
        A session loses its lock on its own when the machine goes down or fails to start. Unlocking it
        again raises, which would hide the error the session is being closed for.
        :param session: ISession object.
        """
        with suppress(cls.manager().oXcptClass):
            session.unlockMachine()

    @classmethod
    def wait_progress(cls, progress, error_message: str, timeout: int = -1) -> None:
        """
        Wait for an asynchronous API operation and raise if it has failed.
        :param progress: IProgress object returned by the operation.
        :param error_message: Message prefix used when the operation fails.
        :param timeout: Time to wait in milliseconds, -1 waits forever.
        """
        deadline = None if timeout < 0 else time.monotonic() + timeout / 1000

        with cls.errors(error_message, VirtualMachinException):
            while not progress.completed:
                if deadline is not None and time.monotonic() >= deadline:
                    raise VirtualMachinException(f"{error_message}: not finished in {timeout / 1000:g} sec")
                progress.waitForCompletion(cls._WAIT_STEP)

            if progress.resultCode != 0:
                raise VirtualMachinException(f"{error_message}: {cls._progress_error(progress)}")

    @classmethod
    def _progress_error(cls, progress) -> str:
        """
        Get the text of the error a finished operation has failed with.

        On Windows IVirtualBoxErrorInfo is an IErrorInfo, while pywin32 takes it for an IDispatch and
        crashes the process when any of its attributes is read. Its GetDescription, the sixth
        function of the interface, is therefore called by its address.
        :param progress: IProgress object of the failed operation.
        :return: Text of the error, the name of the status code when there is none.
        """
        manager = cls.manager()
        status = manager.xcptToString(progress.resultCode)
        info = progress.errorInfo
        if info is None:
            return status
        if manager.type != 'MSCOM':
            return info.text or status

        address = re.search(r'obj at (0x[0-9a-fA-F]+)', repr(info._oleobj_))
        if address is None:
            return status

        pointer = ctypes.c_void_p(int(address[1], 16))
        functions = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        get_description = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
        )(functions[5])
        text = ctypes.c_void_p()
        if get_description(pointer, ctypes.byref(text)) != 0 or not text.value:
            return status
        try:
            return ctypes.wstring_at(text.value)
        finally:
            ctypes.windll.oleaut32.SysFreeString(text)
