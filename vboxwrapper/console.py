# -*- coding: utf-8 -*-
"""Console shared by the whole package."""
from rich.console import Console

# Names and paths may hold ':x:', which is not a code of an emoji there.
console = Console(emoji=False)
