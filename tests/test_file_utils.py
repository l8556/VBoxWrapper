# -*- coding: utf-8 -*-
import io
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from conftest import ApiError
from vboxwrapper import FileUtils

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
        read=lambda handle, _size, _timeout: chunks[handle].pop() if chunks[handle] else b''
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

    @pytest.mark.parametrize('shell, executable, arguments', [
        (None, 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe', ['powershell.exe', '-Command', 'x']),
        ('cmd.exe', 'C:\\Windows\\System32\\cmd.exe', ['cmd.exe', '/q', '/c', 'x']),
        ('/bin/sh -c', '/bin/sh', ['sh', '-c', 'x']),
    ])
    def test_shells(self, guest, files, shell, executable, arguments):
        files.os_type = 'Windows 10'
        assert files._get_run_cmd(shell, 'x') == (executable, arguments)

    def test_machine_that_is_off(self, manager, files):
        manager.getVirtualBox().findMachine.return_value.state = 1
        assert 'is not running' in files.run_cmd('true').stderr
