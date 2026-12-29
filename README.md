# VBoxWrapper

[![Python Version](https://img.shields.io/badge/python-3.12%2B-blue)](https://www.python.org/)

VBoxWrapper is a Python library that provides a high-level,
object-oriented interface for managing Oracle VirtualBox virtual machines.
It simplifies common VM management tasks such as starting, stopping,
snapshot management, and network configuration through an intuitive Python API.

## Features

- **VM Management**: Start, stop, configure, register and move virtual machines
- **Snapshot Management**: Create, restore, and manage VM snapshots
- **Network Configuration**: Configure VM network settings programmatically
- **Guest Operations**: Run commands and copy files inside the guest
- **Group Operations**: Manage VMs in groups for batch operations

## Installation

VBoxWrapper requires Python 3.12 or higher and VirtualBox 7.2 or newer to be
installed on your system.

The library works only through the Python API that comes with VirtualBox, it
never runs `VBoxManage`, so the `vboxapi` bindings have to be available to
drive machines. They are not published on
PyPI and are built from the SDK of the local VirtualBox installation, which is
why they live in the optional `api` extra: the package itself can be imported
without VirtualBox, and every call reaching the API fails with a readable error
when the bindings are missing.

### Using pip

```bash
pip install "vboxapi @ git+https://github.com/l8556/VBoxWrapper.git#subdirectory=vendor/vboxapi"
pip install git+https://github.com/l8556/VBoxWrapper.git
```

### From source

```bash
git clone https://github.com/l8556/VBoxWrapper.git
cd VBoxWrapper
pip install ./vendor/vboxapi .
```

### Development environment with uv

```bash
uv sync --extra api
```

The `api` extra builds and installs `vboxapi`, the VirtualBox Python bindings.
`vendor/vboxapi` builds them from the SDK of the VirtualBox installation
found on the machine (or the one pointed to by `VBOX_MSI_INSTALL_PATH`
or `VBOX_INSTALL_PATH`), so a plain `uv sync` is enough on a machine without
VirtualBox.

The bindings are a copy of the SDK, so they have to be rebuilt after every
upgrade of VirtualBox; a `RuntimeWarning` at the first call tells that they are
outdated. In a checkout of this repository `uv sync --extra api` rebuilds them
on its own when VirtualBox is in its default directory. To ask for it:

```bash
uv sync --extra api --reinstall-package vboxapi
```

In a project that installs this package from git, uv keeps the built bindings
in its cache, so they have to be removed from there first:

```bash
uv cache clean vboxapi
uv sync --reinstall-package vboxapi
```

With pip:

```bash
pip install --force-reinstall --no-deps "vboxapi @ git+https://github.com/l8556/VBoxWrapper.git#subdirectory=vendor/vboxapi"
```

## Quick Start

```python
from vboxwrapper import VirtualMachine, Vbox

# Create a Vbox instance
vbox = Vbox()

# List all VMs
vms = vbox.vm_list()
print("Available VMs:", vms)

# Get a VM instance
vm = VirtualMachine("your-vm-name")

# Take a snapshot
vm.snapshot.take("before-update")

# Configure network, the VM has to be powered off
vm.network.set_adapter(
    turn=True,
    adapter_number=1,
    connect_type='bridged',
    adapter_name="MyNetwork"
)

# Start the VM
vm.run()
# ... perform some operations ...

# Power off the VM and revert to the snapshot
vm.stop()
vm.snapshot.restore("before-update")
```

## Architecture

- `api.VboxApi`: the only module that uses the bindings. It owns the
  connection, the threads, the machine locks, the waiting for operations and
  the translation of the errors.
- `Vbox`: the list of machines and groups.
- `VirtualMachine`: power, settings, registration and location of one machine.
- `VirtualMachine.snapshot`, `.network`, `.usb` and `.storage`: parts of
  a machine. They and `VirtualMachine` share the base class `MachinePart`.
- `VirtualMachine.info`: reads the state and the settings of a machine.
- `info.vm_config`: reads and edits the `.vbox` file of a machine VirtualBox
  does not have loaded.
- `FileUtils`: commands and files inside the guest.

An operation on a machine refused by VirtualBox raises
`VirtualMachinException`. It is a kind of `VboxException`, which is raised when
VirtualBox itself does not answer or its bindings are missing.
The message holds the text VirtualBox gives. `FileUtils` does not raise: it
returns a `CompletedProcess` with the return code and the text in `stderr`.

## Running machines in parallel

Several machines can be driven at the same time, one thread per machine.
VirtualBox keeps a single API connection for the whole process and every
thread has to attach itself to it, which `vboxwrapper` does on first use.
Two rules apply:

- initialize the API in the main thread with `VboxApi.manager()` before the
  workers start, the connection breaks when the thread that opened it ends;
- let every worker release its attachment through `VboxApi.thread_context()`
  (or `VboxApi.deinit_thread()`) and give it a machine of its own, as a
  machine accepts only one session at a time.

With separate processes, e.g. a `ProcessPoolExecutor`, neither of them is
needed, as every process gets a connection of its own. A forked process cannot
get one: on Linux with Python older than 3.14 give the executor
`mp_context=multiprocessing.get_context('spawn')`.

```python
from concurrent.futures import ThreadPoolExecutor

from vboxwrapper import VirtualMachine, VboxApi

VboxApi.manager()


def run_tests(vm_name: str) -> None:
    with VboxApi.thread_context():
        vm = VirtualMachine(vm_name)
        vm.run(headless=True)
        vm.wait_logged_user()
        # ... run the tests ...
        vm.shutdown()


with ThreadPoolExecutor(max_workers=3) as pool:
    # reading the results raises the errors of the workers
    list(pool.map(run_tests, ['Ubuntu22', 'Debian11', 'Fedora39']))
```

## Documentation

### Vbox Class

The `Vbox` class provides methods to interact with the VirtualBox environment:

- `vm_list(group_name=None)`: List all VMs, optionally filtered by group
- `check_vm_names(vm_names)`: Verify if VMs exist
- `get_vm_names(group_name=None)`: Get names of all VMs
- `get_vm_uuids(group_name=None)`: Get UUIDs of all VMs
- `get_group_list()`: Get names of all groups
- `is_vm_registered(vm_name_or_uuid)`: Check if a VM is registered

### VirtualMachine Class

The `VirtualMachine` class represents a single VM and provides methods
to control it:

#### Basic Operations

- `run()`: Start the VM
- `shutdown()`: Send ACPI power button event to shutdown the VM
- `stop()`: Force power off the VM
- `wait_until_shutdown(timeout=120)`: Wait until the VM is off and unlocked.
- `wait_logged_user(timeout=300)`: Wait until a user is logged in.
- `register(vbox_file_path)`: Register the VM from its `.vbox` file.
- `move_to(dir)`: Move the powered off VM to another existing directory.
- `speculative_execution_control(turn_on: bool = True)`: Enable or disable
  the protection of the guest against Spectre and Meltdown.
- `audio(turn: bool)`: Enable or disable audio interface.
- `nested_virtualization(turn: bool)`: Enable or disable nested virtualization.
- `set_cpus(num: int)`: Set the number of CPU cores.
- `set_memory(num: int)`: Set the amount of memory.
- `get_logged_user()`: Get the logged-in user.
- `change_guest_password(new_password, username, password)`: Change the
  password of a user of a Linux guest.
- `power_status()`: Check the power status of the virtual machine.
- `get_os_type()`: Retrieve the operating system type of the virtual machine.
- `get_info(machine_readable=False)`: Get the guest properties as text, or the
  settings under the names of `VBoxManage showvminfo --machinereadable`, the few
  left out are listed in `info/parameters.py`.
- `get_parameter(name)`: Get one property or setting, e.g. `VMState`,
  `CfgFile` or `bridgeadapter1`.

#### Snapshot Management

- `snapshot.take(name)`: Create a new snapshot
- `snapshot.restore(name=None)`: Restore a snapshot, the current one without
  a name
- `snapshot.delete(name)`: Delete a snapshot
- `snapshot.list()`: List all snapshots
- `snapshot.rename(old_name: str, new_name: str)`: Rename a snapshot.
- `snapshot.get_current_snapshot_info()`, `snapshot.get_snapshots_info()`: Get
  the UUID, the name, the time and the description.

Every method takes the UUID of a snapshot as well as its name. Of the snapshots
with the same name VirtualBox takes the first in the list, usually the oldest.

#### Network Configuration

- `network.set_adapter(turn: bool = True, adapter_number: int | str = 1,
  connect_type: str = 'nat', adapter_name: str = None)`: Set network
  adapter settings.
- `network.get_bridged_interfaces()`: Retrieve and parse a list of
  bridged network interfaces from VirtualBox.
- `network.adapter_list()`: List bridged network interfaces.
- `network.get_ip()`: Get the IP address of the network adapter.
- `network.wait_up(timeout=300)`: Wait until the guest has an IP address.

### FileUtils Class

Works inside a running guest with the Guest Additions installed:

```python
from vboxwrapper import FileUtils

files = FileUtils("my-vm", username="user", password="password")
files.create_dir("/home/user/data")
files.copy_to("C:/data", "/home/user/data")
files.copy_from("/home/user/data/report.txt", "C:/reports/report.txt")

result = files.run_cmd("ls -la /home/user/data")
print(result.returncode, result.stdout, result.stderr)
```

A directory is copied with its contents into the given one, which is created
when it is missing. Symbolic links inside a host directory are replaced by the
files and directories they lead to (a broken one is an error), those inside a
guest directory are skipped.

## Examples

### List all VMs in a specific group

```python
from vboxwrapper import Vbox

vbox = Vbox()
group_vms = vbox.vm_list("development")
print(f"Development VMs: {group_vms}")
```

### Take and manage snapshots

```python
from vboxwrapper import VirtualMachine

vm = VirtualMachine("my-vm")

# Take a snapshot
vm.snapshot.take("Fresh OS installation")

# List snapshots
snapshots = vm.snapshot.list()
print(f"Available snapshots: {snapshots}")

# Restore snapshot
vm.snapshot.restore("Fresh OS installation")
```

### Configure network settings

```python
from vboxwrapper import VirtualMachine

vm = VirtualMachine("my-vm")

# Connect the first adapter to an interface of the host
vm.network.set_adapter(
    turn=True,
    adapter_number=1,
    connect_type='bridged',
    adapter_name="MyNetwork"
)
```

## Tests

The tests replace the bindings with a fake, so VirtualBox is not needed:

```bash
uv run pytest
```
