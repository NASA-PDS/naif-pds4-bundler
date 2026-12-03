"""Characterization test for what the pipeline outputs while labelling kernels.

The pipeline runs for real, in labelling mode, on one kernel. The test pins
the log records (level and message, in order) and the console output of the
labelling of that kernel, for a PDS3 and a PDS4 kernel, with and without
``--diff``, and with ``--silent``, with ``--verbose`` and with neither.

Neither kernel has a label to be compared with, so with ``--diff`` the
comparison logs that it found none instead of a diff.
"""
import logging
from itertools import dropwhile, takewhile
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

import pytest

from pds.naif_pds4_bundler.classes.setup import Setup
from pds.naif_pds4_bundler.pipeline.npb import run_pipeline
from pds.naif_pds4_bundler.utils.types.datatypes import PipelineArgs

from .conftest import TEMPLATES

pytestmark = pytest.mark.integration

# Configuration, kernel and configuration tags to replace. 'maven.xml' gives a
# relative templates directory, which does not exist in the sandbox.
PDS3 = ("mro.xml", "sclk/mro_sclkscet_00100_65536.tsc", {})
PDS4 = ("maven.xml", "lsk/naif0012.tls",
        {"templates_directory": str(TEMPLATES)})

# Lines where the labelling starts and where it ends, the end left out. The
# log is cut at the header of the next step; stdout only shows one line per
# step, so it's cut from the labelling step to the next one.
LOG_START = "-- Labeling "
LOG_STOP = "Step 7 - "
OUT_START = "-- SPICE kernel collection/data processing."
OUT_STOP = "-- Generation of meta-kernel(s)."

# Paths of the labels relative to the staging area. NPB writes them with the
# separator of the platform, a backslash on Windows.
PDS3_LABEL = Path("data/sclk/mro_sclkscet_00100_65536.lbl")
PDS4_LABEL = Path("spice_kernels/lsk/naif0012.xml")

# Log records as the console shows them with the non-debug format of Log.
PDS3_LOG = [
    "INFO    : -- Labeling mro_sclkscet_00100_65536.tsc...",
    f"INFO    : -- Created {PDS3_LABEL}",
    "INFO    : -- Updating label in kernel.",
    "INFO    : -- Label inserted to text kernel.",
    "INFO    : ",
    "INFO    : ",
]
PDS3_DIFF_LOG = [
    "INFO    : -- Labeling mro_sclkscet_00100_65536.tsc...",
    f"INFO    : -- Created {PDS3_LABEL}",
    "INFO    : -- Comparing label...",
    "WARNING : -- No other version of the product label has been found.",
    "WARNING : -- No similar label has been found.",
    "WARNING : -- No label for comparison found.",
    "INFO    : -- Updating label in kernel.",
    "INFO    : -- Label inserted to text kernel.",
    "INFO    : ",
    "INFO    : ",
]
PDS4_LOG = [
    "INFO    : -- Labeling naif0012.tls...",
    f"INFO    : -- Created {PDS4_LABEL}",
    "INFO    : ",
    "INFO    : ",
]
PDS4_DIFF_LOG = [
    "INFO    : -- Labeling naif0012.tls...",
    f"INFO    : -- Created {PDS4_LABEL}",
    "INFO    : -- Comparing label...",
    "WARNING : -- No other version of the product label has been found.",
    "WARNING : -- No similar label has been found.",
    "WARNING : -- No label for comparison found.",
    "INFO    : ",
    "INFO    : ",
]
PDS3_OUT = [
    "-- SPICE kernel collection/data processing.",
    f"   * Created {PDS3_LABEL}.",
]
PDS4_OUT = [
    "-- SPICE kernel collection/data processing.",
    f"   * Created {PDS4_LABEL}.",
]

