# -*- coding: utf-8 -*-

class VboxException(Exception):
    """VirtualBox or its API has refused an operation."""


class VirtualMachinException(VboxException):
    """An operation on a virtual machine has failed."""
