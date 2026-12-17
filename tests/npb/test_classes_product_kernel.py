"""Unit tests for SpiceKernelProduct class."""
import logging
import os
import re
from pathlib import Path
from unittest.mock import MagicMock, mock_open, patch

import pytest
from spiceypy.utils.exceptions import SpiceyPyError

from pds.naif_pds4_bundler.classes.product.product_kernel import SpiceKernelProduct
from pds.naif_pds4_bundler.classes.exceptions import NPBError, NPBInternalError
from pds.naif_pds4_bundler.utils.files import extension_to_type


# ---------------------------------------------------------------------------
# Helpers / shared fixtures
# ---------------------------------------------------------------------------

def make_setup(
    pds_version="4",
    staging_directory=None,
    kernels_directory=None,
    working_directory=None,
    mission_acronym="test",
    run_type="release",
    release=1,
    logical_identifier="urn:nasa:pds:test_bundle",
    spice_name="TEST",
    date_format="UTC",
    mission_start="2000-01-01T00:00:00Z",
    mission_finish="2025-01-01T00:00:00Z",
):
    """Return a minimal mock Setup object."""
    setup = MagicMock()
    setup.pds_version = pds_version
    setup.staging_directory = staging_directory or "/staging"
    setup.kernels_directory = kernels_directory or ["/kernels"]
    setup.working_directory = working_directory or "/work"
    setup.mission_acronym = mission_acronym
    setup.run_type = run_type
    setup.release = release
    setup.logical_identifier = logical_identifier
    setup.spice_name = spice_name
    setup.date_format = date_format
    setup.mission_start = mission_start
    setup.mission_finish = mission_finish
    return setup


def make_collection():
    """Return a minimal mock collection object."""
    return MagicMock()


# Patch targets used throughout
_MODULE = "pds.naif_pds4_bundler.classes.product.product_kernel"


@pytest.fixture(autouse=True)
def mock_mission_observer_target():
    """Replace the configuration lookup of missions, observers and targets."""
    # Every product built in this module runs the lookup, so it is replaced
    # for all the tests and not one by one
    with patch(
        f"{_MODULE}.get_mission_and_observer_and_target",
        return_value=(["TEST_MISSION"], ["SPACECRAFT"], ["MARS"]),
    ) as lookup:
        yield lookup


# ---------------------------------------------------------------------------
# Fixture: temporary real directory tree so shutil.copy2 works in __init__
# ---------------------------------------------------------------------------

@pytest.fixture()
def tmp_env(tmp_path):
    """Create a minimal on-disk environment for SpiceKernelProduct.__init__."""
    kernel_dir = tmp_path / "kernels"
    kernel_dir.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    return {
        "tmp_path": tmp_path,
        "kernel_dir": str(kernel_dir),
        "staging": str(staging),
        "work": str(work),
    }


def write_kernel_file(env, name):
    """Write a dummy kernel file to the kernel directory and return its path."""
    path = os.path.join(env["kernel_dir"], name)
    with open(path, "wb") as f:
        f.write(b"\x00" * 16)
    return path


def write_kernel_list(env, setup, name, description="Test kernel desc",
                      maklabel_options="MAKLABEL_OPT"):
    """Write a minimal .kernel_list file."""
    kl_path = os.path.join(
        env["work"],
        f"{setup.mission_acronym}_{setup.run_type}_{int(setup.release):02d}.kernel_list",
    )
    with open(kl_path, "w", encoding="utf-8") as f:
        f.write(f"FILE             = {name}\n"
                f"DESCRIPTION      = {description}\n"
                f"MAKLABEL_OPTIONS = {maklabel_options}\n")
    return kl_path


# ---------------------------------------------------------------------------
# Utility: build a fully-constructed SpiceKernelProduct via __init__
# ---------------------------------------------------------------------------

def build_product(
        env, fake_product_init, name="test.bsp", pds_version="4",
        extra_setup_kwargs=None, type_side_effect=None):
    """
    Construct a real SpiceKernelProduct with all heavy collaborators mocked.
    Returns (product, setup, collection).

    ``extension_to_type`` always returns "spk" unless ``type_side_effect`` is
    given, e.g. the real function to get the actual kernel type.
    """
    extra_setup_kwargs = extra_setup_kwargs or {}
    setup = make_setup(
        pds_version=pds_version,
        staging_directory=env["staging"],
        kernels_directory=[env["kernel_dir"]],
        working_directory=env["work"],
        **extra_setup_kwargs,
    )
    collection = make_collection()

    write_kernel_file(env, name)
    write_kernel_list(env, setup, name)

    with (
        patch(f"{_MODULE}.extension_to_type", return_value="spk",
              side_effect=type_side_effect),
        patch(f"{_MODULE}.safe_make_directory"),
        patch(f"{_MODULE}.product_mapping", return_value=name),
        patch(f"{_MODULE}.shutil.copy2"),
        patch(f"{_MODULE}.spk_coverage", return_value=["2000-01-01T00:00:00Z", "2020-01-01T00:00:00Z"]),
        patch(f"{_MODULE}.ck_coverage", return_value=["2000-01-01T00:00:00Z", "2020-01-01T00:00:00Z"]),
        patch(f"{_MODULE}.pck_coverage", return_value=["2000-01-01T00:00:00Z", "2020-01-01T00:00:00Z"]),
        patch(f"{_MODULE}.dsk_coverage", return_value=["2000-01-01T00:00:00Z", "2020-01-01T00:00:00Z"]),
        patch(f"{_MODULE}.Product.__init__", autospec=True,
              side_effect=fake_product_init),
        patch(f"{_MODULE}.Product.derive_file_attributes"),
    ):
        product = SpiceKernelProduct(setup, name, collection)

    return product, setup, collection


# ===========================================================================
# SpiceKernelProduct.__init__
# ===========================================================================

