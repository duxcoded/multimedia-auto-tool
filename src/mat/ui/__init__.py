"""Qt widgets layer. Talks to ``mat.core`` through signals/slots only.

Importing this package registers the ``mat:`` QDir search prefix so the stylesheets can
reference image assets (``url(mat:qss_check.svg)``) both from source and from the
PyInstaller bundle.
"""

from PySide6.QtCore import QDir

from mat.core import paths

QDir.addSearchPath("mat", str(paths.resource("icons")))
