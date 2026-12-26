"""This module tests :mod:`eia_api.cli`: the Fire commands, logging and the entry point."""

from __future__ import annotations  # For postponed evaluation of annotations

import inspect  # For listing the CLI commands and their parameters
import logging  # For log levels and the package logger
import sys  # For the command-line arguments and streams
from typing import TYPE_CHECKING, Any  # For type hints

import fire  # For driving the CLI facade
import pandas as pd  # For reading back the written files
import pytest  # For fixtures, markers and raises

from eia_api import EIA  # For the client the CLI builds
from eia_api import cli as cli_module  # For the CLI facade and entry points
from eia_api import client as client_module  # For the API base URL
from tests.fakes import (
    _ROUTE,  # For the test route
    _fake_request,  # For the synthetic API
    _FakeResponse,  # For the canned response type
)

if TYPE_CHECKING:
    from collections.abc import Callable  # For the recorder's return type
    from pathlib import Path  # For the temporary path type


# --------------------------------------------------------------------------- #


def test_cli_browse(cli: cli_module._Cli) -> None:
    """This function checks that the browse subcommand prints the child routes."""
    assert "electricity" in fire.Fire(cli, command=["browse"])


def test_cli_facets(cli: cli_module._Cli) -> None:
    """This function checks that the facets subcommand prints the filtering dimensions."""
    out = fire.Fire(cli, command=["facets", "electricity/retail-sales"])
    assert "stateid" in out


def test_cli_data_columns(cli: cli_module._Cli) -> None:
    """This function checks that the data-columns subcommand prints the value columns."""
    out = fire.Fire(cli, command=["data_columns", "electricity/retail-sales"])
    assert "price" in out


def test_cli_facet_values(cli: cli_module._Cli) -> None:
    """This function checks that the facet-values subcommand prints the allowed values."""
    out = fire.Fire(
        cli, command=["facet_values", "electricity/retail-sales", "stateid"]
    )
    assert "Colorado" in out


def test_cli_get_data_prints(cli: cli_module._Cli) -> None:
    """This function checks that get_data prints a table containing the requested data."""
    out = fire.Fire(
        cli, command=["get_data", "electricity/retail-sales", "--data", "price"]
    )
    assert "price" in out


def test_cli_get_data_with_facets(cli: cli_module._Cli) -> None:
    """This function checks that get_data accepts a JSON facets mapping on the command line."""
    out = fire.Fire(
        cli,
        command=[
            "get_data",
            "electricity/retail-sales",
            "--data",
            "price",
            "--facets",
            '{"stateid": "CO"}',
        ],
    )
    assert "CO" in out


class _Recorder:
    """This class is a stand-in client that records the facets the CLI passes on."""

    def __init__(self, calls: list[object]) -> None:
        """This method keeps the list that each call's ``facets`` is appended to."""
        self.calls = calls

    def get_data(self, _route: str, **kwargs: object) -> pd.DataFrame:
        """This method records the facets and returns an empty frame."""
        self.calls.append(kwargs["facets"])
        return pd.DataFrame()

    def to_csv(self, _path: str, **kwargs: object) -> None:
        """This method records the facets."""
        self.calls.append(kwargs["facets"])

    def update_csv(self, _path: str, **kwargs: object) -> pd.DataFrame:
        """This method records the facets and reports no changed rows."""
        self.calls.append(kwargs["facets"])
        return pd.DataFrame()


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        # A bare leading-zero code is not valid Python, so Fire used to pass
        # the whole argument on as a string instead of a mapping.
        (["--facets", "{generatorid: 01}"], {"generatorid": "01"}),
        (["--facets", "{generatorid: [01, 02]}"], {"generatorid": ["01", "02"]}),
        # An all-zero code used to become the int 0.
        (["--facets", "{generatorid: 00}"], {"generatorid": "00"}),
        # The --flag=value form.
        (["--facets={generatorid: 01}"], {"generatorid": "01"}),
        # Quoted values and plain numbers parse as before.
        (['--facets={"generatorid": "01"}'], {"generatorid": "01"}),
        (["--facets", "{sectorid: [1, 2]}"], {"sectorid": [1, 2]}),
        (["--facets", "{stateid: CO, plantid: 3}"], {"stateid": "CO", "plantid": 3}),
    ],
)
def test_cli_keeps_facet_codes_as_text(
    command: list[str], expected: dict[str, object]
) -> None:
    """This function checks that facet codes keep their leading zeros, whichever way they are given."""
    calls: list[object] = []
    cli = cli_module._Cli.__new__(cli_module._Cli)
    cli._eia = _Recorder(calls)  # type: ignore[assignment]
    cli_module._keep_codes_as_text()
    route = "electricity/operating-generator-capacity"
    fire.Fire(cli, command=["get-data", route, *command])
    # The flag before the positional route.
    fire.Fire(cli, command=["get-data", *command, route])
    assert calls == [expected, expected]