class TestSpiceKernelProductInit:
    """Tests for SpiceKernelProduct.__init__, product_lid, and product_vid."""

    @pytest.mark.parametrize("pds_version, filename, expected_format, extra_attrs", [
        ("4", "test.bsp", "Binary", {}),
        ("4", "test.tls", "Character", {}),
        ("3", "test.bsp", "BINARY", {"record_type": "FIXED_LENGTH", "record_bytes": "1024"}),
        ("3", "test.tls", "ASCII", {"record_type": "STREAM", "record_bytes": '"N/A"'}),
    ])
    def test_kernel_file_format_attributes(self, tmp_env, pds_version, filename, expected_format, extra_attrs):
        """Test that kernel file format attributes are set correctly for PDS3 and PDS4.

        PDS4: Binary vs Character
        PDS3: BINARY vs ASCII with additional record_type and record_bytes
        """
        product, _, _ = build_product(tmp_env, name=filename, pds_version=pds_version)
        assert product.file_format == expected_format

        # PDS3 has additional attributes
        for attr, expected_value in extra_attrs.items():
            assert getattr(product, attr) == expected_value

        # Verify collection path and maklabel_options for PDS3
        if pds_version == "3":
            assert product.collection_path == str(Path(f"{tmp_env['staging']}/data/"))
            assert product.maklabel_options == ['MAKLABEL_OPT']

    def test_pds4_lid_format(self, tmp_env):
        product, setup, _ = build_product(tmp_env, name="test.bsp", pds_version="4")
        expected = f"{setup.logical_identifier}:spice_kernels:spk_test.bsp".lower()
        assert product.lid == expected

    def test_pds4_vid_is_one_dot_zero(self, tmp_env, fake_product_init):
        product, _, _ = build_product(
            tmp_env, fake_product_init, name="test.bsp", pds_version="4")
        assert product.vid == "1.0"

    def test_pds4_collection_path_uses_spice_kernels_dir(
            self, tmp_env, fake_product_init):
        setup = make_setup(pds_version="4", staging_directory=tmp_env["staging"],
                           kernels_directory=[tmp_env["kernel_dir"]],
                           working_directory=tmp_env["work"])
        collection = make_collection()
        write_kernel_file(tmp_env, "test.bsp")
        write_kernel_list(tmp_env, setup, "test.bsp")

        with (
            patch(f"{_MODULE}.extension_to_type", return_value="spk"),
            patch(f"{_MODULE}.safe_make_directory"),
            patch(f"{_MODULE}.shutil.copy2"),
            patch(f"{_MODULE}.spk_coverage", return_value=["2000T", "2020T"]),
            patch(f"{_MODULE}.Product.__init__", autospec=True,
                  side_effect=fake_product_init),
            patch(f"{_MODULE}.Product.derive_file_attributes"),
        ):
            product = SpiceKernelProduct.__new__(SpiceKernelProduct)
            product.__init__(setup, "test.bsp", collection)

        assert product.collection_path == str(Path(f"{tmp_env['staging']}/spice_kernels/"))

    def test_pds3_collection_path_uses_data_dir(
            self, tmp_env: dict, fake_product_init) -> None:
        """A PDS3 kernel is staged in the 'data' subdirectory."""
        # Build a PDS3 kernel product through the real constructor.
        product, _, _ = build_product(
            tmp_env, fake_product_init, name="test.bsp", pds_version="3")

        # The collection path ends in 'data' inside the staging directory.
        expected = str(Path(f"{tmp_env['staging']}/data/"))
        assert product.collection_path == expected

    def test_kernel_already_in_staging_sets_new_product_true(
            self, tmp_env, fake_product_init):
        """When kernel already exists in staging, new_product should still be True."""
        setup = make_setup(
            pds_version="4",
            staging_directory=tmp_env["staging"],
            kernels_directory=[tmp_env["kernel_dir"]],
            working_directory=tmp_env["work"],
        )
        collection = make_collection()

        # Pre-create the file in the staging path that __init__ will check
        spk_dir = os.path.join(tmp_env["staging"], "spice_kernels", "spk")
        os.makedirs(spk_dir, exist_ok=True)
        with open(os.path.join(spk_dir, "test.bsp"), "wb") as f:
            f.write(b"\x00")

        write_kernel_list(tmp_env, setup, "test.bsp")

        with (
            patch(f"{_MODULE}.extension_to_type", return_value="spk"),
            patch(f"{_MODULE}.safe_make_directory"),
            patch(f"{_MODULE}.spk_coverage", return_value=["2000T", "2020T"]),
            patch(f"{_MODULE}.Product.__init__", autospec=True,
                  side_effect=fake_product_init),
            patch(f"{_MODULE}.Product.derive_file_attributes"),
        ):
            product = SpiceKernelProduct(setup, "test.bsp", collection)

        assert product.new_product is True

    def test_kernel_found_via_mapping_on_second_loop(
            self, tmp_env, fake_product_init):
        """If direct name lookup fails, fallback to product_mapping."""
        setup = make_setup(
            pds_version="4",
            staging_directory=tmp_env["staging"],
            kernels_directory=[tmp_env["kernel_dir"]],
            working_directory=tmp_env["work"],
        )
        collection = make_collection()
        # Write file with a different name that mapping resolves to
        write_kernel_file(tmp_env, "mapped_test.bsp")
        write_kernel_list(tmp_env, setup, "test.bsp")

        with (
            patch(f"{_MODULE}.extension_to_type", return_value="spk"),
            patch(f"{_MODULE}.safe_make_directory"),
            patch(f"{_MODULE}.product_mapping", return_value="mapped_test.bsp"),
            patch(f"{_MODULE}.shutil.copy2"),
            patch(f"{_MODULE}.spk_coverage", return_value=["2000T", "2020T"]),
            patch(f"{_MODULE}.Product.__init__", autospec=True,
                  side_effect=fake_product_init),
            patch(f"{_MODULE}.Product.derive_file_attributes"),
        ):
            product = SpiceKernelProduct(setup, "test.bsp", collection)

        assert product.new_product is True

    def test_missing_kernel_raises_error(self, tmp_env):
        setup = make_setup(
            pds_version="4",
            staging_directory=tmp_env["staging"],
            kernels_directory=[tmp_env["kernel_dir"]],
            working_directory=tmp_env["work"],
        )
        collection = make_collection()
        # Do NOT write any kernel file

        with (
            patch(f"{_MODULE}.extension_to_type", return_value="spk"),
            patch(f"{_MODULE}.safe_make_directory"),
            patch(f"{_MODULE}.product_mapping", return_value="nonexistent.bsp"),
        ):
            with pytest.raises(
                NPBError,
                match=f"missing.bsp not present in {re.escape(tmp_env['kernel_dir'])}.",
            ):
                SpiceKernelProduct(setup, "missing.bsp", collection)

    def test_init_stores_missions_observers_targets(
            self, tmp_env, fake_product_init):
        product, _, _ = build_product(
            tmp_env, fake_product_init, name="test.bsp")
        assert product.missions == ["TEST_MISSION"]
        assert product.observers == ["SPACECRAFT"]
        assert product.targets == ["MARS"]

    def test_init_looks_up_missions_observers_targets_with_own_setup(
            self, tmp_env, fake_product_init, mock_mission_observer_target):
        """The lookup gets the kernel list configuration and the mission
        defaults of the product's own setup, plus the kernel name.
        """
        # The same kernel name is used to build the product and in the call
        # that is expected
        name = "test.bsp"

        # Build the product, the lookup is the one replaced by the fixture
        _, setup, _ = build_product(tmp_env, fake_product_init, name=name)

        # The lookup was called once, with the values from the product's setup
        mock_mission_observer_target.assert_called_once_with(
            setup.kernel_list_config,
            name,
            mission_name=setup.mission_name,
            observer=setup.observer,
            target=setup.target,
        )

    def test_pds3_reads_maklabel_options(self, tmp_env, fake_product_init):
        # Labeling itself moved to the pipeline, but PDS3 labeling reads
        # maklabel_options back off the product, so it still has to be set
        # here.
        product, _, _ = build_product(
            tmp_env, fake_product_init, name="test.bsp", pds_version="3")
        assert product.maklabel_options == ['MAKLABEL_OPT']

    def test_pds4_does_not_set_maklabel_options(
            self, tmp_env, fake_product_init):
        # PDS4 labeling doesn't use maklabel_options at all.
        product, _, _ = build_product(
            tmp_env, fake_product_init, name="test.bsp", pds_version="4")
        assert not hasattr(product, "maklabel_options")

    @pytest.mark.parametrize("pds_version", ["4", "3"])
    @pytest.mark.parametrize("extension, kernel_type", [
        ("ti", "ik"),
        ("tf", "fk"),
        ("tm", "mk"),
        ("tsc", "sclk"),
        ("tls", "lsk"),
        ("tpc", "pck"),
        ("ten", "ek"),
        ("orb", "orb"),
        ("nrb", "orb"),
        ("bc", "ck"),
        ("bsp", "spk"),
        ("bpc", "pck"),
        ("bes", "ek"),
        ("bdb", "ek"),
        ("bpe", "ek"),
        ("bep", "ek"),
        ("bds", "dsk"),
    ])
    def test_type_is_derived_for_each_kernel_extension(
            self, tmp_env: dict, fake_product_init, pds_version: str,
            extension: str, kernel_type: str) -> None:
        """The kernel type comes from the extension, in PDS3 and PDS4."""
        # Build the product with the real 'extension_to_type', not the mock
        # that always answers 'spk'.
        product, _, _ = build_product(
            tmp_env, fake_product_init, name=f"test.{extension}",
            pds_version=pds_version, type_side_effect=extension_to_type)

        # The type is the one that belongs to the extension.
        assert product.type == kernel_type

    @pytest.mark.parametrize("pds_version", ["4", "3"])
    @pytest.mark.parametrize("attribute", [
        "file_format", "record_type", "record_bytes"])
    def test_label_fields_are_not_kept_on_the_product(
            self, tmp_env: dict, fake_product_init, pds_version: str,
            attribute: str) -> None:
        """The product does not carry what the kernel labels derive.

        The interchange format, record type and record bytes are worked out
        by the labels, so none of them is set on the product in PDS3 or PDS4.
        """
        # Build a binary kernel product, the one that used to set them all.
        product, _, _ = build_product(
            tmp_env, fake_product_init, name="test.bsp",
            pds_version=pds_version)

        # None of the three names exists on it.
        assert not hasattr(product, attribute)


