# -*- coding: utf-8 -*-
import codecs
import ntpath
import posixpath
import re
import shlex
import time
from collections import deque
from contextlib import contextmanager, nullcontext, suppress
from os import listdir, makedirs, truncate
from os.path import abspath, basename, dirname, exists, getsize, isdir, isfile, islink, join, realpath
from subprocess import CompletedProcess
from typing import Callable
from uuid import uuid4

from rich.console import Console
from rich.text import Text

from ..VMExceptions import VboxException
from ..api import VboxApi
from ..console import console
from .virtualmachine import VirtualMachine

print = console.print


class FileUtils:
    """
    Class to perform file-related operations on a virtual machine.

    The operations run through the guest sessions of the VirtualBox API, so the credentials are
    passed directly to VirtualBox instead of the command line of a program.
    """

    _api = VboxApi
    # Prefix for guest session names; each session gets a unique suffix to avoid
    # VERR_DUPLICATE when sessions are opened in quick succession on the same VM.
    _SESSION_NAME_PREFIX = 'vboxwrapper'
    _SESSION_TIMEOUT = 30 * 1000
    # A user is logged in a while before the guest control service of VBoxService accepts sessions,
    # so for so many seconds the answer that the service is not ready is waited out.
    _READY_TIMEOUT = 30
    # Refusals the Guest Additions also give for no lasting reason, mostly soon after the boot.
    _TRANSIENT_ERRORS = ('verr_duplicate', 'verr_timeout', 'access_denied', 'not able to logon', 'unable to log in')
    _READ_TIMEOUT = 500
    _READ_SIZE = 64 * 1024
    _STDIN_HANDLE = 0
    _STDOUT_HANDLE = 1
    _STDERR_HANDLE = 2
    # The output of a guest is plain text: markup and emoji codes of rich must not be read out of a log
    # line, and the highlighter and the line wrapping only cost time on a long log.
    _OUTPUT_CONSOLE = Console(soft_wrap=True, markup=False, emoji=False, highlight=False)
    # Executable and arguments of the shells the commands can be executed with.
    # Linux uses a login shell (-l) so PATH and other profile settings of the user are loaded;
    # the guest control alone does not apply the Linux user profile the way it does on Windows.
    _SHELLS = {
        'powershell': ('C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe', ['-Command']),
        'cmd': ('C:\\Windows\\System32\\cmd.exe', ['/q', '/s', '/c']),
        'bash': ('/bin/bash', ['-l', '-c']),
    }
    # PowerShell joins everything after -Command into one script. Without this statement the output comes
    # in the OEM code page of the guest, where the letters the page does not have are lost.
    _POWERSHELL_UTF8 = '[Console]::OutputEncoding = [Text.Encoding]::UTF8;'
    _POWERSHELL_UTF8_INPUT = '[Console]::InputEncoding = [Text.Encoding]::UTF8;'
    # Statements that have to stay the first ones of a script, after nothing but comments. An attribute,
    # e.g. [CmdletBinding()], stands in front of param() and unlike a type has parentheses.
    _POWERSHELL_HEADER = re.compile(
        r'(?:\s|#[^\n]*|<#.*?#>)*+(?:param\s*\(|\[\s*[\w.]+\s*\(|using\s|(?:dynamicparam|begin|process|end)\s*\{)',
        re.IGNORECASE | re.DOTALL
    )

    def __init__(self, vm_id: str | VirtualMachine, username: str,  password: str, os_type: str = None):
        """
        Initialize FileUtils with the virtual machine ID, username, and password.
        :param vm_id: Virtual machine ID.
        :param username: Username for authentication.
        :param password: Password for authentication.
        :param os_type: Guest OS type, read from the machine when omitted.
        """
        self.vm = vm_id if isinstance(vm_id, VirtualMachine) else VirtualMachine(vm_id=vm_id)
        self.name = self.vm.name
        self.os_type = os_type
        self._username = username
        self._password = password

    def copy_to(self, local_path: str, remote_path: str) -> CompletedProcess:
        """
        Copy a file or the contents of a directory from the host to the virtual machine.
        Symbolic links inside a directory are replaced by the files and directories they lead to.
        :param local_path: Source path.
        :param remote_path: Destination path.
        :return: CompletedProcess with the return code of the operation.
        """
        # A relative host path is not resolved by VirtualBox and the copy fails without a reason.
        source = abspath(local_path)
        command = f"copy {source} to the guest: {remote_path}"
        if not exists(source):
            return self._failed(command, f"|ERROR|{self.name}| Path not found: {source}")

        def copy(guest_session, error_message: str) -> None:
            copy_source = self._copy_dir_to if isdir(source) else self._copy_file_to
            copy_source(guest_session, source, remote_path, error_message)

        return self._perform(command, f"copy {source}", copy)

    def copy_from(self, remote_path: str, local_path: str) -> CompletedProcess:
        """
        Copy a file or the contents of a directory from the virtual machine to the host.
        Symbolic links inside a directory are skipped.
        :param remote_path: Source path.
        :param local_path: Destination path.
        :return: CompletedProcess with the return code of the operation.
        """
        destination = abspath(local_path)

        def copy(guest_session, error_message: str) -> None:
            if self._is_guest_directory(guest_session, remote_path):
                self._copy_dir_from(guest_session, remote_path, destination, error_message)
            else:
                makedirs(dirname(destination), exist_ok=True)
                self._copy_file_from(guest_session, remote_path, destination, error_message)

        return self._perform(f"copy {remote_path} from the guest: {destination}", f"copy {remote_path}", copy)

    def create_dir(self, remote_path: str) -> CompletedProcess:
        """
        Create a directory on the virtual machine, including the missing parent directories.
        :param remote_path: Path of the directory in the guest.
        :return: CompletedProcess with the return code of the operation.
        """
        return self._perform(
            f'create directory {remote_path}',
            f"create {remote_path}",
            lambda guest_session, _: self._create_dir(guest_session, remote_path)
        )

    def run_cmd(
            self,
            command: str,
            shell: str = None,
            stdout: bool = True,
            stderr: bool = True,
            wait_stdout: bool = True,
            status_bar: bool = False,
            max_stdout_lines: int = 20,
            env: dict = None,
            stdin: str = None
    ) -> CompletedProcess:
        """
        Run a command on the virtual machine.

        This method starts the command with the shell of the guest operating system and waits
        until it has finished, collecting its output on the way.
        The guest takes a command for finished only when nobody holds its output any more, so a process
        left in the background needs an output of its own ('server > log 2>&1 &') or wait_stdout=False.

        :param wait_stdout: The command to wait for stdout
        :param stdout: If True, captures and optionally prints the standard output. Defaults to True.
        :param stderr: If True, captures and optionally prints the standard error. Defaults to True.
        :param status_bar: If True, displays a status bar for output updates. Defaults to False.
        :param max_stdout_lines: The maximum number of lines to retain and display in the status bar. Defaults to 20.
        :param command: The command to run on the virtual machine.
        :param shell: Optional shell to use for running the command. If not provided,
        the default shell for the operating system is used.
        :param env: Environment variables set for the command, e.g. {'PATH': '/home/user/.local/bin'}.
        The guest starts the command with a minimal environment, so a variable given here replaces
        the value of the guest instead of extending it.
        :param stdin: Text fed to the standard input of the command, which is closed afterwards.
        Keeps secrets out of the command line of the guest, where any user could read them. The guest
        takes about 64 KB, a longer text is an error and has to be copied as a file. PowerShell reads other
        letters than the English ones with Read-Host or [Console]::In, in $input they are damaged.
        PowerShell 2.0 gives the text only in $input: [Console]::In is empty there and Read-Host never ends.
        :return: A `CompletedProcess` object containing the command, return code, stdout, and stderr.
        The output is read as UTF-8. PowerShell is switched to it, unless the command starts with param(), using
        or begin/process/end. Such a command and cmd write in the OEM code page and lose other letters than
        the English ones.
        """
        return self._perform(command, "run the command", lambda guest_session, _: self._execute(
            guest_session, command, shell, stdout, stderr, wait_stdout, status_bar, max_stdout_lines, env, stdin
        ))

    def _perform(self, command: str, action: str, operation: Callable) -> CompletedProcess:
        """
        Run an operation in a guest session of its own and report its result as a finished process.
        :param command: Command or description of the operation, kept in the result.
        :param action: What the operation does, used in the message of an error.
        :param operation: Function called with the guest session and the message of an error. It returns
        the result of the process it has run, or nothing when it only had to succeed.
        :return: CompletedProcess of the operation, with a non zero return code when it has failed.
        """
        error_message = f"|ERROR|{self.name}| Unable to {action}"
        try:
            with self._api.errors(error_message), self._guest_session() as guest_session:
                result = operation(guest_session, error_message)
            return result or CompletedProcess(command, returncode=0, stdout='', stderr='')
        except (VboxException, OSError) as error:
            return self._failed(command, str(error).removeprefix('[red]'))  # the result is not a markup

    @contextmanager
    def _guest_session(self):
        """
        Open a guest session on the running machine and close it when the block ends.
        :return: IGuestSession logged in as the configured user.
        """
        if not self.vm.power_status():
            raise VboxException(f"|ERROR|{self.name}| VirtualMachine is not running.")

        with self._api.shared_session(self.vm.machine) as session:
            guest_session = self._create_guest_session(session, self._api.constants())
            try:
                yield guest_session
            finally:
                self._close_guest_session(guest_session)

    def _create_guest_session(self, session, constants, max_attempts: int = 5):
        """
        Log in to the guest.
        This is the only place where a login is repeated: every refused one counts against the lockout
        policy of the guest account, so the operations above must not multiply the attempts.
        :param session: Open VirtualBox machine session with a console.
        :param constants: VirtualBox COM constants.
        :param max_attempts: How many times the guest may refuse the login.
        :return: Started IGuestSession.
        """
        ready_deadline = time.monotonic() + self._READY_TIMEOUT
        attempt = 1

        while True:
            guest_session = None
            try:
                with self._api.errors(f"|ERROR|{self.name}| Unable to open a guest session"):
                    if session.console is None:
                        raise VboxException(f"|ERROR|{self.name}| VirtualMachine is not running.")
                    guest_session = session.console.guest.createSession(
                        self._username, self._password, '', f'{self._SESSION_NAME_PREFIX}-{uuid4().hex}'
                    )
                    result = guest_session.waitFor(constants.GuestSessionWaitForFlag_Start, self._SESSION_TIMEOUT)
                    if result == constants.GuestSessionWaitResult_Start:
                        return guest_session
                    raise VboxException(
                        f"|ERROR|{self.name}| Unable to log in to the guest as {self._username}. "
                        f"Check the credentials and that the Guest Additions are running."
                    )
            except VboxException as error:
                self._close_guest_session(guest_session)
                text = str(error).lower()
                if 'not ready' in text or 'not_ready' in text:
                    if time.monotonic() >= ready_deadline:
                        raise
                elif attempt >= max_attempts or not self._is_transient(error):
                    raise
                else:
                    attempt += 1
                time.sleep(min(attempt * 0.5, 3.0))

    @classmethod
    def _is_transient(cls, error: VboxException) -> bool:
        text = str(error).lower()
        return any(token in text for token in cls._TRANSIENT_ERRORS)

    def _close_guest_session(self, guest_session) -> None:
        """
        Close a guest session and give Guest Additions time to release it.
        :param guest_session: Session to close, or None.
        """
        if guest_session is None:
            return
        with suppress(self._api.manager().oXcptClass):  # the session may already be gone
            guest_session.close()
        # Rapid reopen on Linux GA frequently yields VERR_DUPLICATE without this pause.
        time.sleep(1.0)

    # Directories are copied file by file: directoryCopyToGuest leaves out the links to files, and on Windows
    # a link to a directory fails it; directoryCopyFromGuest fails with the Guest Additions older than 7.1.

    def _copy_dir_to(
            self, guest_session, source: str, remote_path: str, error_message: str, parents: tuple = ()
    ) -> None:
        """
        Copy the contents of a host directory to the guest.
        :param guest_session: Started IGuestSession.
        :param source: Directory of the host.
        :param remote_path: Directory of the guest, created when it is missing.
        :param error_message: Message of an error.
        :param parents: Real paths of the directories this one is being copied with.
        """
        self._create_dir(guest_session, remote_path)
        parents = (*parents, realpath(source))
        for name in listdir(source):
            path, target = join(source, name), posixpath.join(remote_path, name)  # Windows guests take '/' too
            if isdir(path):
                if realpath(path) not in parents:  # a link to a parent would be followed without an end
                    self._copy_dir_to(guest_session, path, target, error_message, parents)
            elif isfile(path) or not exists(path):  # not a pipe or a socket; a broken link has to be an error
                self._copy_file_to(guest_session, path, target, error_message, follow_links=True)

    def _copy_dir_from(self, guest_session, remote_path: str, destination: str, error_message: str) -> None:
        """
        Copy the contents of a guest directory to the host.
        :param guest_session: Started IGuestSession.
        :param remote_path: Directory of the guest.
        :param destination: Directory of the host, created when it is missing.
        :param error_message: Message of an error.
        """
        constants = self._api.constants()
        copy = {constants.FsObjType_Directory: self._copy_dir_from, constants.FsObjType_File: self._copy_file_from}
        makedirs(destination, exist_ok=True)
        for name, kind in self._list_guest_dir(guest_session, remote_path):
            if kind not in copy:
                continue
            if basename(name) != name:  # a Linux guest allows 'C:\x', which leads out of the directory on Windows
                raise VboxException(f"{error_message}: the host does not allow the name {name}")
            copy[kind](guest_session, posixpath.join(remote_path, name), join(destination, name), error_message)

    def _copy_file_to(
            self, guest_session, source: str, remote_path: str, error_message: str, follow_links: bool = False
    ) -> None:
        constants = self._api.constants()
        # without the flag VirtualBox refuses to write a file of the guest through a link
        flag = constants.FileCopyFlag_FollowLinks if follow_links else constants.FileCopyFlag_None
        if islink(source):  # VirtualBox refuses to copy a link
            if remote_path.endswith(('/', '\\')):  # the file is to get the name of the source
                remote_path += basename(source)
            source = realpath(source)
        self._copy_file(lambda: guest_session.fileCopyToGuest(source, remote_path, [flag]), error_message)

    def _copy_file_from(self, guest_session, remote_path: str, destination: str, error_message: str) -> None:
        flags = [self._api.constants().FileCopyFlag_None]
        old_size = getsize(destination) if isfile(destination) else 0
        size = 0

        def copy():
            nonlocal size
            if old_size:
                # fileQuerySize() mixes up the arguments of its error text, which may crash the machine
                size = guest_session.fsObjQueryInfo(remote_path, True).objectSize
            return guest_session.fileCopyFromGuest(remote_path, destination, flags)

        self._copy_file(copy, error_message)
        if size < old_size == getsize(destination):  # VirtualBox leaves the end of a longer file in its place
            truncate(destination, size)

    def _copy_file(self, copy: Callable, error_message: str, max_attempts: int = 5) -> None:
        """
        Copy a file, repeating a failure that may pass. The session stays open: a new login would count
        against the lockout policy of the guest account.
        :param copy: Function that starts the copying and returns its IProgress.
        :param error_message: Message of an error.
        :param max_attempts: How many times the copying may fail.
        """
        for attempt in range(1, max_attempts + 1):
            try:
                with self._api.errors(error_message):
                    return self._api.wait_progress(copy(), error_message)
            except VboxException as error:
                if attempt == max_attempts or not self._is_transient(error):
                    raise
                time.sleep(min(attempt, 3.0))

    def _list_guest_dir(self, guest_session, path: str) -> list[tuple]:
        """
        List a guest directory.
        :param guest_session: Started IGuestSession.
        :param path: Directory of the guest.
        :return: Name and FsObjType of every entry.
        """
        manager, entries, ends = self._api.manager(), [], 0
        directory = guest_session.directoryOpen(path, '', [])
        try:
            # With the Guest Additions older than 7.1 VirtualBox may report the end between two entries
            # of a long list and go on with the next read, only the real end is reported again.
            while ends < 2:
                try:
                    entry = directory.read()
                except manager.oXcptClass as error:
                    if not manager.xcptIsEqual(error, manager.constants.VBOX_E_OBJECT_NOT_FOUND):
                        raise
                    ends += 1
                    continue
                ends = 0
                if entry.name not in ('.', '..'):
                    entries.append((entry.name, entry.type))
        finally:
            with suppress(manager.oXcptClass):
                directory.close()
        return entries

    def _create_dir(self, guest_session, path: str) -> None:
        """
        Create a directory and its missing parents in the guest.
        :param guest_session: Started IGuestSession.
        :param path: Path of the directory.
        """
        parents = self._api.constants().DirectoryCreateFlag_Parents
        try:
            guest_session.directoryCreate(path, 0o755, [parents])
        except self._api.manager().oXcptClass:
            # directoryCreate fails at random on some builds of the Linux Guest Additions
            command = f'mkdir -p -- {shlex.quote(path)}'
            if self._is_windows_guest() or self._execute(
                    guest_session, command, stdout=False, stderr=False
            ).returncode != 0:
                raise

    def _is_guest_directory(self, guest_session, path: str) -> bool:
        """
        Check whether a path on the guest is a directory.
        :param guest_session: Started IGuestSession.
        :param path: Path inside the guest.
        :return: True if the path exists and is a directory.
        """
        with suppress(self._api.manager().oXcptClass):  # raised for a missing path
            return bool(guest_session.directoryExists(path, True))
        return False

    def _execute(
            self,
            guest_session,
            command: str,
            shell: str = None,
            stdout: bool = True,
            stderr: bool = True,
            wait_stdout: bool = True,
            status_bar: bool = False,
            max_stdout_lines: int = 20,
            env: dict = None,
            stdin: str = None
    ) -> CompletedProcess:
        """
        Run a command in an open guest session, the parameters are those of run_cmd.
        :param guest_session: Started IGuestSession.
        :return: CompletedProcess of the command.
        """
        constants = self._api.constants()
        executable, arguments = self._get_run_cmd(shell, command, has_input=stdin is not None)
        environment = [f'{name}={value}' for name, value in {**self._default_env(), **(env or {})}.items()]
        # Profile is honoured on Windows guests. Linux guests still get a minimal environment from
        # Guest Additions, so bash is started as a login shell (-l) and HOME/PATH are set explicitly.
        flags = [constants.ProcessCreateFlag_Profile]
        if executable == self._SHELLS['cmd'][0]:
            # The Guest Additions would put \" in place of every quote, which cmd does not understand.
            flags.append(constants.ProcessCreateFlag_UnquotedArguments)
        if wait_stdout:
            flags += [constants.ProcessCreateFlag_WaitForStdOut, constants.ProcessCreateFlag_WaitForStdErr]

        # An empty working directory keeps the default of the guest, a zero timeout lets
        # the command run for as long as it needs.
        process = guest_session.processCreate(executable, arguments, '', environment, flags, 0)
        process.waitFor(constants.ProcessWaitForFlag_Start, self._SESSION_TIMEOUT)
        if stdin is not None:
            self._write_stdin(process, stdin)
        _stdout, _stderr = self._read_output(
            process, command, wait_stdout, stdout, stderr, status_bar, max_stdout_lines
        )
        return CompletedProcess(
            command,
            returncode=self._get_exit_code(process),
            stdout=_stdout.strip(),
            stderr=_stderr.strip()
        )

    def _is_windows_guest(self) -> bool:
        """
        Check whether the guest OS is Windows.
        :return: True if the guest is Windows.
        """
        return 'windows' in (self.os_type or self.vm.get_os_type() or '').lower()

    def _write_stdin(self, process, data: str) -> None:
        """
        Send text to the standard input of a guest process and close the stream.
        :param process: IGuestProcess to write to.
        :param data: Text to write, a trailing newline is added when it is missing.
        """
        constants = self._api.constants()
        payload = (data if data.endswith('\n') else f'{data}\n').encode('utf-8')
        written = process.write(
            self._STDIN_HANDLE, constants.ProcessInputFlag_EndOfFile, payload, self._SESSION_TIMEOUT
        )
        if written < len(payload):
            process.waitFor(constants.ProcessWaitForFlag_Terminate, 1000)  # a command that has ended takes nothing
            if process.status in self._running_statuses():  # it would wait for the end of its input forever
                raise VboxException(
                    f"|ERROR|{self.name}| The guest took {written} of {len(payload)} bytes of the input, "
                    f"copy a text of this size as a file"
                )

    def _read_output(
            self,
            process,
            command: str,
            wait_stdout: bool,
            stdout: bool,
            stderr: bool,
            status_bar: bool,
            max_stdout_lines: int
    ) -> tuple:
        """
        Read the output of a guest process until it has finished.
        :param process: IGuestProcess to read.
        :param command: Command the process runs, shown in the status bar.
        :param wait_stdout: True if the process was started with the output streams attached.
        :param stdout: True to print the standard output.
        :param stderr: True to print the standard error.
        :param status_bar: True to show the output in a status bar instead of printing it.
        :param max_stdout_lines: Number of lines kept in the status bar.
        :return: Tuple with the collected standard output and standard error.
        """
        constants = self._api.constants()
        out_chunks, err_chunks = [], []
        # A read may end in the middle of a character, the decoders keep its bytes for the next one.
        # PowerShell 2.0 puts a byte order mark in front of its output, 'utf-8-sig' drops it.
        new_decoder = codecs.getincrementaldecoder('utf-8-sig')
        out_decoder, err_decoder = new_decoder('replace'), new_decoder('replace')
        # A command producing megabytes of log is read in tens of thousands of chunks, so the
        # chunks are joined once at the end instead of growing a single string, and the status bar
        # is fed from the last lines only instead of from the whole collected output.
        recent_lines = deque(maxlen=max(max_stdout_lines, 1))
        unfinished_line = ''

        title = Text(self._printable(f'Exec command:{command}'), style='cyan')
        with Console().status(title) if status_bar else nullcontext() as status:
            while True:
                out_data = self._read_stream(process, self._STDOUT_HANDLE) if wait_stdout else b''
                err_data = self._read_stream(process, self._STDERR_HANDLE) if wait_stdout else b''
                out_chunk, err_chunk = out_decoder.decode(out_data), err_decoder.decode(err_data)

                if out_chunk:
                    out_chunks.append(out_chunk)
                    if stdout:
                        if status_bar:
                            unfinished_line = self._collect_lines(
                                recent_lines, unfinished_line, out_chunk
                            )
                            recent_output = self._recent_output(recent_lines, unfinished_line)
                            status.update(Text(self._printable(recent_output), style='cyan'))
                        else:
                            self._OUTPUT_CONSOLE.print(self._printable(out_chunk), end='')

                if err_chunk:
                    err_chunks.append(err_chunk)
                    if stderr:
                        self._OUTPUT_CONSOLE.print(self._printable(err_chunk), end='', style='red')

                if out_data or err_data:
                    continue

                if process.status not in self._running_statuses():
                    break
                # Reading returns at once when the guest has nothing to give, so without this wait
                # the loop spins thousands of times a second and burns a core of the host for the
                # whole run of the command.
                process.waitFor(constants.ProcessWaitForFlag_Terminate, self._READ_TIMEOUT)
        out_chunks.append(out_decoder.decode(b'', final=True))
        err_chunks.append(err_decoder.decode(b'', final=True))
        return ''.join(out_chunks), ''.join(err_chunks)

    @classmethod
    def _printable(cls, text: str) -> str:
        """
        Replace the characters the output cannot show.
        An output redirected on Windows has the ANSI encoding. A single character missing from it fails
        not only this print but all the next ones, as rich keeps the text it could not write.
        :param text: Text to print.
        :return: Text that is safe to print.
        """
        encoding = cls._OUTPUT_CONSOLE.encoding
        return text.encode(encoding, 'replace').decode(encoding)

    @staticmethod
    def _collect_lines(recent_lines: deque, unfinished_line: str, chunk: str) -> str:
        """
        Move the complete lines of a chunk of output into the queue of the recent lines.
        :param recent_lines: Queue keeping the last lines, older ones fall out of it.
        :param unfinished_line: Part of a line left over from the previous chunk.
        :param chunk: Output read from the guest.
        :return: Part of a line the next chunk continues.
        """
        lines = (unfinished_line + chunk).split('\n')
        # Whatever follows the last newline is not a line yet, it is empty when the chunk ended
        # with a newline.
        rest = lines.pop()
        recent_lines.extend(line.rstrip('\r') for line in lines)
        return rest

    @staticmethod
    def _recent_output(recent_lines: deque, unfinished_line: str) -> str:
        """
        Build the last lines of the output the status bar shows.
        :param recent_lines: Queue keeping the last complete lines.
        :param unfinished_line: Line the guest has not finished writing.
        :return: Last lines of the output.
        """
        lines = [*recent_lines, unfinished_line] if unfinished_line else list(recent_lines)
        return '\n'.join(lines[-recent_lines.maxlen:])

    def _read_stream(self, process, handle: int) -> bytes:
        """
        Read the data waiting on one of the output streams of a guest process.
        :param process: IGuestProcess to read.
        :param handle: Stream to read, 1 for the standard output and 2 for the standard error.
        :return: Data, empty when the stream has nothing to give.
        """
        try:
            # The guest answers at once even when it has nothing. What it sends after the timeout is lost.
            data = process.read(handle, self._READ_SIZE, self._SESSION_TIMEOUT)
        except self._api.manager().oXcptClass:  # reading a closed stream raises
            return b''
        return bytes(data) if data else b''

    def _default_env(self) -> dict:
        """
        Build the environment a guest process should start with.

        Linux Guest Additions start processes with a minimal environment (often without HOME),
        so login shells cannot load ~/.profile and miss /usr/local/bin and ~/.local/bin where
        newer Python and user tools usually live. Mirror the PATH used by the systemd runner.
        :return: Default environment variables, empty for Windows guests.
        """
        if self._is_windows_guest():
            return {}

        home = '/root' if self._username == 'root' else f'/home/{self._username}'
        path = (
            '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:'
            f'{home}/.local/bin'
        )
        return {
            'HOME': home,
            'USER': self._username,
            'LOGNAME': self._username,
            'SHELL': '/bin/bash',
            'PATH': path,
        }

    def _get_run_cmd(self, shell: str, command: str, has_input: bool = False) -> tuple:
        """
        Build the executable and the arguments running a command through a shell.

        This method determines the correct syntax for running a command based on
        the operating system of the virtual machine.

        :param shell: The shell to use for running the command.
        :param command: The command to run on the virtual machine.
        :param has_input: True if text is going to be sent to the standard input of the command.
        :return: Tuple with the path of the shell and its arguments, argument 0 included.
        """
        requested = (shell or ('powershell' if self._is_windows_guest() else 'bash')).lower()
        for name, (executable, arguments) in self._SHELLS.items():
            if name in requested:
                if name == 'powershell':
                    if not has_input:  # PowerShell 2.0 (Windows 7 and older) does not exit before its input ends
                        arguments = ['-InputFormat', 'none', *arguments]
                    if not self._POWERSHELL_HEADER.match(command):
                        arguments = [*arguments, self._POWERSHELL_UTF8]
                        if has_input:
                            arguments.append(self._POWERSHELL_UTF8_INPUT)
                elif name == 'cmd':
                    command = f'"{command}"'  # /s takes off these quotes and nothing else
                return executable, [ntpath.basename(executable), *arguments, command]

        # An unknown shell is used as it is written, e.g. '/bin/sh -c'.
        executable, *arguments = shell.split()
        return executable, [ntpath.basename(executable), *arguments, command]

    @classmethod
    def _running_statuses(cls) -> tuple:
        """
        Get the ProcessStatus values meaning the guest process has not finished yet.
        :return: Tuple with the values of the running states.
        """
        constants = cls._api.constants()
        return (
            constants.ProcessStatus_Starting,
            constants.ProcessStatus_Started,
            constants.ProcessStatus_Paused,
            constants.ProcessStatus_Terminating,
        )

    def _get_exit_code(self, process) -> int:
        """
        Get the exit code of a finished guest process.
        :param process: IGuestProcess that has terminated.
        :return: Exit code of the process, 1 when it did not terminate normally.
        """
        constants = self._api.constants()
        if process.status == constants.ProcessStatus_TerminatedNormally:
            return process.exitCode
        return process.exitCode or 1

    @classmethod
    def _failed(cls, command: str, message: str) -> CompletedProcess:
        """
        Report a failed operation the same way a finished process is reported.
        :param command: Operation that has failed.
        :param message: Message describing the failure.
        :return: CompletedProcess with a non zero return code.
        """
        print(cls._printable(message), style='red', markup=False)
        return CompletedProcess(command, returncode=1, stdout='', stderr=message)
