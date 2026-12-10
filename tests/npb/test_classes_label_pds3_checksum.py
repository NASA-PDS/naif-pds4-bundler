"""Tests for the ChecksumPDS3Label class.

Two test classes are provided:

* TestChecksumPDS3LabelUnit  – pure unit tests that mock every external
  dependency (filesystem, PDSLabel.write_label, sibling modules).

* TestChecksumPDS3LabelIntegration – integration tests that exercise
  ChecksumPDS3Label together with the real PDSLabel.write_label() logic
  and the real template file, writing an actual label to a temp directory
  and asserting on its contents.
"""
import logging
from pathlib import Path
import textwrap
from unittest.mock import MagicMock, patch

import pytest

from pds.naif_pds4_bundler.classes.label.pds3_checksum import ChecksumPDS3Label


# ---------------------------------------------------------------------------
# Helpers – factories for the two collaborator mocks (setup & product)
# ---------------------------------------------------------------------------

def _make_setup(tmp_path: Path, *, pds_version: str = "3") -> MagicMock:
    """Return a fully-configured mock Setup object for PDS3 usage."""
    setup = MagicMock()
    setup.pds_version = pds_version
    setup.volume_id = "vg_0001"
    setup.mission_acronym = "vgr"
    setup.mission_name = "Voyager"
    setup.observer = "Voyager 1"
    setup.target = "Jupiter"
    setup.root_dir = str(tmp_path)
    setup.templates_directory = str(tmp_path / "templates")
    setup.staging_directory = str(tmp_path / "staging")
    setup.working_directory = str(tmp_path / "work")
    setup.args.diff = False
    setup.eol_pds3 = "\r\n"
    # args namespace expected by write_label
    setup.args.silent = True
    setup.args.verbose = False
    return setup


def _make_product(staging_dir: Path) -> MagicMock:
    """Return a mock Checksum product object."""
    product = MagicMock()
    product.creation_time = "2024-01-15T12:00:00"
    product.creation_date = "2024-01-15"
    product.record_bytes = 80
    product.file_records = 42
    product.bytes = 46          # path column width in template
    product.size = 3360
    product.checksum = "d41d8cd98f00b204e9800998ecf8427e"
    product.name = "checksum.tab"
    product.extension = "tab"
    # path used by write_label to derive the label filename
    product.path = str(staging_dir / "checksum.tab")
    return product


# ===========================================================================
# Class 1 – Unit tests (all external I/O is mocked)
# ===========================================================================