def test_cli_keeps_positional_and_writer_facet_codes(tmp_path: Path) -> None:
    """This function checks that positional facets and the writers' facets keep leading zeros too."""
    calls: list[object] = []
    cli = cli_module._Cli.__new__(cli_module._Cli)
    cli._eia = _Recorder(calls)  # type: ignore[assignment]
    cli_module._keep_codes_as_text()
    route = "electricity/operating-generator-capacity"
    # Positionally: route, data, facets.
    fire.Fire(cli, command=["get-data", route, "nameplate", "{generatorid: 01}"])
    out = str(tmp_path / "gen.csv")
    fire.Fire(cli, command=["to-csv", out, route, "--facets", "{generatorid: 01}"])
    fire.Fire(cli, command=["update-csv", out, route, "--facets={generatorid: 01}"])
    assert calls == [{"generatorid": "01"}] * 3


def test_every_command_with_facets_keeps_codes_as_text() -> None:
    """This function checks that each command taking ``facets`` gets the leading-zero-safe parser."""
    cli_module._keep_codes_as_text()
    commands = [
        "get_data",
        "to_csv",
        "to_excel",
        "to_parquet",
        "to_json",
        "update_csv",
    ]
    for name in commands:
        named = fire.decorators.GetParseFns(getattr(cli_module._Cli, name))["named"]
        assert named == {
            "facets": cli_module._facets_literal,
            "data": cli_module._column_names,
        }
    assert not fire.decorators.GetParseFns(cli_module._Cli.facet_values)["named"]


