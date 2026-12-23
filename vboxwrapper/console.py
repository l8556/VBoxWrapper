# -*- coding: utf-8 -*-
"""Console shared by the whole package."""
import re

from rich.console import Console
from rich.markup import escape
from rich.text import Text


class _Console(Console):
    """
    Console that takes for markup only the tags the messages of this package are written with.
    Any other bracket belongs to a name, a path or an error: '[/tmp]' would raise and '[old]' would be lost.
    """

    _TAGS = re.compile(r'\\(\[(?:/|red|green|yellow|cyan)])')

    def render_str(self, text: str, *, markup: bool | None = None, **options) -> Text:
        if markup is not False:
            # escape() doubles a backslash at the very end, as if a tag followed it
            text = self._TAGS.sub(r'\1', escape(f'{text} ')[:-1])
        return super().render_str(text, markup=markup, **options)


# Names and paths may hold ':x:', which is not a code of an emoji there.
console = _Console(emoji=False)
