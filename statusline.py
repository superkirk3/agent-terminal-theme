#!/usr/bin/env python3
"""Status line entry point.

Python never caches bytecode for the script it is started with, so the renderer
lives in statusline_core and only this small file is recompiled on each refresh.
"""
import sys

import statusline_core

if __name__ == "__main__":
    statusline_core.main()
else:
    # `import statusline` keeps returning the full renderer module.
    sys.modules[__name__] = statusline_core