# ===========================================================================
# SpiceKernelProduct.read_description
# ===========================================================================

class TestSpiceKernelProductReadDescription:
    """Tests for SpiceKernelProduct.read_description."""

    @staticmethod
    def _make_product_stub(setup):
        product = SpiceKernelProduct.__new__(SpiceKernelProduct)
        product.setup = setup
        product.name = "test.bsp"
        return product

    def test_returns_description_when_present(self, tmp_env):
        setup = make_setup(working_directory=tmp_env["work"])
        write_kernel_list(tmp_env, setup, "test.bsp", description="My kernel description")
        product = self._make_product_stub(setup)
        desc = product.read_description()
        assert desc == "My kernel description"

    def test_raises_error_when_description_missing(self, tmp_env):
        setup = make_setup(working_directory=tmp_env["work"])
        # Write a kernel_list with NO DESCRIPTION line for "test.bsp"
        kl_path = os.path.join(
            tmp_env["work"],
            f"{setup.mission_acronym}_{setup.run_type}_{int(setup.release):02d}.kernel_list",
        )
        with open(kl_path, "w", encoding="utf-8") as f:
            f.write("FILE = other_kernel.bsp\n"
                    "DESCRIPTION = something else\n")

        product = self._make_product_stub(setup)

        with pytest.raises(
            NPBError,
            match=f"test.bsp does not have a DESCRIPTION on {re.escape(kl_path)}.",
        ):
            product.read_description()

    def test_description_stripped_of_whitespace(self, tmp_env):
        setup = make_setup(working_directory=tmp_env["work"])
        write_kernel_list(tmp_env, setup, "test.bsp", description="  Stripped desc  ")
        product = self._make_product_stub(setup)
        desc = product.read_description()
        # strip() is applied in the implementation
        assert desc == "Stripped desc"


# ===========================================================================
# SpiceKernelProduct.read_maklabel_options
# ===========================================================================

class TestSpiceKernelProductReadMaklabelOptions:
    """Tests for SpiceKernelProduct.read_maklabel_options."""

    @staticmethod
    def _make_product_stub(setup):
        product = SpiceKernelProduct.__new__(SpiceKernelProduct)
        product.setup = setup
        product.name = "test.bsp"
        return product

    def test_returns_maklabel_options_as_list(self, tmp_env):
        setup = make_setup(working_directory=tmp_env["work"])
        write_kernel_list(tmp_env, setup, "test.bsp", maklabel_options="-SPICE OPTION2")
        product = self._make_product_stub(setup)
        opts = product.read_maklabel_options()
        assert opts == ['-SPICE', 'OPTION2']

    def test_raises_error_when_maklabel_options_missing(self, tmp_env):
        setup = make_setup(working_directory=tmp_env["work"])
        kl_path = os.path.join(
            tmp_env["work"],
            f"{setup.mission_acronym}_{setup.run_type}_{int(setup.release):02d}.kernel_list",
        )
        with open(kl_path, "w", encoding="utf-8") as f:
            f.write("FILE = other.bsp\n")

        product = self._make_product_stub(setup)

        with pytest.raises(
            NPBError,
            match=f"test.bsp does not have a MAKLABEL_OPTIONS on {re.escape(kl_path)}.",
        ):
            product.read_maklabel_options()

    def test_get_token_resets_after_finding_options(self, tmp_env):
        """MAKLABEL_OPTIONS found -> get_token set to False; last match returned."""
        setup = make_setup(working_directory=tmp_env["work"])
        kl_path = os.path.join(
            tmp_env["work"],
            f"{setup.mission_acronym}_{setup.run_type}_{int(setup.release):02d}.kernel_list",
        )
        with open(kl_path, "w", encoding="utf-8") as f:
            f.write("FILE             = test.bsp\n"
                    "MAKLABEL_OPTIONS = -OPT1\n"
                    "FILE             = test.bsp\n"
                    "MAKLABEL_OPTIONS = -OPT2\n")

        product = self._make_product_stub(setup)
        opts = product.read_maklabel_options()
        # The last match is returned
        assert opts == ["-OPT2"]


# ===========================================================================
# SpiceKernelProduct.coverage
# ===========================================================================

