"""``flocks doctor`` as the CLI lists it: the Typer command hands its options to
:mod:`flocks.doctor.runner` and the application starts nothing for it."""

from __future__ import annotations

from typer.testing import CliRunner

import flocks.cli.main as cli_main
from flocks.doctor import runner as doctor_runner

runner = CliRunner()


def test_doctor_command_hands_its_options_to_the_runner(monkeypatch) -> None:
    seen: list[list[str]] = []

    def _main(arguments):
        seen.append(list(arguments))
        return 1

    async def _no_logging(**_kwargs):
        raise AssertionError("flocks doctor must not initialise logging")

    monkeypatch.setattr(doctor_runner, "main", _main)
    monkeypatch.setattr(cli_main.Log, "init", _no_logging)

    result = runner.invoke(cli_main.app, ["doctor", "--check", "--verbose"])

    assert result.exit_code == 1, result.output
    assert seen == [["--check", "--verbose"]]


def test_doctor_is_listed_in_help() -> None:
    result = runner.invoke(cli_main.app, ["--help"])

    assert result.exit_code == 0, result.output
    assert "doctor" in result.output
