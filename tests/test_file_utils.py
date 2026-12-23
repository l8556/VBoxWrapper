# -*- coding: utf-8 -*-
import io
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from conftest import ApiError
from vboxwrapper import FileUtils, VirtualMachine

STARTED = 'GuestSessionWaitResult_Start'


@pytest.fixture
def guest(manager, no_sleep) -> MagicMock:
    """The guest of a running machine that accepts every login."""
    manager.getVirtualBox().findMachine.return_value.state = 5
    guest = manager.openMachineSession.return_value.console.guest
    guest.session = guest.createSession.return_value
    guest.session.waitFor.return_value = STARTED
    done = MagicMock(completed=True, resultCode=0)
    for name in ('fileCopyToGuest', 'fileCopyFromGuest'):
        getattr(guest.session, name).return_value = done
    return guest


@pytest.fixture
def files() -> FileUtils:
    return FileUtils('vm', username='user', password='secret', os_type='linux')


def process(*stdout: bytes, exit_code: int = 0) -> MagicMock:
    """A guest process that has finished and left its output to read in the given chunks."""
    chunks = {1: list(reversed(stdout)), 2: []}
    return MagicMock(
        status='ProcessStatus_TerminatedNormally',
        exitCode=exit_code,
        read=lambda handle, _size, _timeout: chunks[handle].pop() if chunks[handle] else b'',
        write=MagicMock(side_effect=lambda _handle, _flag, data, _timeout: len(data))
    )


NO_MORE = ApiError('No more entries', 0x80BB0001)


def guest_directory(*entries) -> MagicMock:
    """An open guest directory: read() returns the given (name, type) or raises the given error."""
    objects = []
    for entry in entries:
        if isinstance(entry, tuple):
            name, kind = entry
            entry = MagicMock(type=f'FsObjType_{kind}')
            entry.name = name
        objects.append(entry)
    return MagicMock(read=MagicMock(side_effect=[*objects, NO_MORE, NO_MORE]))


def link(path, target) -> None:
    """Make a symbolic link. Windows allows it only to some users, but a junction to everyone."""
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as error:
        if not target.is_dir():
            pytest.skip(str(error))
        import _winapi
        _winapi.CreateJunction(str(target), str(path))


class TestLogin:
    @pytest.mark.parametrize('operation', [
        lambda files, path: files.run_cmd('true'),
        lambda files, path: files.create_dir('/tmp/a'),
        lambda files, path: files.copy_to(str(path), '/tmp/a'),
        lambda files, path: files.copy_from('/tmp/a', str(path / 'a')),
    ])
    def test_refused_login_is_not_multiplied(self, guest, files, tmp_path, operation):
        """Every refusal counts against the lockout policy of the guest account."""
        guest.session.waitFor.side_effect = ApiError('The specified user was not able to logon on guest')
        result = operation(files, tmp_path)
        assert result.returncode == 1 and 'not able to logon' in result.stderr
        assert guest.createSession.call_count == 5

    def test_number_of_logins_can_be_limited(self, guest, files):
        login = files._create_guest_session
        files._create_guest_session = lambda session, constants: login(session, constants, max_attempts=1)
        guest.session.waitFor.side_effect = ApiError('The specified user was not able to logon on guest')
        assert files.run_cmd('true').returncode == 1
        assert guest.createSession.call_count == 1

    def test_service_that_starts_after_the_boot_is_waited_for(self, guest, files):
        not_ready = ApiError('The guest execution service is not ready (yet)')
        guest.session.waitFor.side_effect = [not_ready] * 8 + [STARTED]
        assert files.create_dir('/tmp/a').returncode == 0

    def test_service_that_never_starts_is_given_up(self, guest, files, no_sleep):
        guest.session.waitFor.side_effect = ApiError('The guest execution service is not ready (yet)')
        assert 'not ready' in files.create_dir('/tmp/a').stderr
        assert sum(no_sleep) < 40

    def test_lasting_error_is_not_repeated(self, guest, files):
        guest.createSession.side_effect = ApiError('Out of memory')
        assert files.run_cmd('true').returncode == 1
        assert guest.createSession.call_count == 1