class TestSpiceKernelProductCoverage:
    """Tests for SpiceKernelProduct.coverage."""

    @staticmethod
    def _make_product_stub(setup, kernel_type, path):
        product = SpiceKernelProduct.__new__(SpiceKernelProduct)
        product.setup = setup
        product.type = kernel_type
        product.path = path
        return product

    def test_coverage_from_existing_label(self, tmp_path):
        """If an XML label already exists, coverage is read from it."""
        setup = make_setup(pds_version="4")
        label_path = str(tmp_path / "fake.xml")
        kernel_path = str(tmp_path / "fake.bsp")

        with open(label_path, "w") as f:
            f.write("<start_date_time>2001-01-01T00:00:00Z</start_date_time>\n")
            f.write("<stop_date_time>2010-01-01T00:00:00Z</stop_date_time>\n")

        product = self._make_product_stub(setup, "spk", path=kernel_path)
        product.coverage()

        assert product.start_time == "2001-01-01T00:00:00Z"
        assert product.stop_time == "2010-01-01T00:00:00Z"

    def test_spk_coverage_pds4(self, tmp_path):
        setup = make_setup(pds_version="4")
        kernel_path = str(tmp_path / "fake.bsp")
        product = self._make_product_stub(setup, "spk", path=kernel_path)

        with patch(f"{_MODULE}.spk_coverage", return_value=["2000T", "2020T"]) as mock_spk:
            product.coverage()

        mock_spk.assert_called_once_with(
            kernel_path,
            main_name=setup.spice_name,
            date_format=setup.date_format,
            system="UTC",
        )
        assert product.start_time == "2000T"
        assert product.stop_time == "2020T"

    def test_spk_coverage_pds3_no_main_name(self, tmp_path):
        setup = make_setup(pds_version="3")
        kernel_path = str(tmp_path / "fake.bsp")
        product = self._make_product_stub(setup, "spk", path=kernel_path)

        with patch(f"{_MODULE}.spk_coverage", return_value=["2000T", "2020T"]) as mock_spk:
            product.coverage()

        mock_spk.assert_called_once_with(
            kernel_path,
            main_name=False,
            date_format=setup.date_format,
            system="UTC",
        )

    def test_ck_coverage(self, tmp_path):
        setup = make_setup(pds_version="4")
        kernel_path = str(tmp_path / "fake.bc")
        product = self._make_product_stub(setup, "ck", path=kernel_path)

        with patch(f"{_MODULE}.ck_coverage", return_value=["2001T", "2021T"]) as mock_ck:
            product.coverage()

        mock_ck.assert_called_once()
        assert product.start_time == "2001T"

    def test_pck_coverage_for_bpc_extension(self, tmp_path):
        setup = make_setup(pds_version="4")
        kernel_path = str(tmp_path / "fake.bpc")
        product = self._make_product_stub(setup, "pck", path=kernel_path)

        with patch(f"{_MODULE}.pck_coverage", return_value=["2002T", "2022T"]) as mock_pck:
            product.coverage()

        mock_pck.assert_called_once()
        assert product.stop_time == "2022T"

    def test_dsk_coverage(self, tmp_path):
        setup = make_setup(pds_version="4")
        kernel_path = str(tmp_path / "fake.bds")
        product = self._make_product_stub(setup, "dsk", path=kernel_path)

        with patch(f"{_MODULE}.dsk_coverage", return_value=["2003T", "2023T"]) as mock_dsk:
            product.coverage()

        mock_dsk.assert_called_once()
        assert product.start_time == "2003T"

    def test_other_kernel_pds4_uses_mission_times(self, tmp_path):
        setup = make_setup(pds_version="4", mission_start="2005T", mission_finish="2025T")
        kernel_path = str(tmp_path / "fake.tls")
        product = self._make_product_stub(setup, "lsk", path=kernel_path)
        product.coverage()
        assert product.start_time == "2005T"
        assert product.stop_time == "2025T"

    def test_other_kernel_pds3_uses_na_times(self, tmp_path):
        setup = make_setup(pds_version="3")
        kernel_path = str(tmp_path / "fake.tls")
        product = self._make_product_stub(setup, "lsk", path=kernel_path)
        product.coverage()
        assert product.start_time == '"N/A"'
        assert product.stop_time == '"N/A"'

    def test_no_existing_label_triggers_computation(self, tmp_path):
        """When no XML label exists, coverage function is called (not skipped)."""
        setup = make_setup(pds_version="4")
        kernel_path = str(tmp_path / "no_label.bsp")
        # Ensure XML label does not exist
        product = self._make_product_stub(setup, "spk", path=kernel_path)

        with patch(f"{_MODULE}.spk_coverage", return_value=["1999T", "2019T"]) as mock_spk:
            product.coverage()

        mock_spk.assert_called_once()

    # TODO: This test shows that in the event of a label without coverage information,
    #       the `coverage` method will compute it from the kernel. But, is this a valid
    #       input label? Should the user be informed about this?
    def test_existing_label_without_coverage_info_triggers_computation(self, tmp_path):
        """When no XML label exists, coverage function is called (not skipped)."""
        setup = make_setup(pds_version="4")
        label_path = str(tmp_path / "fake.xml")
        kernel_path = str(tmp_path / "fake.bsp")

        with open(label_path, "w") as f:
            f.write("No_coverage_information_provided\n")

        # Ensure XML label does not exist
        product = self._make_product_stub(setup, "spk", path=kernel_path)

        with patch(f"{_MODULE}.spk_coverage", return_value=["1999T", "2019T"]) as mock_spk:
            product.coverage()

        mock_spk.assert_called_once()


# ===========================================================================
# TestCkKernelIds
# ===========================================================================

class TestCkKernelIds:
    """Tests for SpiceKernelProduct.ck_kernel_ids."""

    @staticmethod
    def _make_product_stub(path):
        product = SpiceKernelProduct.__new__(SpiceKernelProduct)
        product.path = path
        return product

    @pytest.mark.parametrize('ids, expected_str', [
        ([-100, -200, -300], '-300,-200,-100'),
        ([-99], '-99'),
        ([-300, -100, -200], '-300,-200,-100'),
        ([], '')
    ])
    def test_ck_kernel_ids(self, tmp_path, ids, expected_str):
        with patch(f"{_MODULE}.spiceypy.ckobj", return_value=ids):
            product = self._make_product_stub(path=tmp_path / "fake.bc")
            result = product.ck_kernel_ids()

        assert result == expected_str

# ===========================================================================
# TestIkKernelIds
# ===========================================================================