# The log only reaches stderr with '--verbose'. The 'Created' line and the
# step lines only reach stdout with neither '--silent' nor '--verbose'.
CASES = [
    pytest.param(PDS3, None, True, False, PDS3_LOG, [], [],
                 id="pds3-silent"),
    pytest.param(PDS3, None, False, True, PDS3_LOG, [], PDS3_LOG,
                 id="pds3-verbose"),
    pytest.param(PDS3, None, False, False, PDS3_LOG, PDS3_OUT, [],
                 id="pds3-neither"),
    pytest.param(PDS3, "log", True, False, PDS3_DIFF_LOG, [], [],
                 id="pds3-diff-silent"),
    pytest.param(PDS3, "log", False, True, PDS3_DIFF_LOG, [], PDS3_DIFF_LOG,
                 id="pds3-diff-verbose"),
    pytest.param(PDS3, "log", False, False, PDS3_DIFF_LOG, PDS3_OUT, [],
                 id="pds3-diff-neither"),
    pytest.param(PDS4, None, True, False, PDS4_LOG, [], [],
                 id="pds4-silent"),
    pytest.param(PDS4, None, False, True, PDS4_LOG, [], PDS4_LOG,
                 id="pds4-verbose"),
    pytest.param(PDS4, None, False, False, PDS4_LOG, PDS4_OUT, [],
                 id="pds4-neither"),
    pytest.param(PDS4, "log", True, False, PDS4_DIFF_LOG, [], [],
                 id="pds4-diff-silent"),
    pytest.param(PDS4, "log", False, True, PDS4_DIFF_LOG, [], PDS4_DIFF_LOG,
                 id="pds4-diff-verbose"),
    pytest.param(PDS4, "log", False, False, PDS4_DIFF_LOG, PDS4_OUT, [],
                 id="pds4-diff-neither"),
]


def section(lines: list[str], start: str, stop: str) -> list[str]:
    """Return the lines from the first one containing ``start`` up to the
    next one containing ``stop``, which is left out.

    :param lines: lines to take the section from
    :param start: text of the first line of the section
    :param stop: text of the first line after the section
    :return: lines of the section; empty if no line contains ``start``
    """
    # Skip the lines before the start, then keep the start line and the lines
    # after it until the stop line.
    rest = list(dropwhile(lambda line: start not in line, lines))
    return rest[:1] + list(takewhile(lambda line: stop not in line, rest[1:]))


@pytest.mark.parametrize(
    ["product", "diff", "silent", "verbose", "expected_log", "expected_out",
     "expected_err"],
    CASES)
def test_labelling_output(
        sandbox: SimpleNamespace, make_setup: Callable[..., Setup],
        install_kernel: Callable[..., Path],
        caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str],
        product: tuple[str, str, dict[str, str]], diff: str | None,
        silent: bool, verbose: bool, expected_log: list[str],
        expected_out: list[str], expected_err: list[str]) -> None:
    """Check what the pipeline logs and prints while it labels a kernel.

    The log records don't depend on '--silent' or '--verbose'. With '--diff'
    the comparison records come right after the 'Created' one. The log
    reaches the console only with '--verbose', and the 'Created' line is
    printed only with neither '--silent' nor '--verbose'.
    """
    # Put the kernel in the sandbox and build the configuration of the run.
    # A text kernel needs LF line ends, but a Windows checkout may give it
    # CRLF ones, so the copy is written back with LF.
    # In labelling mode a PDS3 run copies 'dsindex.tab' and 'dsindex.lbl' to
    # the bundle area, but nothing generates them before it stops, so empty
    # ones are left in the staging area; a PDS4 run doesn't look at them.
    config, kernel, tags = product
    copy = install_kernel(kernel)
    copy.write_bytes(copy.read_bytes().replace(b"\r\n", b"\n"))
    (sandbox.staging / "dsindex.tab").touch()
    (sandbox.staging / "dsindex.lbl").touch()
    setup = make_setup(config, tags=tags)
    caplog.set_level(logging.INFO)

    # Run the pipeline in labelling mode, as the command line does: with
    # 'debug=False' the log shows the level and the message only
    run_pipeline(PipelineArgs(config=setup.args.config, faucet="labels",
                              diff=diff, silent=silent, verbose=verbose,
                              debug=False))

    # The labelling part of the log, stdout and stderr matches the recording
    log = [f"{record.levelname:<8}: {record.getMessage()}"
           for record in caplog.records]
    console = capsys.readouterr()
    assert section(log, LOG_START, LOG_STOP) == expected_log
    assert section(console.out.splitlines(), OUT_START, OUT_STOP) == (
        expected_out)
    assert section(console.err.splitlines(), LOG_START, LOG_STOP) == (
        expected_err)