def test_main_keeps_facet_codes_as_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that the console entry point applies the facet handling itself."""
    calls: list[object] = []
    monkeypatch.setattr(cli_module, "EIA", lambda: _Recorder(calls))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "pyeia-client",
            "--log-level",
            "WARNING",
            "get-data",
            "--facets",
            "{generatorid: 01}",
            "electricity/operating-generator-capacity",
        ],
    )
    cli_module.main()
    assert calls == [{"generatorid": "01"}]


def test_cli_get_data_out_writes(cli: cli_module._Cli, tmp_path: Path) -> None:
    """This function checks that get_data --out writes a CSV and reports the destination."""
    out = tmp_path / "cli.csv"
    msg = fire.Fire(
        cli,
        command=[
            "get_data",
            "electricity/retail-sales",
            "--data",
            "price",
            "--out",
            str(out),
        ],
    )
    assert out.exists()
    assert "Wrote" in msg


def test_cli_get_data_out_xlsx(cli: cli_module._Cli, tmp_path: Path) -> None:
    """This function checks that get_data --out with an .xlsx name writes a real Excel workbook."""
    out = tmp_path / "cli.xlsx"
    fire.Fire(
        cli,
        command=[
            "get_data",
            "electricity/retail-sales",
            "--data",
            "price",
            "--out",
            str(out),
        ],
    )
    assert "price" in pd.read_excel(out).columns


def test_cli_to_csv(cli: cli_module._Cli, tmp_path: Path) -> None:
    """This function checks that the to_csv subcommand writes the file and reports it."""
    out = tmp_path / "cli.csv"
    msg = fire.Fire(
        cli,
        command=[
            "to_csv",
            str(out),
            "--route",
            "electricity/retail-sales",
            "--data",
            "price",
        ],
    )
    assert out.exists()
    assert "Wrote" in msg


def test_cli_to_parquet(cli: cli_module._Cli, tmp_path: Path) -> None:
    """This function checks that the to_parquet subcommand writes a Parquet file."""
    out = tmp_path / "cli.parquet"
    fire.Fire(
        cli,
        command=[
            "to_parquet",
            str(out),
            "--route",
            "electricity/retail-sales",
            "--data",
            "price",
        ],
    )
    assert "price" in pd.read_parquet(out).columns


def test_cli_to_json(cli: cli_module._Cli, tmp_path: Path) -> None:
    """This function checks that the to_json subcommand writes JSON records."""
    out = tmp_path / "cli.json"
    fire.Fire(
        cli,
        command=[
            "to_json",
            str(out),
            "--route",
            "electricity/retail-sales",
            "--data",
            "price",
        ],
    )
    assert "price" in pd.read_json(out).columns


def test_cli_update_csv(cli: cli_module._Cli, tmp_path: Path) -> None:
    """This function checks that the update_csv subcommand writes the file and reports the count."""
    out = tmp_path / "prices.csv"
    msg = fire.Fire(
        cli,
        command=[
            "update_csv",
            str(out),
            "--route",
            "electricity/retail-sales",
            "--data",
            "price",
        ],
    )
    assert out.exists()
    assert "3 new/revised rows" in msg


class _RecordingEIA:
    """This class is a stand-in client that records the keyword arguments each method gets."""

    def __init__(self) -> None:
        """This method starts with no recorded calls."""
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Callable[..., pd.DataFrame]:
        """This method returns a recorder for any client method (``get_data``, ``to_csv``...)."""

        def _method(*_args: Any, **kwargs: Any) -> pd.DataFrame:
            self.calls.append((name, kwargs))
            return pd.DataFrame()

        return _method


@pytest.mark.parametrize(
    ("command", "method"),
    [
        (["get_data", _ROUTE], "get_data"),
        (["get_data", _ROUTE, "--out", "o.csv"], "to_csv"),
        (["get_data", _ROUTE, "--out", "o.xlsx"], "to_excel"),
        (["to_csv", "o.csv", _ROUTE], "to_csv"),
        (["to_excel", "o.xlsx", _ROUTE], "to_excel"),
        (["to_parquet", "o.parquet", _ROUTE], "to_parquet"),
        (["to_json", "o.json", _ROUTE], "to_json"),
        (["update_csv", "o.csv", _ROUTE], "update_csv"),
    ],
)
def test_cli_bare_number_bounds_reach_the_client_as_text(
    cli: cli_module._Cli,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
    method: str,
) -> None:
    """This function checks that fire turns ``--start 2024`` into an int; the client still gets ``"2024"``."""
    monkeypatch.chdir(tmp_path)
    recorder = _RecordingEIA()
    monkeypatch.setattr(cli, "_eia", recorder)
    fire.Fire(cli, command=[*command, "--start", "2024", "--end", "202406"])
    [(name, kwargs)] = recorder.calls
    assert name == method
    assert kwargs["start"] == "2024"
    assert kwargs["end"] == "202406"


def test_cli_omitted_bounds_stay_none(
    cli: cli_module._Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that bounds left off the command line reach the client as ``None``."""
    recorder = _RecordingEIA()
    monkeypatch.setattr(cli, "_eia", recorder)
    fire.Fire(cli, command=["get_data", _ROUTE])
    [(_, kwargs)] = recorder.calls
    assert kwargs["start"] is None
    assert kwargs["end"] is None


def test_cli_bare_number_bounds_match_the_library_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that a CLI call with ``--start 2024`` sends the same requests as the library."""
    eia = EIA(api_key="k")
    sent: list[list[tuple[str, str]]] = []

    def _fake_get(_url: str, params: list[tuple[str, str]], **_k: Any) -> _FakeResponse:
        sent.append(list(params))
        endpoint = _url.removeprefix(client_module._BASE_URL).strip("/")
        return _FakeResponse({"response": _fake_request(endpoint, params)})

    monkeypatch.setattr(eia.session, "get", _fake_get)
    eia.get_data(_ROUTE, data="price", start="2024")
    library = list(sent)
    eia._meta_cache.clear()  # make the CLI fetch the metadata again too
    sent.clear()
    facade = cli_module._Cli.__new__(cli_module._Cli)
    facade._eia = eia
    fire.Fire(
        facade, command=["get_data", _ROUTE, "--data", "price", "--start", "2024"]
    )
    assert sent == library


def test_cli_out_defaults_to_outputs_folder(
    cli: cli_module._Cli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that a bare output filename is written into the outputs/ folder."""
    monkeypatch.chdir(tmp_path)
    msg = fire.Fire(
        cli,
        command=[
            "to_csv",
            "prices.csv",
            "--route",
            "electricity/retail-sales",
            "--data",
            "price",
        ],
    )
    assert (tmp_path / "outputs" / "prices.csv").exists()
    assert "outputs" in msg