class TestIkKernelIds:
    """Tests for SpiceKernelProduct.ik_kernel_ids."""

    @staticmethod
    def _run_with_content(path, content):
        product = SpiceKernelProduct.__new__(SpiceKernelProduct)
        product.path = path / "fake.ti"

        m = mock_open(read_data=content)
        with patch("builtins.open", m):
            return product.ik_kernel_ids()

    def test_extracts_ids_from_begindata_section(self, tmp_path):
        content = (
            "\\begindata\n"
            "INS-12345_FOV_SHAPE = 'CIRCLE'\n"
            "\\begintext\n"
        )
        result = self._run_with_content(tmp_path, content)
        assert result == "-12345"

    def test_ignores_ids_outside_begindata(self, tmp_path):
        content = (
            "\\begintext\n"
            "INS-99999_COMMENT = 'ignored'\n"
            "\\begindata\n"
            "INS-11111_FOV = 1.0\n"
        )
        result = self._run_with_content(tmp_path, content)

        assert result == "-11111"

    def test_deduplicates_ids(self, tmp_path):
        content = (
            "\\begindata\n"
            "INS-55555_FOV_SHAPE = 'CIRCLE'\n"
            "INS-55555_FOV_SIZE = 1.0\n"
        )
        result = self._run_with_content(tmp_path, content)
        assert result == "-55555"

    def test_multiple_distinct_ids(self, tmp_path):
        content = (
            "\\begindata\n"
            "INS-11111_FOV = 1.0\n"
            "INS-22222_FOV = 2.0\n"
        )
        result = self._run_with_content(tmp_path, content)
        assert result == '-11111,-22222'

    def test_empty_file_returns_empty_string(self, tmp_path):
        result = self._run_with_content(tmp_path,"")
        assert result == ""

    def test_parse_bool_toggled_by_begintext(self, tmp_path):
        """IDs after begintext and before next begindata should be skipped."""
        content = (
            "\\begindata\n"
            "INS-11111_FOV = 1.0\n"
            "\\begintext\n"
            "INS-22222_IGNORE = 1\n"
            "\\begindata\n"
            "INS-33333_FOV = 1.0\n"
        )
        result = self._run_with_content(tmp_path, content)
        assert result == '-11111,-33333'


# ---------------------------------------------------------------------------
# Tests for EK kernel coverage handling (lines 318-327)
# ---------------------------------------------------------------------------

class TestSpiceKernelProductEKCoverage:
    """Test EK kernel coverage extraction and fallback behavior."""

    def test_ek_with_time_coverage_pds4(self, tmp_env):
        """Test EK kernel with valid time coverage in PDS4 mode (covers line 318-321).

        When an EK has time columns, ek_coverage returns actual times,
        which should be used directly.
        """
        setup = make_setup(
            pds_version="4",
            staging_directory=tmp_env["staging"],
            kernels_directory=[tmp_env["kernel_dir"]],
            working_directory=tmp_env["work"],
            date_format="infomod2",
            mission_start="2020-01-01T00:00:00Z",
            mission_finish="2025-12-31T23:59:59Z",
        )
        collection = make_collection()

        # Create EK file
        write_kernel_file(tmp_env, "test_events.bes")
        write_kernel_list(tmp_env, setup, "test_events.bes", "Test EK")

        # Mock all dependencies and ek_coverage
        with (
            patch(f"{_MODULE}.extension_to_type", return_value="ek"),
            patch(f"{_MODULE}.safe_make_directory"),
            patch(f"{_MODULE}.product_mapping", return_value="test_events.bes"),
            patch(f"{_MODULE}.shutil.copy2"),
            patch(f"{_MODULE}.ek_coverage") as mock_ek_cov,
            patch(f"{_MODULE}.Product.__init__", return_value=None),
        ):
            mock_ek_cov.return_value = [
                "2021-03-15T10:30:00.000Z",
                "2021-06-20T18:45:30.000Z"
            ]

            product = SpiceKernelProduct(setup, RunState(), "test_events.bes", collection)

            # Should use coverage from ek_coverage
            assert product.start_time == "2021-03-15T10:30:00.000Z"
            assert product.stop_time == "2021-06-20T18:45:30.000Z"
            mock_ek_cov.assert_called_once()


    @pytest.mark.parametrize("filename, description", [
        ("command_dict.bdb", "Command Dictionary EK"),
        ("events.ten", "Text Event Kernel"),
        ("eros_shape.bpe", "EROS Shape Model"),
    ])
    def test_ek_without_time_coverage_pds4_uses_mission_defaults(self, tmp_env, filename, description):
        """Test EK without time coverage uses mission defaults in PDS4 (covers line 318-327).

        When an EK has no time columns (returns ["", ""]), PDS4 mode should
        fall back to mission_start and mission_finish from setup.
        Tests various EK types: binary EK (.bdb), text event kernel (.ten), shape model (.bpe).
        """
        setup = make_setup(
            pds_version="4",
            staging_directory=tmp_env["staging"],
            kernels_directory=[tmp_env["kernel_dir"]],
            working_directory=tmp_env["work"],
            date_format="infomod2",
            mission_start="2020-01-01T00:00:00Z",
            mission_finish="2025-12-31T23:59:59Z",
        )
        collection = make_collection()

        write_kernel_file(tmp_env, filename)
        write_kernel_list(tmp_env, setup, filename, description)

        with (
            patch(f"{_MODULE}.extension_to_type", return_value="ek"),
            patch(f"{_MODULE}.safe_make_directory"),
            patch(f"{_MODULE}.product_mapping", return_value=filename),
            patch(f"{_MODULE}.shutil.copy2"),
            patch(f"{_MODULE}.ek_coverage") as mock_ek_cov,
            patch(f"{_MODULE}.Product.__init__", return_value=None),
        ):
            mock_ek_cov.return_value = ["", ""]

            product = SpiceKernelProduct(setup, RunState(), filename, collection)

            # Should use mission defaults
            assert product.start_time == "2020-01-01T00:00:00Z"
            assert product.stop_time == "2025-12-31T23:59:59Z"
            mock_ek_cov.assert_called_once()


    def test_ek_without_time_coverage_pds3_uses_na(self, tmp_env):
        """Test EK without time coverage uses "N/A" in PDS3 (covers line 318-325)."""
        setup = make_setup(
            pds_version="3",
            staging_directory=tmp_env["staging"],
            kernels_directory=[tmp_env["kernel_dir"]],
            working_directory=tmp_env["work"],
            date_format="maklabel",
            mission_start="2020-01-01T00:00:00Z",
            mission_finish="2025-12-31T23:59:59Z",
        )
        collection = make_collection()
        write_kernel_file(tmp_env, "activities.bdb")
        write_kernel_list(tmp_env, setup, "activities.bdb", "Activities EK")

        with (
            patch(f"{_MODULE}.extension_to_type", return_value="ek"),
            patch(f"{_MODULE}.safe_make_directory"),
            patch(f"{_MODULE}.product_mapping", return_value="activities.bdb"),
            patch(f"{_MODULE}.shutil.copy2"),
            patch(f"{_MODULE}.ek_coverage", return_value=["", ""]),
            patch(f"{_MODULE}.Product.__init__", return_value=None),
        ):
            product = SpiceKernelProduct(setup, RunState(), "activities.bdb", collection)
            assert product.start_time == '"N/A"'
            assert product.stop_time == '"N/A"'

    def test_ek_with_time_coverage_pds3(self, tmp_env):
        """Test EK with time coverage in PDS3 mode (covers line 318-321)."""
        setup = make_setup(
            pds_version="3",
            staging_directory=tmp_env["staging"],
            kernels_directory=[tmp_env["kernel_dir"]],
            working_directory=tmp_env["work"],
            date_format="maklabel",
        )
        collection = make_collection()
        write_kernel_file(tmp_env, "events.bes")
        write_kernel_list(tmp_env, setup, "events.bes", "Events EK")

        with (
            patch(f"{_MODULE}.extension_to_type", return_value="ek"),
            patch(f"{_MODULE}.safe_make_directory"),
            patch(f"{_MODULE}.product_mapping", return_value="events.bes"),
            patch(f"{_MODULE}.shutil.copy2"),
            patch(f"{_MODULE}.ek_coverage", return_value=["2010-07-12T00:00:00Z", "2010-07-19T23:59:59Z"]),
            patch(f"{_MODULE}.Product.__init__", return_value=None),
        ):
            product = SpiceKernelProduct(setup, RunState(), "events.bes", collection)
            assert product.start_time == "2010-07-12T00:00:00Z"
            assert product.stop_time == "2010-07-19T23:59:59Z"

    @pytest.mark.parametrize("date_format", ["infomod2", "maklabel"])
    def test_ek_coverage_uses_correct_date_format(self, tmp_env, date_format):
        """Test that ek_coverage is called with correct date_format parameter (covers line 319-320)."""
        setup = make_setup(
            pds_version="4",
            staging_directory=tmp_env["staging"],
            kernels_directory=[tmp_env["kernel_dir"]],
            working_directory=tmp_env["work"],
            date_format=date_format,
        )
        collection = make_collection()
        write_kernel_file(tmp_env, "test.bes")
        write_kernel_list(tmp_env, setup, "test.bes", "Test EK")

        with (
            patch(f"{_MODULE}.extension_to_type", return_value="ek"),
            patch(f"{_MODULE}.safe_make_directory"),
            patch(f"{_MODULE}.product_mapping", return_value="test.bes"),
            patch(f"{_MODULE}.shutil.copy2"),
            patch(f"{_MODULE}.ek_coverage") as mock_ek_cov,
            patch(f"{_MODULE}.Product.__init__", return_value=None),
        ):
            mock_ek_cov.return_value = ["2020-01-01T00:00:00.000Z", "2020-12-31T23:59:59.000Z"]
            product = SpiceKernelProduct(setup, RunState(), "test.bes", collection)

            call_args = mock_ek_cov.call_args
            assert call_args is not None
            assert call_args[0][0].endswith("test.bes")
            assert call_args[1]["date_format"] == date_format
            assert call_args[1]["system"] == "UTC"


    def test_ek_with_partial_coverage_not_empty(self, tmp_env):
        """Test that partial coverage (one empty) is NOT treated as empty (covers line 323)."""
        setup = make_setup(
            pds_version="4",
            staging_directory=tmp_env["staging"],
            kernels_directory=[tmp_env["kernel_dir"]],
            working_directory=tmp_env["work"],
            mission_start="2020-01-01T00:00:00Z",
            mission_finish="2025-12-31T23:59:59Z",
        )
        collection = make_collection()
        write_kernel_file(tmp_env, "partial.bes")
        write_kernel_list(tmp_env, setup, "partial.bes", "Partial coverage")

        with (
            patch(f"{_MODULE}.extension_to_type", return_value="ek"),
            patch(f"{_MODULE}.safe_make_directory"),
            patch(f"{_MODULE}.product_mapping", return_value="partial.bes"),
            patch(f"{_MODULE}.shutil.copy2"),
            patch(f"{_MODULE}.ek_coverage", return_value=["2021-01-01T00:00:00Z", ""]),
            patch(f"{_MODULE}.Product.__init__", return_value=None),
        ):
            product = SpiceKernelProduct(setup, RunState(), "partial.bes", collection)
            assert product.start_time == "2021-01-01T00:00:00Z"
            assert product.stop_time == ""