class TestChecksumPDS3Label:
    """Unit tests for ChecksumPDS3Label.

    Every collaborator (filesystem, write_label, PDSLabel.__init__) is
    mocked so that tests remain fast, isolated, and deterministic.
    """

    # ------------------------------------------------------------------
    # Fixture
    # ------------------------------------------------------------------

    @pytest.fixture()
    def label(self, tmp_path):
        """Return a ChecksumPDS3Label."""
        setup = _make_setup(tmp_path)
        staging = tmp_path / "staging"
        staging.mkdir(parents=True, exist_ok=True)
        product = _make_product(staging)

        product.setup = setup
        return ChecksumPDS3Label(product)

    # ------------------------------------------------------------------
    # Regular Tests
    # ------------------------------------------------------------------
    def test_attribute_assignments(self, tmp_path, label):
        """Every field the constructor populates on _label_fields, plus the
        derived destination filename, matches the mock product/setup."""
        # Preparation and execution both happen in the `label` fixture above.
        assert label._label_fields["VOLUME_ID"] == "VG_0001"
        assert label._label_fields["PRODUCT_CREATION_TIME"] == "2024-01-15T12:00:00"
        assert label._label_fields["RECORD_BYTES"] == "80"
        assert label._label_fields["FILE_RECORDS"] == "42"
        assert label._label_fields["BYTES"] == "46"

        # Verification: the destination path swaps '.tab' for '.lbl'.
        assert label.name == str(tmp_path / "staging" / "checksum.lbl")

    def test_template_path_uses_setup_directory(self, tmp_path, label):
        """Template path must be constructed from setup.templates_directory."""
        expected = str(
            Path(tmp_path / "templates")
            / "template_product_checksum_table.lbl"
        )
        assert label._template == expected

    def test_setup_and_product_reference_stored(self, tmp_path):
        setup = _make_setup(tmp_path)
        staging = tmp_path / "staging"
        staging.mkdir(parents=True, exist_ok=True)
        product = _make_product(staging)

        product.setup = setup
        label = ChecksumPDS3Label(product)
        assert label.setup == setup
        assert label.product == product

    def test_write_label_not_called_during_init(self, tmp_path):
        """Constructor must not write the label; the pipeline does."""
        setup = _make_setup(tmp_path)
        staging = tmp_path / "staging"
        staging.mkdir(parents=True, exist_ok=True)
        product = _make_product(staging)

        with patch("pds.naif_pds4_bundler.classes.label.label.PDSLabel.write_label",
                   autospec=True) as mock_write:
            product.setup = setup
            ChecksumPDS3Label(product)

        mock_write.assert_not_called()

    def test_is_instance_of_pds_label(self, label):
        """ChecksumPDS3Label must be a subclass of PDSLabel."""
        from pds.naif_pds4_bundler.classes.label.label import PDSLabel
        assert isinstance(label, PDSLabel)

    # ------------------------------------------------------------------
    # Edge cases
    # ------------------------------------------------------------------

    def test_volume_id_already_uppercase_unchanged(self, tmp_path):
        """If volume_id is already uppercase, VOLUME_ID must still match."""
        setup = _make_setup(tmp_path)
        setup.volume_id = "VG_0001"
        staging = tmp_path / "staging"
        staging.mkdir(parents=True, exist_ok=True)
        product = _make_product(staging)

        product.setup = setup
        instance = ChecksumPDS3Label(product)

        assert instance._label_fields["VOLUME_ID"] == "VG_0001"

    def test_zero_file_records(self, tmp_path):
        """RECORD_BYTES must tolerate a product with zero file records."""
        setup = _make_setup(tmp_path)
        staging = tmp_path / "staging"
        staging.mkdir(parents=True, exist_ok=True)
        product = _make_product(staging)
        product.file_records = 0

        product.setup = setup
        instance = ChecksumPDS3Label(product)

        assert instance._label_fields["FILE_RECORDS"] == "0"

    def test_creation_time_override_from_setup(self, tmp_path):
        """When setup.creation_date_time exists, PRODUCT_CREATION_TIME must
        reflect it (behavior inherited from PDSLabel.__init__)."""
        setup = _make_setup(tmp_path)
        setup.creation_date_time = "2099-12-31T23:59:59"
        staging = tmp_path / "staging"
        staging.mkdir(parents=True, exist_ok=True)
        product = _make_product(staging)

        product.setup = setup
        instance = ChecksumPDS3Label(product)

        # PDSLabel.__init__ sets PRODUCT_CREATION_TIME from setup when the
        # attribute exists; ChecksumPDS3Label then *overwrites* it with the
        # product value. Assert the child-class assignment wins.
        assert instance._label_fields["PRODUCT_CREATION_TIME"] == product.creation_time


# ===========================================================================
# Class 2 – Integration tests (real PDSLabel + real template)
# ===========================================================================

TEMPLATE_CONTENT = textwrap.dedent("""\
    PDS_VERSION_ID        = PDS3

    RECORD_TYPE           = "FIXED_LENGTH"
    FILE_RECORDS          = $FILE_RECORDS
    RECORD_BYTES          = $RECORD_BYTES

    ^TABLE                = "checksum.tab"

    VOLUME_ID             = "$VOLUME_ID"
    PRODUCT_NAME          = "MD5 CHECKSUM TABLE FOR VOLUME $VOLUME_ID"
    PRODUCT_CREATION_TIME = $PRODUCT_CREATION_TIME
    START_TIME            = "N/A"
    STOP_TIME             = "N/A"

    OBJECT     = TABLE
      INTERCHANGE_FORMAT = "ASCII"
      ROWS               = $FILE_RECORDS
      ROW_BYTES          = $RECORD_BYTES
      COLUMNS            = 2

      OBJECT     = COLUMN
        COLUMN_NUMBER = 1
        NAME          = "MD5_CHECKSUM"
        START_BYTE    = 1
        BYTES         = 32
        DATA_TYPE     = "CHARACTER"
        FORMAT        = "A32"
        DESCRIPTION   = "MD5 checksum presented as a 32-character string of
          hexadecimal digits (0-9,a-f)"
      END_OBJECT = COLUMN

      OBJECT     = COLUMN
        COLUMN_NUMBER = 2
        NAME          = "FILE_SPECIFICATION_NAME"
        START_BYTE    = 35
        BYTES         = $BYTES
        DATA_TYPE     = "CHARACTER"
        FORMAT        = "A$BYTES"
        DESCRIPTION   = "File name and path from the volume root"
      END_OBJECT = COLUMN

    END_OBJECT = TABLE

    END
""")