class TestCopy:
    @pytest.mark.parametrize('code', [0, 1])
    def test_file(self, guest, files, code):
        guest.session.fileCopyToGuest.return_value = MagicMock(completed=True, resultCode=code, errorInfo=None)
        assert files.copy_to(__file__, '/tmp/x').returncode == code
        assert guest.session.fileCopyToGuest.call_args.args[:2] == (os.path.abspath(__file__), '/tmp/x')
        assert guest.createSession.call_args.args[:2] == ('user', 'secret')
        guest.session.close.assert_called_once_with()

    @staticmethod
    def copied(copy: MagicMock) -> dict:
        return {call.args[0]: call.args[1] for call in copy.call_args_list}

    @pytest.mark.parametrize('remote_path', ['/tmp/new', '/tmp/new/'])
    def test_directory_to_the_guest(self, guest, files, tmp_path, remote_path):
        (tmp_path / 'sub' / 'empty').mkdir(parents=True)
        for name in ('a.txt', 'sub/b.txt'):
            (tmp_path / name).touch()
        assert files.copy_to(str(tmp_path), remote_path).returncode == 0
        assert {call.args[0] for call in guest.session.directoryCreate.call_args_list} == {
            remote_path, '/tmp/new/sub', '/tmp/new/sub/empty'
        }
        assert self.copied(guest.session.fileCopyToGuest) == {
            str(tmp_path / 'a.txt'): '/tmp/new/a.txt', str(tmp_path / 'sub' / 'b.txt'): '/tmp/new/sub/b.txt'
        }
        assert guest.createSession.call_count == 1

    def test_links_of_a_host_directory(self, guest, files, tmp_path):
        """VirtualBox itself leaves out the links to files and fails on the links to directories."""
        source, other = tmp_path / 'source', tmp_path / 'other'
        for directory in (source / 'sub', other):
            directory.mkdir(parents=True)
        (other / 'real.txt').touch()
        for name, target in {'one': other, 'two': other, 'sub/loop': source, 'sub/loop2': source / 'sub'}.items():
            link(source / name, target)
        assert files.copy_to(str(source), '/tmp/x').returncode == 0
        real = os.path.realpath(other / 'real.txt')
        assert sorted((call.args[1], os.path.realpath(call.args[0]))
                      for call in guest.session.fileCopyToGuest.call_args_list) == [
            ('/tmp/x/one/real.txt', real), ('/tmp/x/two/real.txt', real)
        ]

    @pytest.mark.parametrize('broken', [False, True])
    def test_link_to_a_file(self, guest, files, tmp_path, broken):
        source, target = tmp_path / 'source', tmp_path / 'real.txt'
        source.mkdir()
        target.touch()
        link(source / 'link', target)
        if broken:  # VirtualBox gets the missing path and refuses it
            target.unlink()
        files.copy_to(str(source), '/tmp/x')
        # the flag is for a link in the guest that is in the place of the file
        guest.session.fileCopyToGuest.assert_called_once_with(
            os.path.realpath(target), '/tmp/x/link', ['FileCopyFlag_FollowLinks']
        )

    @pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='there are no such files on Windows')
    def test_pipe_is_left_out(self, guest, files, tmp_path):
        os.mkfifo(tmp_path / 'pipe')
        assert files.copy_to(str(tmp_path), '/tmp/x').returncode == 0
        guest.session.fileCopyToGuest.assert_not_called()

    def test_failure_ends_the_copy_of_a_directory(self, guest, files, tmp_path):
        for name in ('sub/a', 'sub/b'):
            (tmp_path / name).parent.mkdir(exist_ok=True)
            (tmp_path / name).touch()
        guest.session.fileCopyToGuest.return_value = MagicMock(
            completed=True, resultCode=1, errorInfo=SimpleNamespace(text='No space left')
        )
        result = files.copy_to(str(tmp_path), '/tmp/x')
        assert result.returncode == 1 and 'No space left' in result.stderr
        assert guest.session.fileCopyToGuest.call_count == 1

    @pytest.mark.parametrize('remote_path', ['/tmp/x', '/tmp/x/'])
    def test_directory_from_the_guest(self, guest, files, tmp_path, remote_path):
        directories = {
            remote_path: guest_directory(
                ('.', 'Directory'), ('..', 'Directory'), ('a.txt', 'File'), ('c:', 'Symlink'), ('sub', 'Directory')
            ),
            # the old Guest Additions may report the end too early
            '/tmp/x/sub': guest_directory(('empty', 'Directory'), NO_MORE, ('b.txt', 'File'), NO_MORE, ('c', 'File')),
            '/tmp/x/sub/empty': guest_directory(('.', 'Directory'), ('..', 'Directory')),
        }
        directories['/tmp/x/sub'].close.side_effect = ApiError('Not supported')
        guest.session.directoryOpen.side_effect = lambda path, *options: options == ('', []) and directories[path]
        destination = tmp_path / 'new' / 'x'
        assert files.copy_from(remote_path, str(destination)).returncode == 0
        assert self.copied(guest.session.fileCopyFromGuest) == {
            '/tmp/x/a.txt': str(destination / 'a.txt'), '/tmp/x/sub/b.txt': str(destination / 'sub' / 'b.txt'),
            '/tmp/x/sub/c': str(destination / 'sub' / 'c')
        }
        assert (destination / 'sub' / 'empty').is_dir()
        for directory in directories.values():
            directory.close.assert_called_once_with()

    def test_guest_directory_that_cannot_be_read(self, guest, files, tmp_path):
        broken = guest_directory(('a', 'File'), ApiError('Access denied'))
        guest.session.directoryOpen.side_effect = [guest_directory(('sub', 'Directory')), broken]
        result = files.copy_from('/root', str(tmp_path))
        assert result.returncode == 1 and 'Access denied' in result.stderr
        guest.session.fileCopyFromGuest.assert_not_called()
        broken.close.assert_called_once_with()

    def test_guest_file_that_cannot_be_read(self, guest, files, tmp_path):
        guest.session.directoryOpen.return_value = guest_directory(('a', 'File'), ('b', 'File'))
        guest.session.fileCopyFromGuest.side_effect = ApiError('Access denied')
        result = files.copy_from('/tmp/x', str(tmp_path))
        assert result.returncode == 1 and 'Access denied' in result.stderr
        assert guest.session.fileCopyFromGuest.call_count == 1

    @pytest.mark.parametrize('trailing, target', [('new', '/tmp/new'), ('', '/tmp/link')])
    def test_host_file_that_is_a_link(self, guest, files, tmp_path, trailing, target):
        (tmp_path / 'real.txt').touch()
        link(tmp_path / 'link', tmp_path / 'real.txt')
        assert files.copy_to(str(tmp_path / 'link'), f'/tmp/{trailing}').returncode == 0
        assert guest.session.fileCopyToGuest.call_args.args[:2] == (os.path.realpath(tmp_path / 'real.txt'), target)

    @pytest.mark.parametrize('directory', [False, True])
    @pytest.mark.parametrize('size, copied, result', [
        (3, b'new', b'new'), (0, b'', b''), (3, b'new, longer than old', b'new, longer than old'),
        (3, b'new+', b'new'),  # a log that has grown after its size was read
    ])
    def test_longer_file_of_the_host_leaves_no_tail(
            self, guest, files, tmp_path, no_sleep, directory, size, copied, result
    ):
        """VirtualBox writes over the old file without cutting it."""
        (tmp_path / 'log').write_bytes(b'old content')

        def copy(_source, destination, _flags):
            with open(destination, 'r+b') as file:
                file.write(copied)
            return MagicMock(completed=True, resultCode=0)

        guest.session.directoryExists.return_value = directory
        guest.session.directoryOpen.return_value = guest_directory(('log', 'File'))
        # a failure that passes, then the size
        guest.session.fsObjQueryInfo.side_effect = [ApiError('VERR_TIMEOUT'), SimpleNamespace(objectSize=size)]
        guest.session.fileCopyFromGuest.side_effect = copy
        assert files.copy_from('/x', str(tmp_path if directory else tmp_path / 'log')).returncode == 0
        assert (tmp_path / 'log').read_bytes() == result

    def test_file_of_the_host_outlives_a_failure(self, guest, files, tmp_path):
        (tmp_path / 'log').write_bytes(b'old content')
        guest.session.directoryExists.return_value = False
        guest.session.fsObjQueryInfo.side_effect = ApiError('No such file')
        result = files.copy_from('/x', str(tmp_path / 'log'))
        assert result.returncode == 1 and 'No such file' in result.stderr
        assert (tmp_path / 'log').read_bytes() == b'old content'

    @pytest.mark.parametrize('failures, code', [(4, 0), (5, 1)])
    @pytest.mark.parametrize('operation, method', [
        (lambda files, path: files.copy_to(__file__, '/x'), 'fileCopyToGuest'),
        (lambda files, path: files.copy_from('/x', str(path / 'x')), 'fileCopyFromGuest'),
    ])
    def test_failure_that_may_pass_needs_no_new_login(
            self, guest, files, tmp_path, no_sleep, operation, method, failures, code
    ):
        guest.session.directoryExists.return_value = False
        failed = MagicMock(completed=True, resultCode=1, errorInfo=SimpleNamespace(text='VERR_TIMEOUT'))
        copy = getattr(guest.session, method)
        copy.side_effect = [ApiError('VERR_TIMEOUT'), *[failed] * (failures - 1), copy.return_value]
        assert operation(files, tmp_path).returncode == code
        assert (copy.call_count, guest.createSession.call_count) == (5, 1)
        assert no_sleep[:4] == [1, 2, 3, 3]

    @pytest.mark.parametrize('kind', ['File', 'Directory'])
    @pytest.mark.parametrize('name', [f'..{os.sep}evil', pytest.param(
        'C:evil', marks=pytest.mark.skipif(os.name != 'nt', reason='it is a usual name there')
    )])
    def test_guest_name_that_is_a_path_on_the_host(self, guest, files, tmp_path, name, kind):
        guest.session.directoryOpen.return_value = guest_directory((name, kind))
        result = files.copy_from('/tmp/x', str(tmp_path / 'x'))
        assert result.returncode == 1 and 'evil' in result.stderr
        assert os.listdir(tmp_path) == ['x']
        guest.session.fileCopyFromGuest.assert_not_called()

    def test_file_from_the_guest_into_a_missing_directory(self, guest, files, tmp_path):
        guest.session.directoryExists.return_value = False
        destination = tmp_path / 'a' / 'b'
        assert files.copy_from('/tmp/x', str(destination)).returncode == 0
        assert guest.session.fileCopyFromGuest.call_args.args[:2] == ('/tmp/x', str(destination))
        assert destination.parent.is_dir()

    def test_missing_guest_path_is_reported(self, guest, files, tmp_path):
        guest.session.directoryExists.side_effect = ApiError('No such file or directory')
        guest.session.fileCopyFromGuest.return_value = MagicMock(
            completed=True, resultCode=1, errorInfo=SimpleNamespace(text='No such file or directory "/tmp/x"')
        )
        result = files.copy_from('/tmp/x', str(tmp_path / 'x'))
        assert result.returncode == 1 and 'No such file or directory "/tmp/x"' in result.stderr

    def test_missing_host_path_needs_no_guest(self, guest, files, tmp_path):
        assert files.copy_to(str(tmp_path / 'nope'), '/tmp/x').returncode == 1
        guest.createSession.assert_not_called()