# ---------------------------------------------------------------------------
# SpiceKernelProduct.insert_label and its text / binary helpers
# ---------------------------------------------------------------------------

LABEL_CONTENT = "PDS_VERSION_ID = PDS3\nEND\n"
KERNEL_CONTENT = "KPL/SPK\n\\begintext\nsome content\n"
BIN_LABEL_CONTENT = "PDS_VERSION_ID = PDS3\nKERNEL_TYPE = SPK\nEND\n"


@pytest.fixture
def bare_product():
    """SpiceKernelProduct with __init__ skipped and a stubbed label."""
    product = SpiceKernelProduct.__new__(SpiceKernelProduct)
    product.name = "fake_kernel.bsp"
    product.path = "/fake/fake_kernel.bsp"
    product.label = MagicMock()
    product.label.name = "/fake/label.lbl"
    return product


def _open_factory(kernel_data=KERNEL_CONTENT, label_data=LABEL_CONTENT, written=None):
    """Return an open() side effect that serves different data per path."""
    def side_effect(path, mode="r", **_kwargs):
        data = label_data if "label" in str(path) else kernel_data
        m = mock_open(read_data=data)()
        if written is not None and mode == "w":
            m.write.side_effect = lambda s: written.append(s)
        return m
    return side_effect


class TestSpiceKernelProductInsertLabel:
    """Tests for SpiceKernelProduct.insert_label (the dispatcher)."""

    @pytest.mark.parametrize("name, expected_calls", [
        ("fake_kernel.bc", (0, 1)),
        ("fake_kernel.bsp", (0, 1)),
        ("fake_kernel.BSP", (0, 1)),
        ("fake_kernel.bpc", (0, 1)),
        ("fake_kernel.bes", (0, 1)),
        ("fake_kernel.bdb", (0, 1)),
        ("fake_kernel.bpe", (0, 1)),
        ("fake_kernel.bep", (0, 1)),
        ("fake_kernel.bds", (0, 1)),
        ("fake_kernel.ti", (1, 0)),
        ("fake_kernel.tf", (1, 0)),
        ("fake_kernel.tsc", (1, 0)),
        ("fake_kernel.tls", (1, 0)),
        ("fake_kernel.tpc", (1, 0)),
        ("fake_kernel.ten", (1, 0)),
        ("fake_kernel.orb", (1, 0)),
        ("fake_kernel.nrb", (1, 0)),
    ])
    def test_dispatches_on_extension(
            self, bare_product: SpiceKernelProduct, tmp_path: Path,
            name: str, expected_calls: tuple) -> None:
        """The extension picks the insertion: 'b' is binary, the rest text.

        A DAS kernel ('.bds') goes to the binary insertion and a text EK
        ('.ten') to the text one. The expected calls are the number of text
        and binary insertions, in that order.
        """
        # The product only has a name and a label file, nothing that says
        # what kind of kernel it is besides the extension.
        bare_product.name = name
        bare_product.label.name = str(tmp_path / "label.lbl")
        (tmp_path / "label.lbl").write_text(LABEL_CONTENT)

        # Replace both insertions with mocks so only the choice is observed.
        with patch.object(SpiceKernelProduct, "_insert_text_label") as text, \
             patch.object(SpiceKernelProduct, "_insert_binary_label") as binary:
            bare_product.insert_label()

        # Exactly one of the two insertions ran, and it was the expected one.
        actual_calls = (text.call_count, binary.call_count)
        assert actual_calls == expected_calls

    def test_logs_no_blank_line(self, bare_product, tmp_path, caplog):
        """insert_label() adds nothing to the log of the insertion it runs,
        not even a blank line after it."""
        bare_product.label.name = str(tmp_path / "label.lbl")
        (tmp_path / "label.lbl").write_text(LABEL_CONTENT)

        # The binary insertion is mocked, so any record comes from
        # insert_label() itself
        with patch.object(SpiceKernelProduct, "_insert_binary_label"):
            with caplog.at_level(logging.INFO):
                bare_product.insert_label()

        assert caplog.messages == []

    @pytest.mark.parametrize(
        "kernel_name", ["fake_kernel.ten", "fake_kernel.bsp"])
    @pytest.mark.parametrize("label_name", ["missing.lbl", "a_directory"])
    def test_raises_when_label_is_not_a_file(
            self, bare_product, spiceypy_mock, tmp_path, kernel_name,
            label_name):
        """No label file at label.name is a pipeline-ordering bug: fail
        clearly, before the kernel is opened, for both kernel flavours."""
        (tmp_path / "a_directory").mkdir()
        kernel = tmp_path / kernel_name
        kernel.write_text(KERNEL_CONTENT)
        bare_product.name = kernel_name
        bare_product.path = str(kernel)
        bare_product.label.name = str(tmp_path / label_name)

        with pytest.raises(NPBInternalError, match=re.escape(label_name)) as excinfo:
            bare_product.insert_label()

        assert kernel_name in str(excinfo.value)
        assert "does not exist" in str(excinfo.value)
        assert kernel.read_text() == KERNEL_CONTENT
        spiceypy_mock.dafopw.assert_not_called()


