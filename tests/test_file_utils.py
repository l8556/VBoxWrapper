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
    for name in ('fileCopyToGuest', 'fileCopyFromGuest', 'directoryCopyToGuest', 'directoryCopyFromGuest'):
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

    @pytest.mark.parametrize('remote_path', ['/tmp/new/dir', '/tmp/new/dir/'])
    def test_directory_goes_into_the_existing_one(self, guest, files, tmp_path, remote_path):
        assert files.copy_to(str(tmp_path), remote_path).returncode == 0
        assert guest.session.directoryCreate.call_args.args[0] == remote_path
        source, destination, flags = guest.session.directoryCopyToGuest.call_args.args
        # without the separator the directory itself is put into a destination that ends with one
        assert (source, destination) == (f'{tmp_path}{os.sep}', remote_path)
        assert {'DirectoryCopyFlag_CopyIntoExisting', 'DirectoryCopyFlag_Recursive'} <= set(flags)

    @pytest.mark.parametrize('is_directory', [True, False])
    def test_missing_host_directories_are_created(self, guest, files, tmp_path, is_directory):
        guest.session.directoryExists.return_value = is_directory
        destination = tmp_path / 'a' / 'b'
        assert files.copy_from('/tmp/x', str(destination)).returncode == 0
        copy = guest.session.directoryCopyFromGuest if is_directory else guest.session.fileCopyFromGuest
        assert copy.call_args.args[:2] == ('/tmp/x/' if is_directory else '/tmp/x', str(destination))
        assert (destination if is_directory else destination.parent).is_dir()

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
        guest.session.processCreate.return_value = process('[bold]вывод\n'.encode(), exit_code=3)
        result = files.run_cmd('ls', env={'A': '1'})
        assert (result.args, result.returncode, result.stdout, result.stderr) == ('ls', 3, '[bold]вывод', '')
        assert '[bold]вывод' in capsys.readouterr().out
        executable, arguments, _, environment, _, _ = guest.session.processCreate.call_args.args
        assert (executable, arguments) == ('/bin/bash', ['bash', '-l', '-c', 'ls'])
        assert {'A=1', 'HOME=/home/user'} <= set(environment)

    @pytest.mark.parametrize('status_bar', [True, False])
    def test_output_the_console_cannot_show(self, guest, files, monkeypatch, status_bar):
        monkeypatch.setattr(sys, 'stdout', io.TextIOWrapper(io.BytesIO(), encoding='cp1251'))
        for output in ('✔ done [/x]', 'plain'):
            guest.session.processCreate.return_value = process(output.encode())
            result = files.run_cmd("grep '[/a]' ✔", status_bar=status_bar)
            assert (result.returncode, result.stdout) == (0, output)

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
        ('cmd.exe', 'C:\\Windows\\System32\\cmd.exe', ['cmd.exe', '/q', '/c', 'x']),
        ('/bin/sh -c', '/bin/sh', ['sh', '-c', 'x']),
    ])
    def test_shells(self, guest, files, shell, executable, arguments):
        files.os_type = 'Windows 10'
        assert files._get_run_cmd(shell, 'x') == (executable, arguments)

    def test_powershell_reads_the_given_input(self, guest, files):
        files.os_type = 'Windows 10'
        guest.session.processCreate.return_value = process()
        files.run_cmd('$input', stdin='text')
        assert '-InputFormat' not in guest.session.processCreate.call_args.args[1]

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

    def test_password_goes_through_the_standard_input(self, guest, capsys):
        guest.session.processCreate.return_value = passwd = process()
        VirtualMachine('vm').change_guest_password('new', username='user', password='old')
        assert guest.session.processCreate.call_args.args[1][-1] == 'passwd user'
        assert passwd.write.call_args.args[:3] == (0, 'ProcessInputFlag_EndOfFile', b'old\nnew\nnew\n')
        assert 'is changed' in capsys.readouterr().out

        guest.session.processCreate.return_value = process(exit_code=10)
        VirtualMachine('vm').change_guest_password('new', username='user', password='old')
        assert 'Unable to change' in capsys.readouterr().out

    def test_machine_that_is_off(self, manager, files):
        manager.getVirtualBox().findMachine.return_value.state = 1
        assert 'is not running' in files.run_cmd('true').stderr
