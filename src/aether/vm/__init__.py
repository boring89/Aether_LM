"""A real virtual machine as Aether's closed world (M8 VM)."""

from .machine import VirtualMachine, VMError, build_host, clone, vm_dir
from .driver import VMDriver
from .component import VMComponent
