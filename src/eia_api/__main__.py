"""
Run the command-line interface as ``python -m eia_api``.

The ``pyeia-client`` console script runs the same :func:`eia_api.cli.cli`.
"""

from eia_api.cli import cli

if __name__ == "__main__":
    cli()
