"""Unit tests for PDS3DocumentProduct class."""
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pds.naif_pds4_bundler.classes.product import PDS3DocumentProduct
from pds.naif_pds4_bundler.classes.product.product_pds3 import PDS3Product

# ---------------------------------------------------------------------------
# Helpers / shared fixtures
# ---------------------------------------------------------------------------

# Get the directory where the data is located.
DATA = Path(__file__).parent.parent / "naif_pds4_bundler" / "data" / "msl" / "mslsp_1000"


@pytest.fixture
def mock_setup():
    """Minimal mock setup object with attributes needed to avoid crashes."""
    setup = MagicMock()
    setup.args.diff = "diff"
    setup.bundle_directory = "/mock/bundle"
    setup.working_directory = "/mock/work"
    setup.volume_id = "FakeVOL_419"
    return setup


@pytest.fixture
def mock_product():
    product = MagicMock(spec=PDS3DocumentProduct)
    product.path = DATA / "catalog" / "release.cat"
    product.name = "release.cat"

    product.setup = MagicMock()
    product.setup.release = "025"
    product.setup.release_date = "2020-12-04"
    return product


# ---------------------------------------------------------------------------
# Patch targets (relative to where PDS3DocumentProduct imports things)
# ---------------------------------------------------------------------------

MODULE = "pds.naif_pds4_bundler.classes.product"
PRODUCT_INIT_PATH = f"{MODULE}.product.Product.__init__"
DERIVE_PATH = f"{MODULE}.product.Product.derive_file_attributes"
VALIDATE_PATH = f"{MODULE}.product_pds3doc.PDS3DocumentProduct._validate"
COMPARE_FILES_PATH = f"{MODULE}.product_pds3doc.compare_files"


# ---------------------------------------------------------------------------
# PDSDocumentProduct.__init__ (pds_version 3)
# ---------------------------------------------------------------------------