class TestChecksumPDS3LabelIntegration:
    """Integration tests for ChecksumPDS3Label + PDSLabel + template.

    These tests instantiate the real class (without patching write_label)
    and assert on the content of the label file written to a temp directory.

    External I/O that is *unrelated* to label writing (logging, compare) is
    still mocked to keep the tests self-contained.
    """

    def test_context_from_product_attribute_is_false(self):
        """Pins _context_from_product to PDSLabel's inherited default: this
        class does not override it, so it must stay False."""
        assert ChecksumPDS3Label._context_from_product is False

    def test_trailing_blank_log_attribute_is_true(self):
        """Pins _trailing_blank_log to PDSLabel's inherited default: this
        class does not override it, so it must stay True."""
        assert ChecksumPDS3Label._trailing_blank_log is True

    # ------------------------------------------------------------------
    # Fixtures
    # ------------------------------------------------------------------

    @pytest.fixture()
    def env(self, tmp_path):
        """Set up a realistic directory tree and write the template."""
        templates_dir = tmp_path / "templates"
        staging_dir = tmp_path / "staging"
        templates_dir.mkdir()
        staging_dir.mkdir()

        # Write the template the class will read.
        template_path = templates_dir / "template_product_checksum_table.lbl"
        template_path.write_text(TEMPLATE_CONTENT, encoding="utf-8")

        setup = _make_setup(tmp_path)
        # Make staging_directory point at our staging dir so write_label
        # can call Path(label_name).relative_to(setup.staging_directory).
        setup.staging_directory = str(staging_dir)
        setup.eol_pds3 = "\r\n"   # CRLF, as 'Setup' sets it for PDS3 labels.

        product = _make_product(staging_dir)

        return {
            "tmp_path": tmp_path,
            "templates_dir": templates_dir,
            "staging_dir": staging_dir,
            "setup": setup,
            "product": product,
            "label_path": staging_dir / "checksum.lbl",
        }

    # ------------------------------------------------------------------
    # 1. File creation
    # ------------------------------------------------------------------

    def test_label_file_is_created(self, env):
        """The label is written with every line padded to the record
        length of 80 bytes, CRLF included."""
        setup = env["setup"]
        product = env["product"]

        product.setup = setup

        ChecksumPDS3Label(product).write_label()

        assert env["label_path"].exists()

        expected_label = (
            'PDS_VERSION_ID        = PDS3                                                  \r\n'
            '                                                                              \r\n'
            'RECORD_TYPE           = "FIXED_LENGTH"                                        \r\n'
            'FILE_RECORDS          = 42                                                    \r\n'
            'RECORD_BYTES          = 80                                                    \r\n'
            '                                                                              \r\n'
            '^TABLE                = "checksum.tab"                                        \r\n'
            '                                                                              \r\n'
            'VOLUME_ID             = "VG_0001"                                             \r\n'
            'PRODUCT_NAME          = "MD5 CHECKSUM TABLE FOR VOLUME VG_0001"               \r\n'
            'PRODUCT_CREATION_TIME = 2024-01-15T12:00:00                                   \r\n'
            'START_TIME            = "N/A"                                                 \r\n'
            'STOP_TIME             = "N/A"                                                 \r\n'
            '                                                                              \r\n'
            'OBJECT     = TABLE                                                            \r\n'
            '  INTERCHANGE_FORMAT = "ASCII"                                                \r\n'
            '  ROWS               = 42                                                     \r\n'
            '  ROW_BYTES          = 80                                                     \r\n'
            '  COLUMNS            = 2                                                      \r\n'
            '                                                                              \r\n'
            '  OBJECT     = COLUMN                                                         \r\n'
            '    COLUMN_NUMBER = 1                                                         \r\n'
            '    NAME          = "MD5_CHECKSUM"                                            \r\n'
            '    START_BYTE    = 1                                                         \r\n'
            '    BYTES         = 32                                                        \r\n'
            '    DATA_TYPE     = "CHARACTER"                                               \r\n'
            '    FORMAT        = "A32"                                                     \r\n'
            '    DESCRIPTION   = "MD5 checksum presented as a 32-character string of       \r\n'
            '      hexadecimal digits (0-9,a-f)"                                           \r\n'
            '  END_OBJECT = COLUMN                                                         \r\n'
            '                                                                              \r\n'
            '  OBJECT     = COLUMN                                                         \r\n'
            '    COLUMN_NUMBER = 2                                                         \r\n'
            '    NAME          = "FILE_SPECIFICATION_NAME"                                 \r\n'
            '    START_BYTE    = 35                                                        \r\n'
            '    BYTES         = 46                                                        \r\n'
            '    DATA_TYPE     = "CHARACTER"                                               \r\n'
            '    FORMAT        = "A46"                                                     \r\n'
            '    DESCRIPTION   = "File name and path from the volume root"                 \r\n'
            '  END_OBJECT = COLUMN                                                         \r\n'
            '                                                                              \r\n'
            'END_OBJECT = TABLE                                                            \r\n'
            '                                                                              \r\n'
            'END                                                                           \r\n')

        # Compared as bytes, so that padding and line ends are checked as
        # they are on disk.
        assert env["label_path"].read_bytes() == expected_label.encode("utf-8")

    def test_write_label_emits_trailing_blank_log(self, env, caplog):
        """Contrast case for SpiceKernelPDS3Label's suppression test: this
        class does not override _trailing_blank_log, so the real, inherited
        write_label() must still emit its trailing blank log line."""
        setup = env["setup"]
        product = env["product"]

        product.setup = setup

        # Construction logs nothing, so any blank line captured here comes
        # from write_label() itself.
        with caplog.at_level(logging.INFO):
            ChecksumPDS3Label(product).write_label()

        # The gated call is logging.info(""); caplog records it as "".
        assert caplog.messages.count("") == 1

    # ------------------------------------------------------------------
    # 7. write_label returns the relative label path
    # ------------------------------------------------------------------

    def test_write_label_returns_label_path(self, env):
        """write_label returns the label path relative to staging."""

        setup = env["setup"]
        product = env["product"]
        product.setup = setup

        written_path = ChecksumPDS3Label(product).write_label()

        assert written_path == "checksum.lbl"

    # ------------------------------------------------------------------
    # 8. Line padding to the checksum table's record length
    # ------------------------------------------------------------------

    @pytest.mark.parametrize("template_line, record_bytes, expected", [
        pytest.param("AB", 10, "AB" + " " * 6 + "\r\n",
                     id="shorter-than-record"),
        pytest.param("A" * 8, 10, "A" * 8 + "\r\n",
                     id="exactly-padded-width"),
        pytest.param("A" * 12, 10, "A" * 12 + "\r\n",
                     id="longer-than-record"),
        pytest.param("", 10, " " * 8 + "\r\n",
                     id="blank-line"),
        pytest.param("RECORD_TYPE = FIXED_LENGTH", 80,
                     "RECORD_TYPE = FIXED_LENGTH" + " " * 52 + "\r\n",
                     id="realistic-record-length"),
    ])
    def test_write_label_pads_each_line_to_record_width(
            self, env: dict, template_line: str, record_bytes: int,
            expected: str) -> None:
        """Each line of the checksum label is padded with spaces up to the
        record length minus 2, and then gets its CRLF. A line already that
        wide, or wider, is written as it is."""
        # A one-line template, and a checksum table whose rows are
        # 'record_bytes' long.
        template = env["templates_dir"] / "template_product_checksum_table.lbl"
        template.write_text(template_line + "\n", encoding="utf-8")
        env["product"].record_bytes = record_bytes
        env["product"].setup = env["setup"]

        # Write the label.
        ChecksumPDS3Label(env["product"]).write_label()

        # The padded text plus the CRLF fills one row of the table. Bytes are
        # compared so the line ending is checked as well.
        assert env["label_path"].read_bytes() == expected.encode("utf-8")