class TestSpiceKernelProductInsertTextLabel:
    """Tests for SpiceKernelProduct._insert_text_label."""

    def test_opens_label_for_reading(self, bare_product):
        """_insert_text_label opens the .lbl file at least once."""
        with patch("builtins.open", side_effect=_open_factory()) as mock_open_:
            bare_product._insert_text_label()

        opened = [str(c.args[0]) for c in mock_open_.call_args_list]
        assert any("label" in p for p in opened)

    def test_opens_kernel_file(self, bare_product):
        """_insert_text_label opens the kernel file at least once."""
        opened_modes = []

        def tracking_open(path, mode="r", **_kwargs):
            opened_modes.append((str(path), mode))
            return mock_open(read_data=KERNEL_CONTENT)()

        with patch("builtins.open", side_effect=tracking_open):
            bare_product._insert_text_label()

        kernel_opens = [p for p in opened_modes if "kernel" in p[0] or "bsp" in p[0]]
        assert len(kernel_opens) >= 1

    def test_raises_on_missing_kpl_header(self, bare_product):
        """NPBError is raised when the kernel lacks a KPL/ first line."""
        bad_kernel = "NOT_KPL\nsome data\n"

        with patch("builtins.open", side_effect=_open_factory(kernel_data=bad_kernel)):
            with pytest.raises(NPBError, match='architecture spec as first line.'):
                bare_product._insert_text_label()

    @pytest.mark.parametrize("kernel_data, expected, logs", [
        # Kernel does not have a label.
        ('KPL/SPK\n'
         '\\begintext\n'
         'some content\n',
         'KPL/SPK\n'
         '\n'
         '\\beginlabel\n'
         'PDS_VERSION_ID = PDS3\n'
         '\\endlabel\n'
         '\\begintext\n'
         'some content\n',
         ["-- Label inserted to text kernel."]),
        # Kernel does have a label (same label).
        ('KPL/SPK\n'
         '\n'
         '\\beginlabel\n'
         'PDS_VERSION_ID = PDS3\n'
         '\\endlabel\n'
         '\\begintext\n'
         'some content\n',
         'KPL/SPK\n'
         '\n'
         '\\beginlabel\n'
         'PDS_VERSION_ID = PDS3\n'
         '\\endlabel\n'
         '\\begintext\n'
         'some content\n',
         ["-- Updating label in kernel.",
          "-- Label inserted to text kernel."]),
        # Kernel does have a label (another label).
        ('KPL/SPK\n'
         '\n'
         '\\beginlabel\n'
         'PDS_VERSION_ID = WRONG_PDS_IDENTIFIER\n'
         'SOME_OTHER_KEY = WRONG_VALUE_TO_BE_REMOVED\n'
         '\\endlabel\n'
         '\\begintext\n'
         'some content\n',
         'KPL/SPK\n'
         '\n'
         '\\beginlabel\n'
         'PDS_VERSION_ID = PDS3\n'
         '\\endlabel\n'
         '\\begintext\n'
         'some content\n',
         ["-- Updating label in kernel.",
          "-- Label inserted to text kernel."]),
        # Kernel does not have an EOL character at the end of the file.
        ('KPL/SPK\n'
         '\\begintext\n'
         'some content',
         'KPL/SPK\n'
         '\n'
         '\\beginlabel\n'
         'PDS_VERSION_ID = PDS3\n'
         '\\endlabel\n'
         '\\begintext\n'
         'some content\n',
         ["-- Label inserted to text kernel."]),
        # Kernel does have empty blank lines at the end of the file.
        ('KPL/SPK\n'
         '\\begintext\n'
         'some content\n\n\n\n\n\n\n\n\n\n\n\n\n\n\n',
         'KPL/SPK\n'
         '\n'
         '\\beginlabel\n'
         'PDS_VERSION_ID = PDS3\n'
         '\\endlabel\n'
         '\\begintext\n'
         'some content\n',
         ["-- Label inserted to text kernel."]),
    ])
    def test_lines_written_to_kernel(self, bare_product, caplog, kernel_data, expected, logs):
        written = []

        with patch("builtins.open", side_effect=_open_factory(kernel_data=kernel_data,
                                                              written=written)):
            with caplog.at_level(logging.INFO):
                bare_product._insert_text_label()

        assert expected == "".join(written)
        assert caplog.messages == logs


@pytest.fixture
def spiceypy_mock():
    """Patch spiceypy inside the module under test."""
    with patch(f"{_MODULE}.spiceypy") as mock_spy:
        mock_spy.dafopw.return_value = 1
        yield mock_spy


@pytest.fixture
def extract_comment_mock():
    """Patch extract_comment to return an empty list by default."""
    with patch(f"{_MODULE}.extract_comment", return_value=[]) as mock_ec:
        yield mock_ec


