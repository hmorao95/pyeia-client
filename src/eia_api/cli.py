"""
This module provides the command-line interface: the ``pyeia-client`` console script and ``python -m eia_api``.

A small :class:`_Cli` facade over :class:`~eia_api.client.EIA` that
`python-fire <https://github.com/google/python-fire>`_ turns into subcommands.
:func:`cli` is the console-script entry point: it sets UTF-8 on redirected
output and runs :func:`main`.

Command line:
    pyeia-client browse electricity
    pyeia-client facets electricity/retail-sales
    pyeia-client to-csv price.csv --route electricity/retail-sales --data price
"""

from __future__ import annotations  # For postponed evaluation of annotations

import io  # For rewrapping redirected output as UTF-8
import sys  # For the command-line arguments and the standard streams

import requests  # For catching request errors to report them cleanly
from wrapkit.cli import (  # Shared python-fire helpers.
    as_text,  # For the parser that keeps arguments as text
    bind_bool_flags,  # For pinning bare boolean flags to True
    literal_keeping_codes,  # For parsing facets while keeping leading zeros
    resolve_out,  # For routing bare output filenames into outputs/
    run,  # For running Fire with clean error reporting
    set_parse_fns,  # For attaching the facet parsers to the commands
)
from wrapkit.log import (  # Shared logging and key redaction.
    configure_logging,  # For the CLI's console and log-file handlers
)

from eia_api.client import _MAX_LENGTH, EIA, _log  # For the page size, client, logger

# Marks the handlers the CLI installs, so reconfiguring replaces them instead of
# stacking duplicates.
_CLI_HANDLER_FLAG = "_eia_api_cli_handler"


# ---------------------------------------------------------------------- #
# CLI
# ---------------------------------------------------------------------- #
def _configure_logging(level: str = "WARNING", log_file: str | None = None) -> None:
    """
    This function attaches the CLI's console (and optional file) handlers to the package logger.

    Only the command line calls this; the library itself never configures
    logging. The console handler writes colored records to stderr, so stdout
    keeps only the command's output; the file handler, when requested, appends
    every record down to DEBUG as plain text. Calling it again replaces the
    handlers it added earlier rather than stacking duplicates.

    Args:
        level (str): Console threshold, one of ``DEBUG``, ``INFO``, ``WARNING``
            or ``ERROR`` (case-insensitive).
        log_file (str | None): Path of a log file to append to, or ``None`` for
            console logging only.
    """
    configure_logging(_log, level, log_file, flag=_CLI_HANDLER_FLAG)


# Fire parses number-like arguments (``--start 2024`` arrives as an int); the
# CLI passes period bounds through as text.
_as_text = as_text


