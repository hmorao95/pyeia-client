"""
This module runs the command-line interface as ``python -m eia_api``.

The ``pyeia-client`` console script runs the same :func:`eia_api.cli.cli`.
"""

from eia_api.cli import cli  # For the console script run by ``python -m``

if __name__ == "__main__":
    cli()