def test_cli_reports_errors_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """This function checks that an expected error exits 1 with a concise message, not a traceback."""
    monkeypatch.setattr(sys, "argv", ["pyeia-client", "browse", "electricity"])
    # No API key configured anywhere -> ValueError from _params, caught by main.
    monkeypatch.delenv("EIA_API_KEY", raising=False)
    with pytest.raises(SystemExit) as excinfo:
        cli_module.main()
    assert excinfo.value.code == 1
    assert "Error: No EIA API key" in capsys.readouterr().err


def test_configure_logging_rejects_unknown_level() -> None:
    """This function checks that a misspelled level is a clear error, not a silent default."""
    with pytest.raises(ValueError, match="log_level must be one of"):
        cli_module._configure_logging("loud")


def test_configure_logging_does_not_stack_handlers() -> None:
    """This function checks that reconfiguring replaces the CLI handlers instead of adding more."""
    cli_module._configure_logging("INFO")
    cli_module._configure_logging("DEBUG")
    log = logging.getLogger("eia_api")
    ours = [h for h in log.handlers if getattr(h, cli_module._CLI_HANDLER_FLAG, False)]
    assert len(ours) == 1
    assert log.level == logging.DEBUG


def test_configure_logging_console_goes_to_stderr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """This function checks that console log lines go to stderr so stdout stays pipeable."""
    cli_module._configure_logging("INFO")
    logging.getLogger("eia_api").info("hello from the log")
    captured = capsys.readouterr()
    assert "hello from the log" in captured.err
    assert "hello from the log" not in captured.out


def test_configure_logging_file_gets_debug(tmp_path: Path) -> None:
    """This function checks that the log file records DEBUG lines even when the console is quieter."""
    log_file = tmp_path / "run.log"
    cli_module._configure_logging("WARNING", str(log_file))
    logging.getLogger("eia_api").debug("detail for the file")
    text = log_file.read_text(encoding="utf-8")
    assert "eia_api - DEBUG - detail for the file" in text


def test_log_file_traceback_has_no_color_codes(tmp_path: Path) -> None:
    """This function checks that a traceback colored for the console is written plain to the log file."""
    log_file = tmp_path / "run.log"
    cli_module._configure_logging("DEBUG", str(log_file))
    for handler in logging.getLogger("eia_api").handlers:
        formatter = getattr(handler, "formatter", None)
        if formatter is not None and hasattr(formatter, "force_color"):
            formatter.force_color = True  # color the console even off a tty
    with pytest.raises(ValueError, match="log_level") as info:
        cli_module._configure_logging("loud")  # fails before touching handlers
    logging.getLogger("eia_api").debug("failed", exc_info=info.value)
    text = log_file.read_text(encoding="utf-8")
    assert "ValueError: log_level must be one of" in text
    assert "\x1b[" not in text


