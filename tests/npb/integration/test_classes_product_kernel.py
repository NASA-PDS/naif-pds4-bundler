"""Integration tests for staging a kernel in the SpiceKernelProduct class.

The Setup, the staging helper and the product are real, and so are the files
they read and write in a sandbox. The MRO configuration maps the kernel
'mro_sclkscet_00100_65536.tsc' to 'MRO_SCLKSCET.00100.65536.tsc'.
"""
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

import pytest

from pds.naif_pds4_bundler.classes.exceptions import NPBError
from pds.naif_pds4_bundler.classes.product.product_kernel import (
    SpiceKernelProduct)
from pds.naif_pds4_bundler.classes.setup import Setup

pytestmark = pytest.mark.integration

KERNEL = "sclk/mro_sclkscet_00100_65536.tsc"
NAME = "mro_sclkscet_00100_65536.tsc"
MAPPED_NAME = "MRO_SCLKSCET.00100.65536.tsc"


@pytest.fixture
def mro_setup(sandbox: SimpleNamespace,
              make_setup: Callable[..., Setup]) -> Setup:
    """Build a PDS3 MRO Setup whose kernel list describes the kernel.

    The product reads the description and the mapping of the kernel from the
    kernel list of the release, so a minimal one is written in the working
    directory.

    :param sandbox: sandbox directories
    :param make_setup: function that builds a real Setup.
    :return: Setup with its configuration checked and its release set
    """
    setup = make_setup("mro.xml")

    # The pipeline creates the data directory of the volume before it stages
    # any kernel; the product only creates the directory of the kernel type.
    (Path(setup.staging_directory) / "data").mkdir(parents=True)

    kernel_list = (
        sandbox.working
        / f"{setup.mission_acronym}_{setup.run_type}_"
          f"{int(setup.release):02d}.kernel_list")
    kernel_list.write_text(
        f"FILE             = {NAME}\n"
        f"MAPPING          = {MAPPED_NAME}\n"
        f"DESCRIPTION      = Test SCLK\n"
        f"MAKLABEL_OPTIONS = MAKLABEL_OPT\n",
        encoding="utf-8")

    return setup


def messages(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    """Return the messages logged at a level, in order."""
    return [record.getMessage() for record in caplog.records
            if record.levelno == level]


def test_kernel_found_under_its_mapped_name_is_staged_under_its_name(
        mro_setup: Setup, install_kernel: Callable[..., Path],
        caplog: pytest.LogCaptureFixture) -> None:
    """A kernel that is only available under its mapping is staged under
    its own name, and the copy is logged before the mapping.
    """
    # Make the kernel available only under the name its mapping gives
    install_kernel(KERNEL, MAPPED_NAME)
    staged = Path(mro_setup.staging_directory) / "data" / "sclk" / NAME

    # Build the product, which stages the kernel
    with caplog.at_level(logging.INFO):
        product = SpiceKernelProduct(mro_setup, NAME, SimpleNamespace())

    # The file is staged under the kernel name, and the log shows the copy
    # first and the mapping after it
    logged = messages(caplog, logging.INFO)
    assert staged.is_file()
    assert Path(product.path) == staged
    assert logged.index(f"-- Copy {NAME} to staging directory.") < (
        logged.index(f"-- Mapping {MAPPED_NAME} with {NAME}"))


def test_kernel_already_staged_is_a_new_product_with_a_warning(
        mro_setup: Setup, install_kernel: Callable[..., Path],
        caplog: pytest.LogCaptureFixture) -> None:
    """A kernel staged by an earlier run is kept, warned about, and still a
    new product.
    """
    # Move the kernel into the staging area, as an earlier run would have
    # left it, so the kernels directory has no copy and only the staged
    # one can be used
    staged = Path(mro_setup.staging_directory) / "data" / "sclk" / NAME
    staged.parent.mkdir()
    install_kernel(KERNEL).replace(staged)

    # Build the product, which finds the kernel already staged
    with caplog.at_level(logging.INFO):
        product = SpiceKernelProduct(mro_setup, NAME, SimpleNamespace())

    # The only warning is the one about the staged file, and the kernel is
    # still a new product
    assert (messages(caplog, logging.WARNING)
            == [f"     {NAME} already present in staging directory."])
    assert product.new_product is True


def test_kernel_found_nowhere_names_the_last_kernels_directory(
        sandbox: SimpleNamespace, mro_setup: Setup) -> None:
    """The error of a kernel that is in no directory names the last one."""
    # Search two directories, both empty
    other = sandbox.root / "other_kernels"
    other.mkdir()
    mro_setup.kernels_directory.append(str(other))

    # Build the product, which cannot find the kernel anywhere
    with pytest.raises(NPBError) as raised:
        SpiceKernelProduct(mro_setup, NAME, SimpleNamespace())

    # The message names the directory searched last
    assert str(raised.value) == f"{NAME} not present in {other}."