class TestPDS3DocumentProductInit:
    """Tests for __init__ and _validate with pds_version == '3'."""

    # __init__
    def test_new_product_when_files_differ(
            self, monkeypatch, mock_setup, fake_product_init):
        """Test that when compare_files returns True, product is marked as new."""

        monkeypatch.setattr(PRODUCT_INIT_PATH, fake_product_init)
        monkeypatch.setattr(DERIVE_PATH, lambda *_: None)
        monkeypatch.setattr(VALIDATE_PATH, lambda _: None)

        # Force compare_files to return True (files differ)
        monkeypatch.setattr(COMPARE_FILES_PATH, lambda *args: True)

        product = PDS3DocumentProduct(mock_setup, str(Path("/path/FakeVOL_419/doc.txt")))

        assert product.name == "doc.txt"
        assert product.new_product is True

    def test_not_new_product_when_files_match(
            self, monkeypatch, mock_setup, fake_product_init):
        """Test that when compare_files returns False, product is marked as not new."""

        monkeypatch.setattr(PRODUCT_INIT_PATH, fake_product_init)
        monkeypatch.setattr(DERIVE_PATH, lambda *_: None)
        mock_validate = MagicMock()
        monkeypatch.setattr(VALIDATE_PATH, mock_validate)

        # Force compare_files to return False (files are the same)
        monkeypatch.setattr(COMPARE_FILES_PATH, lambda *args: False)

        product = PDS3DocumentProduct(mock_setup, str(Path("/path/FakeVOL_419/doc.txt")))

        assert product.name == "doc.txt"
        assert product.new_product is False
        mock_validate.assert_not_called()

    # _validate
    def test_validate_cat_success(self, mock_product, caplog):
        """Test validation for a catalog file when the required string is found."""

        mock_product.name = "kitty.cat"

        with caplog.at_level(logging.INFO):
            PDS3DocumentProduct._validate(mock_product)

        expected = [
            (logging.INFO, ""),
            (logging.INFO, "-- The following string:"),
            (logging.INFO, "   2020-12-04"),
            (logging.INFO, "   Is present in: kitty.cat"),
            (logging.INFO, ""),
        ]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected

    def test_validate_cat_success_2(self, mock_product, caplog):
        """Test validation for release.cat when the required string is found."""

        with caplog.at_level(logging.INFO):
            PDS3DocumentProduct._validate(mock_product)

        expected = [
            (logging.INFO, ""),
            (logging.INFO, "-- The following string:"),
            (logging.INFO, '   RELEASE_ID                      = "0025"'),
            (logging.INFO, "   Is present in: release.cat"),
            (logging.INFO, ""),
            (logging.INFO, "-- The following string:"),
            (logging.INFO, "   RELEASE_DATE                    = 2020-12-04"),
            (logging.INFO, "   Is present in: release.cat"),
            (logging.INFO, ""),
            (logging.INFO, "-- The following string:"),
            (logging.INFO, '   RELEASE_PARAMETER_TEXT          = "&RELEASE_ID=0025"'),
            (logging.INFO, "   Is present in: release.cat"),
            (logging.INFO, ""),
        ]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected

    def test_validate_release_fail(self, mocker, caplog):
        """Test validation for a catalog file when the required string is not found."""

        inputs = \
        (""""OBJECT                          = DATA_SET_RELEASE"
            "DATA_SET_ID                     = "MSL-M-SPICE-6-V1.0""
            "RELEASE_DATE                    = 2026-04-19"
            "RELEASE_MEDIUM                  = "ONLINE DISK STORAGE""
            "PRODUCT_TYPE                    = "SPICE_KERNELS""
            "ARCHIVE_STATUS                  = "LOCALLY ARCHIVED""
            "DISTRIBUTION_TYPE               = "MSL-SPICE""
            "DATA_PROVIDER_NAME              = "JPL-NAIF""
            "DESCRIPTION                     = "Mock Description""
            "END_OBJECT                      = DATA_SET_RELEASE""""")

        mock_file = mocker.mock_open(read_data=inputs)
        mocker.patch("builtins.open", mock_file)

        mock_file.name = "release.cat"
        mock_file.path = "release.cat"
        mock_file.setup = MagicMock()
        mock_file.setup.release = "0333"
        mock_file.setup.release_date = "2099-01-01"

        with caplog.at_level(logging.INFO):
            PDS3DocumentProduct._validate(mock_file)

        expected = [
            (logging.INFO,    ""),
            (logging.WARNING, "-- The following string:"),
            (logging.WARNING, '   RELEASE_ID                      = "00333"'),
            (logging.WARNING, "   Is not present in: release.cat"),
            (logging.INFO,    ""),
            (logging.WARNING, "-- The following string:"),
            (logging.WARNING, "   RELEASE_DATE                    = 2099-01-01"),
            (logging.WARNING, "   Is not present in: release.cat"),
            (logging.INFO,    ""),
            (logging.WARNING, "-- The following string:"),
            (logging.WARNING, '   RELEASE_PARAMETER_TEXT          = "&RELEASE_ID=00333"'),
            (logging.WARNING, "   Is not present in: release.cat"),
            (logging.INFO,    ""),
        ]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected


# ---------------------------------------------------------------------------
# PDS3DocumentProduct hierarchy
# ---------------------------------------------------------------------------

def test_archive_path_comes_from_the_pds3_base(tmp_path) -> None:
    """The archive path of a PDS3 document inside the volume directory
    starts below that directory, even if 'pds_version' says '4'. The
    document is a PDS3 product.
    """
    # A document built without running its constructor, inside a PDS3 volume
    # directory. The setup claims PDS4, which would send the fallback of
    # Product to look for '<acronym>_spice' instead.
    setup = SimpleNamespace(pds_version='4', volume_id='mslsp_1000',
                            mission_acronym='msl')
    product = PDS3DocumentProduct.__new__(PDS3DocumentProduct)
    product.setup = setup
    product._registered_path = str(
        tmp_path / 'mslsp_1000' / 'catalog' / 'release.cat')

    # Ask for the archive path.
    archive_path = product.archive_path

    # The path was cut at 'mslsp_1000', so the PDS3 base class answered and
    # the setup was not consulted.
    assert archive_path == Path('catalog', 'release.cat')
    assert issubclass(PDS3DocumentProduct, PDS3Product)