@pytest.mark.parametrize(
    "command",
    [
        ["--log-level", "info", "browse"],
        ["browse", "--log-level", "info"],
    ],
)
def test_cli_log_level_flag(
    command: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """This function checks that --log-level works before or after the subcommand."""
    monkeypatch.setattr(EIA, "_request", lambda _self, e, p: _fake_request(e, p))
    monkeypatch.setenv("EIA_API_KEY", "k")
    out = fire.Fire(cli_module._Cli, command=command)
    assert "electricity" in out
    assert logging.getLogger("eia_api").level == logging.INFO
    # Log lines (none at INFO for browse) never land on stdout.
    assert "INFO" not in capsys.readouterr().out


def test_main_writes_traceback_to_log_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that on an expected error the log file keeps the full traceback."""
    log_file = tmp_path / "eia.log"
    monkeypatch.setattr(
        sys, "argv", ["pyeia-client", "--log-file", str(log_file), "browse"]
    )
    monkeypatch.delenv("EIA_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        cli_module.main()
    text = log_file.read_text(encoding="utf-8")
    assert "Command failed" in text
    assert "Traceback" in text


def test_cli_get_data_tidy(cli: cli_module._Cli) -> None:
    """This function checks that ``get-data --tidy`` prints the tidy columns."""
    text = fire.Fire(cli, command=["get_data", _ROUTE, "--data", "price", "--tidy"])
    header = text.splitlines()[0].split()
    assert header == ["date", "stateid", "sectorid", "variable", "value", "unit"]


def test_cli_to_parquet_tidy(cli: cli_module._Cli, tmp_path: Path) -> None:
    """This function checks that ``to-parquet --tidy`` writes the tidy shape."""
    out = tmp_path / "t.parquet"
    command = ["to-parquet", str(out), "--route", _ROUTE, "--data", "price", "--tidy"]
    fire.Fire(cli, command=command)
    assert list(pd.read_parquet(out).columns)[-2:] == ["value", "unit"]


def test_cli_get_data_out_tidy(cli: cli_module._Cli, tmp_path: Path) -> None:
    """This function checks that ``get-data --out x.csv --tidy`` writes the tidy shape."""
    out = tmp_path / "t.csv"
    command = ["get-data", _ROUTE, "--data", "price", "--out", str(out), "--tidy"]
    fire.Fire(cli, command=command)
    assert "variable" in pd.read_csv(out).columns


def test_cli_update_csv_tidy(cli: cli_module._Cli, tmp_path: Path) -> None:
    """This function checks that ``update-csv --tidy`` creates a tidy CSV, then reports nothing new."""
    out = tmp_path / "t.csv"
    command = ["update-csv", str(out), "--route", _ROUTE, "--data", "price", "--tidy"]
    assert "3 new/revised rows" in fire.Fire(cli, command=command)
    assert "unit" in pd.read_csv(out).columns
    assert "0 new/revised rows" in fire.Fire(cli, command=command)


@pytest.mark.parametrize("command", [["browse"], ["--log-level", "INFO", "browse"]])
def test_cli_builds_a_default_client(
    command: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """This function checks that the CLI builds one default client, with global flags before the command."""
    monkeypatch.setenv("EIA_API_KEY", "k")
    built: list[EIA] = []

    class _Recording(EIA):
        """This class is an :class:`EIA` that records each instance the CLI builds."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            """This method builds the client as usual, then remembers it."""
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(cli_module, "EIA", _Recording)
    monkeypatch.setattr(
        EIA, "_request", lambda _self, endpoint, params: _fake_request(endpoint, params)
    )
    monkeypatch.setattr(sys, "argv", ["pyeia-client", *command])
    cli_module.main()
    assert "electricity" in capsys.readouterr().out
    assert len(built) == 1


def test_bind_bool_flags_leaves_fire_flags_alone() -> None:
    """This function checks that only bare boolean flags before ``--`` are rewritten."""
    argv = ["update-csv", "--tidy", "out.csv", "--", "--tidy"]
    assert cli_module._bind_bool_flags(argv) == [
        "update-csv",
        "--tidy=True",
        "out.csv",
        "--",
        "--tidy",
    ]


def test_main_reports_unparsable_facets_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """This function checks that a ``--facets`` value Fire cannot parse exits 1 with a message, no traceback."""
    monkeypatch.setenv("EIA_API_KEY", "k")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        EIA, "_request", lambda _self, endpoint, params: _fake_request(endpoint, params)
    )
    argv = ["pyeia-client", "get-data", _ROUTE, "--data", "price"]
    monkeypatch.setattr(sys, "argv", [*argv, "--facets", "{stateid: [CO, TX}"])
    with pytest.raises(SystemExit) as excinfo:
        cli_module.main()
    assert excinfo.value.code == 1
    assert "Error: facets must be a mapping" in capsys.readouterr().err


def test_every_bool_cli_parameter_is_pinned() -> None:
    """This function checks that each boolean parameter of every CLI command is in ``_BOOL_FLAGS``."""
    found = {
        name
        for _, command in inspect.getmembers(cli_module._Cli, inspect.isfunction)
        for name, param in inspect.signature(command).parameters.items()
        if param.annotation in {bool, "bool"}
    }
    assert found == set(cli_module._BOOL_FLAGS)


def test_main_bare_tidy_does_not_swallow_the_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that ``update-csv --tidy out.csv <route>`` writes ``out.csv`` in the tidy shape."""
    monkeypatch.setenv("EIA_API_KEY", "k")
    monkeypatch.setattr(
        EIA, "_request", lambda _self, endpoint, params: _fake_request(endpoint, params)
    )
    out = tmp_path / "out.csv"
    argv = ["pyeia-client", "update-csv", "--tidy", str(out), _ROUTE]
    monkeypatch.setattr(sys, "argv", [*argv, "--data", "price"])
    cli_module.main()
    written = pd.read_csv(out)
    assert {"variable", "value", "unit"} <= set(written.columns)
    assert len(written) == 3


def test_cli_entry_point_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that ``cli()`` sets UTF-8 pipes, runs ``main()`` and returns None (exit 0)."""
    calls: list[str] = []
    monkeypatch.setattr(cli_module, "_utf8_pipes", lambda: calls.append("pipes"))
    monkeypatch.setattr(cli_module, "main", lambda: calls.append("main"))
    assert cli_module.cli() is None  # type: ignore[func-returns-value]
    assert calls == ["pipes", "main"]


def test_utf8_pipes(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that redirected streams are switched to UTF-8; a console is left alone."""

    class Stream:
        """This class is a stand-in for a text stream."""

        def __init__(self, *, tty: bool) -> None:
            self.tty = tty
            self.encoding = "cp1252"

        def isatty(self) -> bool:
            return self.tty

        def reconfigure(self, encoding: str) -> None:
            self.encoding = encoding

    piped, console = Stream(tty=False), Stream(tty=True)
    monkeypatch.setattr("eia_api.cli.io.TextIOWrapper", Stream)
    monkeypatch.setattr(sys, "__stdout__", piped)
    monkeypatch.setattr(sys, "__stderr__", console)
    cli_module._utf8_pipes()
    assert piped.encoding == "utf-8"
    assert console.encoding == "cp1252"


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("price", "price"),
        ("gross-generation", "gross-generation"),
        ("price,sales", ["price", "sales"]),
        # Fire takes the hyphen for a minus sign and gave up on the list.
        ("generation,gross-generation", ["generation", "gross-generation"]),
        ("generation, gross-generation", ["generation", "gross-generation"]),
        ("[generation,gross-generation]", ["generation", "gross-generation"]),
        ('["generation", "gross-generation"]', ["generation", "gross-generation"]),
        ("['generation','gross-generation']", ["generation", "gross-generation"]),
        ("None", None),
    ],
)
@pytest.mark.parametrize("form", ["two words", "one word", "positional"])
def test_cli_reads_the_names_of_several_columns(
    monkeypatch: pytest.MonkeyPatch, given: str, expected: object, form: str
) -> None:
    """This function checks every documented way to name value columns on the command line."""
    calls: list[object] = []

    class _Names(_Recorder):
        """This class records the value columns instead of the facets."""

        def get_data(self, _route: str, **kwargs: object) -> pd.DataFrame:
            """This method records the value columns."""
            self.calls.append(kwargs["data"])
            return pd.DataFrame()

    monkeypatch.setattr(cli_module, "EIA", lambda: _Names(calls))
    words = {
        "two words": ["--data", given],
        "one word": [f"--data={given}"],
        "positional": [given],
    }[form]
    monkeypatch.setattr(sys, "argv", ["pyeia-client", "get-data", "a/route", *words])
    cli_module.main()
    assert calls == [expected]


def test_cli_does_not_offer_the_old_excel_format(cli: cli_module._Cli) -> None:
    """This function checks that the help text names .xlsx alone, as .xls is refused."""
    assert "``.xlsx`` Excel" in str(cli_module._Cli.get_data.__doc__)
    with pytest.raises(ValueError, match=r"use a \.xlsx file name"):
        cli.get_data("electricity/retail-sales", data="price", out="price.xls")