class TestSpiceKernelProductInsertBinaryLabel:
    """Tests for SpiceKernelProduct._insert_binary_label."""

    def test_opens_label_file(self, bare_product, spiceypy_mock, extract_comment_mock):
        """_insert_binary_label reads the label file in text mode."""
        with patch("builtins.open", mock_open(read_data=BIN_LABEL_CONTENT)) as m:
            bare_product._insert_binary_label()

        m.assert_called_with("/fake/label.lbl", "r", encoding="utf-8")
        spiceypy_mock.dafopw.assert_called_once_with(bare_product.path)

    def test_comment_deleted_before_new_one_added(self, bare_product, spiceypy_mock, extract_comment_mock):
        """dafdc (delete) is called strictly before dafac (add)."""
        call_order = []
        spiceypy_mock.dafdc.side_effect = lambda h:    call_order.append("dafdc")
        spiceypy_mock.dafac.side_effect = lambda h, c: call_order.append("dafac")
        extract_comment_mock.return_value = ["existing line"]

        with patch("builtins.open", mock_open(read_data=BIN_LABEL_CONTENT)):
            bare_product._insert_binary_label()

        assert call_order == ["dafdc", "dafac"]

    def test_dafcls_called_on_completion(self, bare_product, spiceypy_mock, extract_comment_mock):
        """The DAF file handle is always closed after the label is written."""
        spiceypy_mock.dafopw.return_value = 99

        with patch("builtins.open", mock_open(read_data=BIN_LABEL_CONTENT)):
            bare_product._insert_binary_label()

        spiceypy_mock.dafcls.assert_called_once_with(99)

    @pytest.mark.parametrize("make_fail", [
        lambda spy, ec: setattr(ec, "side_effect", SpiceyPyError("spiceypy error")),
        lambda spy, ec: setattr(spy.dafdc, "side_effect", SpiceyPyError("spiceypy error")),
        lambda spy, ec: setattr(spy.dafac, "side_effect", SpiceyPyError("spiceypy error")),
    ], ids=["extract_comment", "dafdc", "dafac"])
    def test_dafcls_called_when_error_raised(self, bare_product, spiceypy_mock,
                                             extract_comment_mock, make_fail):
        """dafcls is called even when extract_comment, dafdc, or dafac raises.

        Parametrized over the three calls that run between dafopw and dafcls,
        each exercised in isolation, to confirm the DAF handle is always
        released no matter which one of them fails.
        """
        make_fail(spiceypy_mock, extract_comment_mock)

        with patch("builtins.open", mock_open(read_data=BIN_LABEL_CONTENT)):
            # _insert_binary_label is decorated with @spice_exception_handler,
            # which catches the SpiceyPyError and re-raises it as NPBError,
            # so NPBError is what actually escapes the call.
            with pytest.raises(NPBError):
                bare_product._insert_binary_label()

        # The correct handle value is already verified by
        # test_dafcls_called_on_completion on the success path.
        spiceypy_mock.dafcls.assert_called_once()

    @pytest.mark.parametrize('label, comments, expected', [
        # No comments in the binary kernel.
        ('PDS_VERSION_ID = PDS3\n'
         'KERNEL_TYPE = SPK\n'
         'END\n',
         [],
         ['\\beginlabel',
          'PDS_VERSION_ID = PDS3',
          'KERNEL_TYPE = SPK',
          '\\endlabel',
          ' ',
          ' ']),
        # Some comments in the binary kernel.
        ('PDS_VERSION_ID = PDS3\n'
         'KERNEL_TYPE = SPK\n'
         'END\n',
         ['First line of comments.',
          'Second line of comments.',],
         ['\\beginlabel',
          'PDS_VERSION_ID = PDS3',
          'KERNEL_TYPE = SPK',
          '\\endlabel',
          ' ',
          ' ',
          'First line of comments.',
          'Second line of comments.']),
        # Some comments in the binary kernel, starting with blank lines.
        ('PDS_VERSION_ID = PDS3\n'
         'KERNEL_TYPE = SPK\n'
         'END\n',
         ['', '', '', '',
          'First line of comments.',
          'Second line of comments.', ],
         ['\\beginlabel',
          'PDS_VERSION_ID = PDS3',
          'KERNEL_TYPE = SPK',
          '\\endlabel',
          ' ',
          ' ',
          'First line of comments.',
          'Second line of comments.']),
        # Some comments in the binary kernel, with empty lines between paragraphs.
        ('PDS_VERSION_ID = PDS3\n'
         'KERNEL_TYPE = SPK\n'
         'END\n',
         ['First line of comments.',
          '',
          'Second line of comments.', ],
         ['\\beginlabel',
          'PDS_VERSION_ID = PDS3',
          'KERNEL_TYPE = SPK',
          '\\endlabel',
          ' ',
          ' ',
          'First line of comments.',
          ' ',
          'Second line of comments.']),
        # Comment area of the binary kernel has already a label. Same label.
        # TODO: This is a bug. It should not add extra blank lines between the label and the comments.
        ('PDS_VERSION_ID = PDS3\n'
         'KERNEL_TYPE = SPK\n'
         'END\n',
         ['\\beginlabel',
          'PDS_VERSION_ID = PDS3',
          'KERNEL_TYPE = SPK',
          '\\endlabel',
          ' ',
          ' ',
          'First line of comments.'],
         ['\\beginlabel',
          'PDS_VERSION_ID = PDS3',
          'KERNEL_TYPE = SPK',
          '\\endlabel',
          ' ',
          ' ',
          ' ',
          ' ',
          'First line of comments.']),
        # Comment area of the binary kernel has already a label. Different label.
        # TODO: Same issue as previous test.
        ('PDS_VERSION_ID = PDS3\n'
         'KERNEL_TYPE = PCK\n'
         'END\n',
         ['\\beginlabel',
          'PDS_VERSION_ID = PDS3',
          'KERNEL_TYPE = SPK',
          '\\endlabel',
          ' ',
          ' ',
          'First line of comments.'],
         ['\\beginlabel',
          'PDS_VERSION_ID = PDS3',
          'KERNEL_TYPE = PCK',
          '\\endlabel',
          ' ',
          ' ',
          ' ',
          ' ',
          'First line of comments.']),

    ])
    def test_written_comment(self, bare_product, spiceypy_mock, extract_comment_mock, caplog,
                             label, comments, expected):
        """The comment passed to dafac includes both \\beginlabel and \\endlabel."""
        captured = []
        spiceypy_mock.dafac.side_effect = lambda _, c: captured.extend(c)
        extract_comment_mock.side_effect = lambda _, handle: comments

        with patch("builtins.open", mock_open(read_data=label)):
            with caplog.at_level(logging.INFO):
                bare_product._insert_binary_label()

        assert expected == captured
        assert caplog.messages == ["-- Label inserted to binary kernel."]