class TestCreateDir:
    @pytest.mark.parametrize('os_type, code, returncode, runs', [
        ('linux', 0, 0, 1), ('linux', 1, 1, 1), ('windows', 0, 1, 0)
    ])
    def test_shell_helps_out_on_linux(self, guest, files, os_type, code, returncode, runs):
        files.os_type = os_type
        guest.session.directoryCreate.side_effect = ApiError('Guest directory creation failed')
        guest.session.processCreate.return_value = process(exit_code=code)
        assert files.create_dir("/tmp/it's").returncode == returncode
        assert guest.session.processCreate.call_count == runs
        assert guest.createSession.call_count == 1
        if runs:
            assert guest.session.processCreate.call_args.args[1][-1] == '''mkdir -p -- '/tmp/it'"'"'s\''''


class TestRunCmd:
    def test_output_and_exit_code(self, guest, files, capsys):
        guest.session.processCreate.return_value = process('[bold]вывод :x:\n'.encode(), exit_code=3)
        result = files.run_cmd('ls', env={'A': '1'})
        assert (result.args, result.returncode, result.stdout, result.stderr) == ('ls', 3, '[bold]вывод :x:', '')
        assert '[bold]вывод :x:' in capsys.readouterr().out
        executable, arguments, _, environment, _, _ = guest.session.processCreate.call_args.args
        assert (executable, arguments) == ('/bin/bash', ['bash', '-l', '-c', 'ls'])
        assert {'A=1', 'HOME=/home/user'} <= set(environment)

    def test_home_of_root(self, guest):
        guest.session.processCreate.return_value = process()
        FileUtils('vm', 'root', 'secret', 'linux').run_cmd('ls')
        assert 'HOME=/root' in guest.session.processCreate.call_args.args[3]

    def test_late_answer_is_not_lost(self, guest, files):
        """The guest has already taken the data out of the pipe, nobody gets it again."""
        busy, chunks = process(), [b'', b'late']

        def read(handle, _size, timeout):
            if handle == 1 and chunks and chunks.pop() and timeout < 5000:
                raise ApiError('VERR_TIMEOUT')
            return b'late' if handle == 1 and len(chunks) == 1 else b''

        busy.read = read
        guest.session.processCreate.return_value = busy
        assert files.run_cmd('ls').stdout == 'late'

    def test_error_is_not_a_markup(self, manager, files, capsys):
        manager.getVirtualBox().findMachine.side_effect = ApiError('no [old] server')
        result = files.run_cmd('ls').stderr
        assert result.startswith('|ERROR| Unable to look for') and 'no [old] server' in result
        assert result in capsys.readouterr().out.replace('\n', ' ')

    @pytest.mark.parametrize('status_bar', [True, False])
    def test_output_the_console_cannot_show(self, guest, files, monkeypatch, status_bar):
        monkeypatch.setattr(sys, 'stdout', io.TextIOWrapper(io.BytesIO(), encoding='cp1251'))
        for output in ('✔ done [/x]', 'user:x:1000', 'plain'):
            guest.session.processCreate.return_value = process(output.encode())
            result = files.run_cmd("grep '[/a]' ✔", status_bar=status_bar)
            assert (result.returncode, result.stdout) == (0, output)
        assert 'nope :x:' in files.copy_to('nope :x:', '/tmp').stderr

    def test_character_cut_between_two_reads(self, guest, files):
        data = 'привет'.encode()
        guest.session.processCreate.return_value = process(data[:1], data[1:5], data[5:], b'\xd0')
        assert files.run_cmd('ls').stdout == 'привет\ufffd'

    def test_byte_order_mark_is_not_output(self, guest, files):
        guest.session.processCreate.return_value = process(b'\xef\xbb', b'\xbf7.1')
        assert files.run_cmd('ls').stdout == '7.1'

    @pytest.mark.parametrize('shell, executable, arguments', [
        (None, 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe', [
            'powershell.exe', '-InputFormat', 'none', '-Command',
            '[Console]::OutputEncoding = [Text.Encoding]::UTF8;', 'x'
        ]),
        ('cmd.exe', 'C:\\Windows\\System32\\cmd.exe', ['cmd.exe', '/q', '/s', '/c', '"x"']),
        ('/bin/sh -c', '/bin/sh', ['sh', '-c', 'x']),
    ])
    def test_shells(self, guest, files, shell, executable, arguments):
        files.os_type = 'Windows 10'
        assert files._get_run_cmd(shell, 'x') == (executable, arguments)

    def test_powershell_reads_the_given_input(self, guest, files):
        files.os_type = 'Windows 10'
        guest.session.processCreate.return_value = process()
        files.run_cmd('$input', stdin='text')
        arguments = guest.session.processCreate.call_args.args[1]
        assert '-InputFormat' not in arguments
        assert arguments[-2:] == ['[Console]::InputEncoding = [Text.Encoding]::UTF8;', '$input']

    @pytest.mark.parametrize('shell, unquoted', [('cmd', True), ('powershell', False), ('/bin/sh -c', False)])
    def test_quotes_reach_only_cmd_as_they_are(self, guest, files, shell, unquoted):
        files.os_type = 'Windows 10'
        guest.session.processCreate.return_value = process()
        files.run_cmd('"C:\\Program Files\\a.exe" "b c"', shell=shell)
        flags = guest.session.processCreate.call_args.args[4]
        assert ('ProcessCreateFlag_UnquotedArguments' in flags) is unquoted

    @pytest.mark.parametrize('command, first', [
        ('param([switch]$Apply) 1', True), ('# help\n<# more #>\n[CmdletBinding()]\nparam($a)', True),
        ('using namespace System.IO', True), ('begin { 1 } end { 2 }', True),
        ('[OutputType([string])]\nparam($a)', True), ('# param($a)\n1', False),
        ('<# a #>\n' * 40 + '1\nfunction f {\n<# b #>\nparam($a) }', False),
        ('[Console]::Out', False), ('& { param($a) $a } 1', False), ('$param = 1', False),
    ])
    def test_powershell_statement_that_has_to_stay_first(self, files, command, first):
        files.os_type = 'Windows 10'
        arguments = files._get_run_cmd(None, command)[1]
        assert (arguments[-2] == '-Command') is first and arguments[-1] == command

    @pytest.mark.parametrize('status, code', [('Started', 1), ('TerminatedNormally', 0)])
    def test_input_the_guest_does_not_take(self, guest, files, status, code):
        """The rest of it is lost together with its end, so the command would never finish."""
        cat = process()
        cat.status, cat.write.side_effect = f'ProcessStatus_{status}', [65536]
        cat.waitFor.side_effect = [None] * 5  # a broken check has to fail here instead of waiting forever
        guest.session.processCreate.return_value = cat
        result = files.run_cmd('cat', stdin='x' * 70000)
        assert result.returncode == code and ('65536 of 70001 bytes' in result.stderr) == bool(code)

    def test_command_that_is_still_running(self, guest, files):
        """Silence of the guest is not the end of the command."""
        running = process('early '.encode(), exit_code=0)
        running.status = 'ProcessStatus_Started'
        chunks = [b'', b'late\n']

        def wait(flag, _timeout):
            if flag == 'ProcessWaitForFlag_Terminate':
                running.read = lambda handle, _size, _wait: chunks.pop() if handle == 1 and chunks else b''
                running.status = 'ProcessStatus_TerminatedNormally'

        running.waitFor.side_effect = wait
        guest.session.processCreate.return_value = running
        assert files.run_cmd('make').stdout == 'early late'

    def test_errors_are_kept_apart_from_the_output(self, guest, files, capsys):
        chunks = {1: [b'out'], 2: [b'err']}
        failed = process(exit_code=0)
        failed.status = 'ProcessStatus_TerminatedAbnormally'
        failed.read = lambda handle, _size, _timeout: chunks[handle].pop() if chunks[handle] else b''
        guest.session.processCreate.return_value = failed
        result = files.run_cmd('ls', stdout=False)
        # a killed process has no exit code of its own, and 0 would look like a success
        assert (result.returncode, result.stdout, result.stderr) == (1, 'out', 'err')
        printed = capsys.readouterr().out
        assert 'err' in printed and 'out' not in printed

    def test_closed_stream_has_no_output(self, guest, files):
        closed = process()
        closed.read = MagicMock(side_effect=ApiError('VERR_BROKEN_PIPE'))
        guest.session.processCreate.return_value = closed
        assert files.run_cmd('true').returncode == 0

    def test_status_bar_shows_the_last_lines(self, guest, files, monkeypatch):
        shown = MagicMock()
        monkeypatch.setattr(sys.modules[FileUtils.__module__], 'Console', shown)
        guest.session.processCreate.return_value = process(b'1\r\n2\n3\n4', b'5\n')
        assert files.run_cmd('ls', status_bar=True, max_stdout_lines=2).returncode == 0
        updates = shown.return_value.status.return_value.__enter__.return_value.update.call_args_list
        assert [str(update.args[0]) for update in updates] == ['3\n4', '3\n45']

    @pytest.mark.parametrize('username, text', [('user', b'old\nnew\nnew\n'), ('root', b'new\nnew\n')])
    def test_password_goes_through_the_standard_input(self, guest, capsys, username, text):
        guest.session.processCreate.return_value = passwd = process()
        VirtualMachine('vm').change_guest_password('new', username=username, password='old')
        assert guest.session.processCreate.call_args.args[1][-1] == 'passwd'
        assert passwd.write.call_args.args[:3] == (0, 'ProcessInputFlag_EndOfFile', text)
        assert 'is changed' in capsys.readouterr().out

        guest.session.processCreate.return_value = process(exit_code=10)
        VirtualMachine('vm').change_guest_password('new', username='user', password='old')
        assert 'Unable to change' in capsys.readouterr().out

    def test_machine_that_is_off(self, manager, files):
        manager.getVirtualBox().findMachine.return_value.state = 1
        assert 'is not running' in files.run_cmd('true').stderr
