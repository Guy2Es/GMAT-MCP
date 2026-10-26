# load_gmat.example.py
"""
Template of the local GMAT API loader. Copy it to load_gmat.py (git-ignored):

    copy load_gmat.example.py load_gmat.py

The GMAT install folder is read from the GMAT_INSTALL environment variable
(default below). The folder must contain bin/api_startup_file.txt, generated
once with GMAT's api/BuildApiStartupFile.py.

Errors are raised (and never printed to stdout): the MCP server talks
JSON-RPC over stdout, so any stray print would corrupt the protocol.
"""
import os
import sys

GMAT_INSTALL = os.environ.get("GMAT_INSTALL", "C:/GMAT")
GMAT_BIN = os.path.join(GMAT_INSTALL, "bin")
STARTUP_FILE = os.path.join(GMAT_BIN, "api_startup_file.txt")

if not os.path.exists(STARTUP_FILE):
    raise ImportError(
        f"GMAT API startup file not found: {STARTUP_FILE}. Set GMAT_INSTALL to "
        f"your GMAT folder and run <GMAT>/api/BuildApiStartupFile.py once."
    )

sys.path.insert(1, GMAT_BIN)

import gmatpy as gmat  # noqa: E402

gmat.Setup(STARTUP_FILE)