class _Cli:
    """
    This class is the command-line facade over :class:`EIA`.

    `python-fire <https://github.com/google/python-fire>`_ turns each method here
    into a subcommand and each parameter into a flag, so the CLI mirrors the
    library without any hand-written argument parsing. The methods deliberately
    return display-ready text (a formatted table or a status line) rather than
    raw DataFrames, because Fire would otherwise introspect a returned DataFrame
    and print its attributes instead of the data.

    The constructor's parameters become global flags, accepted with any
    command: ``--log-level`` and ``--log-file``.
    """

    def __init__(
        self,
        log_level: str = "WARNING",
        log_file: str | None = None,
    ) -> None:
        """
        This method sets up CLI logging and a default :class:`EIA` client.

        Tests replace the ``_eia`` attribute with a network-mocked client.

        Args:
            log_level (str): Console log threshold: ``DEBUG``, ``INFO``,
                ``WARNING`` (default, quiet) or ``ERROR``. Log lines go to
                stderr, so command output on stdout stays clean.
            log_file (str | None): Append a full DEBUG log with timestamps to
                this file. A bare filename is written into ``outputs/``.
        """
        _configure_logging(log_level, self._resolve_out(log_file) if log_file else None)
        self._eia = EIA()

    def browse(self, route: str = "") -> str:
        """
        This method lists the child routes beneath a route as a printable table.

        Args:
            route (str): Route path to list beneath (``""`` for the top level).

        Returns:
            str: The child routes rendered as text.
        """
        return self._eia.browse(route).to_string(index=False)

    def frequencies(self, route: str) -> str:
        """
        This method prints the frequencies a dataset supports.

        Args:
            route (str): Dataset route path.

        Returns:
            str: The frequencies rendered as text.
        """
        return self._eia.frequencies(route).to_string(index=False)

    def facets(self, route: str) -> str:
        """
        This method prints the facets (filtering dimensions) a dataset exposes.

        Args:
            route (str): Dataset route path.

        Returns:
            str: The facets rendered as text.
        """
        return self._eia.facets(route).to_string(index=False)

    def data_columns(self, route: str) -> str:
        """
        This method prints the value columns a dataset offers for ``--data``.

        Args:
            route (str): Dataset route path.

        Returns:
            str: The value columns rendered as text.
        """
        return self._eia.data_columns(route).to_string(index=False)

    def facet_values(self, route: str, facet_id: str) -> str:
        """
        This method prints the allowed values of a single facet.

        Args:
            route (str): Dataset route path.
            facet_id (str): The facet whose values to enumerate.

        Returns:
            str: The facet values rendered as text.
        """
        return self._eia.facet_values(route, facet_id).to_string(index=False)

    @staticmethod
    def _resolve_out(path: str) -> str:
        """
        This method routes a bare filename into the ``outputs/`` folder.

        Args:
            path (str): The user-supplied destination path.

        Returns:
            str: ``outputs/<name>`` for a bare name (the folder is created),
            otherwise ``path`` unchanged.
        """
        return resolve_out(path)

    def get_data(
        self,
        route: str,
        data: str | list[str] | None = None,
        facets: dict[str, str | list[str]] | None = None,
        frequency: str | None = None,
        start: str | None = None,
        end: str | None = None,
        offset: int = 0,
        length: int = _MAX_LENGTH,
        max_rows: int | None = None,
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        This method fetches data and either prints it or writes it to ``out``.

        Args:
            route (str): Dataset route path.
            data (str | list[str] | None): Value column(s), separated by
                commas; omit for all.
            facets (dict[str, str | list[str]] | None): Facet filters, e.g.
                ``'{"stateid": "CO"}'`` on the command line.
            frequency (str | None): Requested periodicity.
            start (str | None): Inclusive lower period bound.
            end (str | None): Inclusive upper period bound.
            offset (int): Starting row offset.
            length (int): Page size per request (capped at 5000).
            max_rows (int | None): Stop after this many rows.
            out (str | None): If given, write to this path instead of printing.
                The extension selects the format: ``.xlsx`` Excel,
                ``.parquet`` Parquet, ``.json`` JSON, anything else CSV (the
                old ``.xls`` format is refused).
            tidy (bool): Write/print the tidy long shape (``date``, dimensions,
                ``variable``, ``value``, ``unit``) instead of the default one.

        Returns:
            str: The rendered table, or a status line when ``out`` is used.
        """
        if out is None:
            frame = self._eia.get_data(
                route,
                data=data,
                facets=facets,
                frequency=frequency,
                start=_as_text(start),
                end=_as_text(end),
                offset=offset,
                length=length,
                max_rows=max_rows,
                tidy=tidy,
            )
            return frame.to_string(index=False)
        out = self._resolve_out(out)
        low = out.lower()
        # Route by extension so the on-disk format matches the chosen suffix.
        if low.endswith((".xlsx", ".xls")):
            writer = self._eia.to_excel
        elif low.endswith(".parquet"):
            writer = self._eia.to_parquet
        elif low.endswith(".json"):
            writer = self._eia.to_json
        else:
            writer = self._eia.to_csv
        writer(
            out,
            route=route,
            data=data,
            facets=facets,
            frequency=frequency,
            start=_as_text(start),
            end=_as_text(end),
            offset=offset,
            length=length,
            max_rows=max_rows,
            tidy=tidy,
        )
        return f"Wrote {out}"

    def to_csv(
        self,
        path: str,
        route: str,
        data: str | list[str] | None = None,
        facets: dict[str, str | list[str]] | None = None,
        frequency: str | None = None,
        start: str | None = None,
        end: str | None = None,
        max_rows: int | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        This method writes data to a CSV file and reports where it went.

        Args:
            path (str): Destination CSV path.
            route (str): Dataset route path.
            data (str | list[str] | None): Value column(s), separated by
                commas; omit for all.
            facets (dict[str, str | list[str]] | None): Facet filters.
            frequency (str | None): Requested periodicity.
            start (str | None): Inclusive lower period bound.
            end (str | None): Inclusive upper period bound.
            max_rows (int | None): Stop after this many rows.
            tidy (bool): Write/print the tidy long shape (``date``, dimensions,
                ``variable``, ``value``, ``unit``) instead of the default one.

        Returns:
            str: A status line naming the file written.
        """
        path = self._resolve_out(path)
        self._eia.to_csv(
            path,
            route=route,
            data=data,
            facets=facets,
            frequency=frequency,
            start=_as_text(start),
            end=_as_text(end),
            max_rows=max_rows,
            tidy=tidy,
        )
        return f"Wrote {path}"

    def to_excel(
        self,
        path: str,
        route: str,
        data: str | list[str] | None = None,
        facets: dict[str, str | list[str]] | None = None,
        frequency: str | None = None,
        start: str | None = None,
        end: str | None = None,
        max_rows: int | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        This method writes data to an Excel (.xlsx) workbook and reports where it went.

        Args:
            path (str): Destination ``.xlsx`` path.
            route (str): Dataset route path.
            data (str | list[str] | None): Value column(s), separated by
                commas; omit for all.
            facets (dict[str, str | list[str]] | None): Facet filters.
            frequency (str | None): Requested periodicity.
            start (str | None): Inclusive lower period bound.
            end (str | None): Inclusive upper period bound.
            max_rows (int | None): Stop after this many rows.
            tidy (bool): Write/print the tidy long shape (``date``, dimensions,
                ``variable``, ``value``, ``unit``) instead of the default one.

        Returns:
            str: A status line naming the file written.
        """
        path = self._resolve_out(path)
        self._eia.to_excel(
            path,
            route=route,
            data=data,
            facets=facets,
            frequency=frequency,
            start=_as_text(start),
            end=_as_text(end),
            max_rows=max_rows,
            tidy=tidy,
        )
        return f"Wrote {path}"

    def to_parquet(
        self,
        path: str,
        route: str,
        data: str | list[str] | None = None,
        facets: dict[str, str | list[str]] | None = None,
        frequency: str | None = None,
        start: str | None = None,
        end: str | None = None,
        max_rows: int | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        This method writes data to a Parquet file and reports where it went.

        Args:
            path (str): Destination ``.parquet`` path.
            route (str): Dataset route path.
            data (str | list[str] | None): Value column(s), separated by
                commas; omit for all.
            facets (dict[str, str | list[str]] | None): Facet filters.
            frequency (str | None): Requested periodicity.
            start (str | None): Inclusive lower period bound.
            end (str | None): Inclusive upper period bound.
            max_rows (int | None): Stop after this many rows.
            tidy (bool): Write/print the tidy long shape (``date``, dimensions,
                ``variable``, ``value``, ``unit``) instead of the default one.

        Returns:
            str: A status line naming the file written.
        """
        path = self._resolve_out(path)
        self._eia.to_parquet(
            path,
            route=route,
            data=data,
            facets=facets,
            frequency=frequency,
            start=_as_text(start),
            end=_as_text(end),
            max_rows=max_rows,
            tidy=tidy,
        )
        return f"Wrote {path}"

    def to_json(
        self,
        path: str,
        route: str,
        data: str | list[str] | None = None,
        facets: dict[str, str | list[str]] | None = None,
        frequency: str | None = None,
        start: str | None = None,
        end: str | None = None,
        max_rows: int | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        This method writes data to a JSON file and reports where it went.

        Args:
            path (str): Destination ``.json`` path.
            route (str): Dataset route path.
            data (str | list[str] | None): Value column(s), separated by
                commas; omit for all.
            facets (dict[str, str | list[str]] | None): Facet filters.
            frequency (str | None): Requested periodicity.
            start (str | None): Inclusive lower period bound.
            end (str | None): Inclusive upper period bound.
            max_rows (int | None): Stop after this many rows.
            tidy (bool): Write/print the tidy long shape (``date``, dimensions,
                ``variable``, ``value``, ``unit``) instead of the default one.

        Returns:
            str: A status line naming the file written.
        """
        path = self._resolve_out(path)
        self._eia.to_json(
            path,
            route=route,
            data=data,
            facets=facets,
            frequency=frequency,
            start=_as_text(start),
            end=_as_text(end),
            max_rows=max_rows,
            tidy=tidy,
        )
        return f"Wrote {path}"

    def update_csv(
        self,
        path: str,
        route: str,
        data: str | list[str] | None = None,
        facets: dict[str, str | list[str]] | None = None,
        frequency: str | None = None,
        start: str | None = None,
        end: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        This method incrementally updates a long-format CSV and reports the row count.

        Args:
            path (str): Long-format CSV to create or update.
            route (str): Dataset route path.
            data (str | list[str] | None): Value column(s), separated by
                commas; omit for all.
            facets (dict[str, str | list[str]] | None): Facet filters.
            frequency (str | None): Requested periodicity.
            start (str | None): Inclusive lower period bound.
            end (str | None): Inclusive upper period bound.
            tidy (bool): Write/print the tidy long shape (``date``, dimensions,
                ``variable``, ``value``, ``unit``) instead of the default one.

        Returns:
            str: A status line with the number of rows added or revised.
        """
        path = self._resolve_out(path)
        changed = self._eia.update_csv(
            path,
            route=route,
            data=data,
            facets=facets,
            frequency=frequency,
            start=_as_text(start),
            end=_as_text(end),
            tidy=tidy,
        )
        return f"Wrote {len(changed):,} new/revised rows -> {path}"


# Parses ``--facets``, keeping leading-zero codes such as ``{generatorid: 01}``
# as text (Fire would otherwise give up on the literal or turn ``00`` into 0).
_facets_literal = literal_keeping_codes


def _column_names(value: str) -> str | list[str] | None:
    """
    This function parses ``--data``: one column name, or several separated by commas.

    Fire reads ``price,sales`` as a Python tuple but gives up on
    ``generation,gross-generation``, where the hyphen is a minus sign, and
    passes it on as the name of a single column. Brackets and quotes around the
    names, as in ``[price,sales]`` or ``["price", "sales"]``, are accepted.

    Args:
        value (str): The argument's raw command-line text.

    Returns:
        str | list[str] | None: The name, or the names if there are several;
        ``None`` (all columns) for the word ``None``.
    """
    parts = value.strip("[](){} ").split(",")
    names = [name for part in parts if (name := part.strip("\"' "))]
    if names == ["None"]:
        return None
    return names if len(names) > 1 else "".join(names)


#: CLI parameters that Fire would misread, and the parse function of each.
_CODE_PARSERS = {"facets": _facets_literal, "data": _column_names}


def _keep_codes_as_text() -> None:
    """
    This function makes the CLI keep the leading zeros of facet codes and the names of columns.

    Registers the parse functions in :data:`_CODE_PARSERS` with python-fire on
    every :class:`_Cli` command that takes such a parameter. Calling it again is
    harmless. :func:`main` calls it; tests that drive Fire directly call it too.
    """
    set_parse_fns(_Cli, _CODE_PARSERS)


#: Every boolean CLI parameter, pinned to ``True`` when given bare.
_BOOL_FLAGS = ("tidy",)


def _bind_bool_flags(argv: list[str]) -> list[str]:
    """
    This function pins each bare boolean flag to ``True`` wherever it appears on the command line.

    Fire lets a bare ``--flag`` take the next word as its value, so in
    ``pyeia-client update-csv --tidy out.csv ...`` the path would be swallowed. Every flag in
    :data:`_BOOL_FLAGS` is bound explicitly. Arguments after a standalone
    ``--`` are left untouched.

    Args:
        argv (list[str]): The command-line arguments, without the program name.

    Returns:
        list[str]: A new argument list with the boolean flags bound explicitly.
    """
    return bind_bool_flags(argv, _BOOL_FLAGS)


def main() -> None:
    """
    This function runs the Fire-generated command-line interface.

    Every method of :class:`_Cli` becomes a subcommand and its parameters become
    flags, generated automatically by Fire — there is no hand-written argument
    parsing. For example::

        pyeia-client browse electricity
        pyeia-client facets electricity/retail-sales
        pyeia-client get-data electricity/retail-sales --data price --frequency monthly
        pyeia-client to-csv price.csv --route electricity/retail-sales --data price

    An expected error (missing API key, unknown route, HTTP failure) prints a
    concise message and exits with code 1 (``SystemExit``); Fire also exits for
    CLI usage errors.
    """
    _keep_codes_as_text()
    # Expected, user-facing errors (a missing key, an unknown route, an HTTP
    # failure) print a concise message; the traceback goes to the log (shown
    # with --log-level DEBUG and always written to --log-file).
    run(
        _Cli,
        name="pyeia-client",
        logger=_log,
        expected=(ValueError, RuntimeError, requests.RequestException),
        argv=_bind_bool_flags(sys.argv[1:]),
    )


def _utf8_pipes() -> None:
    """
    This function writes UTF-8 to stdout and stderr when they are pipes or files.

    On Windows, Python writes to a pipe or a file in the ANSI code page
    (cp1252), so text outside it piped to another program or redirected to a
    file arrives garbled. An interactive console is left alone: Python already
    writes Unicode to it. The original streams are changed, as colorama
    (imported with colorlog) wraps ``sys.stdout`` on Windows and writes
    through to them.
    """
    for stream in (sys.__stdout__, sys.__stderr__):
        if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8")


def cli() -> None:
    """
    This function runs the ``pyeia-client`` console script (and ``python -m eia_api``).

    The console-script wrapper passes the entry point's return value to
    ``sys.exit``; this returns ``None``, so a successful command exits 0
    after Fire has printed its output. Piped output is UTF-8.
    """
    _utf8_pipes()
    main()
