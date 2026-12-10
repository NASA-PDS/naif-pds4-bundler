"""
Tests for PDSLabel class.
"""

import os
from pathlib import Path
from typing import Callable, cast, Type
from unittest.mock import call, mock_open

import pytest

from pds.naif_pds4_bundler.classes.label.label import PDSLabel
from pds.naif_pds4_bundler.classes.label.pds3_label import PDS3Label
from pds.naif_pds4_bundler.classes.label.pds4_label import PDS4Label

# Patch targets — resolved to where the names are looked up inside label.py
_PATCH_ADD_CR = "pds.naif_pds4_bundler.classes.label.label.add_carriage_return"
_PATCH_COMPARE = "pds.naif_pds4_bundler.classes.label.label.compare_files"
# Path.glob/Path.exists are patched on the class itself (not label.py's
# namespace) since `Path` is a class object, not a rebindable function
# reference -- patching it here affects every Path instance, including
# the ones _find_prior_version_label/_pick_val_label construct internally.
_PATCH_PATH_GLOB = "pathlib.Path.glob"
_PATCH_PATH_EXISTS = "pathlib.Path.exists"


# ---------------------------------------------------------------------------
# Shared builder helpers
# ---------------------------------------------------------------------------
# make_context_products/make_bundle/make_collection/make_product/
# make_setup_pds4 live in conftest.py's label_test_helpers fixture, shared
# with test_classes_label_pds4.py. Only the PDS3-flavored setup builder is
# specific to this file.

def _make_setup_pds3(label_test_helpers, **kwargs):
    setup = label_test_helpers.make_setup_pds4(**kwargs)
    setup.pds_version = "3"
    return setup


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def setup_pds4(label_test_helpers):
    return label_test_helpers.make_setup_pds4()


@pytest.fixture
def setup_pds3(label_test_helpers):
    return _make_setup_pds3(label_test_helpers)


@pytest.fixture
def product(label_test_helpers):
    return label_test_helpers.make_product()


# ===========================================================================
# PDSLabel.__init__
# ===========================================================================

class TestPDSLabelInit:
    """Covers PDSLabel.__init__ – version-agnostic branches only.

    The pds_version-gated behavior this class used to cover (XML_MODEL,
    PDS4_MISSION_NAME/PDS4_OBSERVER_NAME, END_OF_LINE, MISSIONS/OBSERVERS/
    TARGETS, and the context_products lookup) now lives on PDS4Label; see
    test_classes_label_pds4.py::TestPDS4LabelInit.
    """

    @pytest.fixture(autouse=True)
    def _label_extension(self, monkeypatch):
        # PDSLabel is instantiated bare here (no PDS3Label/PDS4Label), but
        # __init__ now needs _label_extension to derive self.name.
        monkeypatch.setattr(PDSLabel, "_label_extension", ".xml", raising=False)

    def test_uses_setup_creation_date_time(self, setup_pds4, product):
        """setup has creation_date_time"""
        setup_pds4.creation_date_time = "2023-06-15T12:00:00"
        product.setup = setup_pds4
        label = PDSLabel(product)

        # These are template-substitution fields, not plain attributes.
        assert label._label_fields["PRODUCT_CREATION_TIME"] == "2023-06-15T12:00:00"
        assert label._label_fields["PRODUCT_CREATION_DATE"] == "2023-06-15"
        assert label._label_fields["PRODUCT_CREATION_YEAR"] == "2023"

    def test_uses_product_creation_date(self, setup_pds4, product):
        """setup does NOT have creation_date_time → use product's dates"""
        product.setup = setup_pds4
        label = PDSLabel(product)
        assert label._label_fields["PRODUCT_CREATION_TIME"] == "2024-01-01T00:00:00"
        assert label._label_fields["PRODUCT_CREATION_DATE"] == "2024-01-01"
        assert label._label_fields["PRODUCT_CREATION_YEAR"] == "2024"

    def test_non_kernel_class_builds_from_setup(self, setup_pds4, product):
        """class is NOT one of the excluded kernel classes then
        build missions/observers/targets from setup"""
        product.setup = setup_pds4
        label = PDSLabel(product)
        assert "TestMission" in label.missions
        assert "TestObserver" in label.observers
        assert "TestTarget" in label.targets

    @pytest.mark.parametrize(
        ["context_from_product", "expect_product_source"],
        [(True, True), (False, False)],
        ids=["context_from_product-True-uses-product", "context_from_product-False-uses-setup"],
    )
    def test_context_from_product_selects_source(
        self, setup_pds4, product, context_from_product, expect_product_source
    ):
        """_context_from_product must select which side missions/observers/
        targets come from -- proven by making product and setup values
        differ, so a regression that reads the wrong source fails visibly."""
        product.setup = setup_pds4
        product.missions = ["ProductMission"]
        product.observers = ["ProductObserver"]
        product.targets = ["ProductTarget"]

        cls = cast(
            Type[PDSLabel],
            type("Label", (PDSLabel,), {"_context_from_product": context_from_product}),
        )
        label = object.__new__(cls)
        PDSLabel.__init__(label, product)

        if expect_product_source:
            assert label.missions == product.missions
            assert label.observers == product.observers
            assert label.targets == product.targets
        else:
            assert label.missions == [setup_pds4.mission_name]
            assert label.observers == [setup_pds4.observer]
            assert label.targets == [setup_pds4.target]

    # NOTE: PDS4_MISSION_NAME/PDS4_OBSERVER_NAME (and the non-list-wrapping
    #       bug affecting them) are PDS4-only; see
    #       test_classes_label_pds4.py::TestPDS4LabelInit for those two cases.
    #       The list-wrapping of self.missions/self.observers itself is
    #       version-agnostic and stays covered below and via the pds3 cases.

    def test_pds4_secondary_targets_non_list_wrapped(self, setup_pds4, product):
        setup_pds4.secondary_targets = 'SingleTarget'
        product.setup = setup_pds4
        label = PDSLabel(product)
        assert label.targets == ['TestTarget', 'SingleTarget']

    def test_pds3_secondary_missions_non_list_wrapped(self, setup_pds3, product):
        setup_pds3.secondary_missions = "SingleMission"
        product.setup = setup_pds3
        label = PDSLabel(product)
        assert label.missions == ['TestMission', 'SingleMission']
        assert not hasattr(label, 'PDS4_MISSION_NAME')

    def test_pds3_secondary_observers_non_list_wrapped(self, setup_pds3, product):
        setup_pds3.secondary_observers = 'SingleObserver'
        product.setup = setup_pds3
        label = PDSLabel(product)
        assert label.observers == ['TestObserver', 'SingleObserver']
        assert not hasattr(label, 'PDS4_OBSERVER_NAME')

    def test_pds3_secondary_targets_non_list_wrapped(self, setup_pds3, product):
        setup_pds3.secondary_targets = 'SingleTarget'
        product.setup = setup_pds3
        label = PDSLabel(product)
        assert label.targets == ['TestTarget', 'SingleTarget']

    def test_pds4_secondary_missions_list(self, setup_pds4, product):
        setup_pds4.secondary_missions = ["MissionB", "MissionC"]
        product.setup = setup_pds4
        label = PDSLabel(product)
        assert label.missions == ['TestMission', "MissionB", "MissionC"]

    def test_pds4_secondary_observers_list(self, setup_pds4, product):
        setup_pds4.secondary_observers = ["ObsB", "ObsC"]
        product.setup = setup_pds4
        label = PDSLabel(product)
        assert label.observers == ['TestObserver', "ObsB", "ObsC"]

    def test_pds4_secondary_targets_list(self, setup_pds4, product):
        setup_pds4.secondary_targets = ["TargetB", "TargetC"]
        product.setup = setup_pds4
        label = PDSLabel(product)
        assert label.targets == ['TestTarget', "TargetB", "TargetC"]

    def test_pds3_secondary_missions_list(self, setup_pds3, product):
        setup_pds3.secondary_missions = ["MissionB", "MissionC"]
        product.setup = setup_pds3
        label = PDSLabel(product)
        assert label.missions == ['TestMission', "MissionB", "MissionC"]

    def test_pds3_secondary_observers_list(self, setup_pds3, product):
        setup_pds3.secondary_observers = ["ObsB", "ObsC"]
        product.setup = setup_pds3
        label = PDSLabel(product)
        assert label.observers == ['TestObserver', "ObsB", "ObsC"]

    def test_pds3_secondary_targets_list(self, setup_pds3, product):
        setup_pds3.secondary_targets = ["TargetB", "TargetC"]
        product.setup = setup_pds3
        label = PDSLabel(product)
        assert label.targets == ['TestTarget', "TargetB", "TargetC"]


# ===========================================================================
# PDSLabel._resolve_template
# ===========================================================================

class TestPDSLabelResolveTemplate:
    """Covers PDSLabel._resolve_template."""

    @pytest.mark.parametrize("templates_directory, template_name, expected", [
        pytest.param("/work/templates", "template_bundle.xml",
                     "/work/templates/template_bundle.xml",
                     id="plain-directory"),
        pytest.param("/work/templates/", "template_bundle.xml",
                     "/work/templates/template_bundle.xml",
                     id="directory-with-trailing-slash"),
        pytest.param("/work/templates", "template_collection_misc.lbl",
                     "/work/templates/template_collection_misc.lbl",
                     id="other-template-name"),
    ])
    def test_template_is_joined_to_templates_directory(
            self, setup_pds4, templates_directory: str, template_name: str,
            expected: str) -> None:
        """The template name is looked up inside 'templates_directory' of
        the setup, and the full path comes back as a string, with a single
        separator between the directory and the name."""
        # A label that only knows its setup, since nothing else is needed to
        # locate a template.
        setup_pds4.templates_directory = templates_directory
        label = object.__new__(PDSLabel)
        label.setup = setup_pds4

        # Resolve the template.
        template = label._resolve_template(template_name)

        # The result is a plain string, not a Path. The expected value goes
        # through Path so that it uses the separator of the platform.
        assert template == str(Path(expected))


# ===========================================================================
# PDSLabel._derive_name
# ===========================================================================

class TestPDSLabelDeriveName:
    """Covers how PDSLabel._derive_name builds the label name from the
    product path."""

    @pytest.mark.parametrize(
        "product_path, extension, label_extension, expected", [
            pytest.param("/staging/maven_v001.bc", "bc", ".xml",
                         "/staging/maven_v001.xml",
                         id="pds4-label"),
            pytest.param("/staging/maven_v001.bc", "bc", ".lbl",
                         "/staging/maven_v001.lbl",
                         id="pds3-label"),
            pytest.param("/staging/v1.2/maven.v1.bc", "bc", ".xml",
                         "/staging/v1.2/maven.v1.xml",
                         id="dots-in-directory-and-name"),
            pytest.param("/staging//maven_v001.bc", "bc", ".xml",
                         "/staging//maven_v001.xml",
                         id="double-slash-kept"),
            pytest.param("/x/a.bc.dir/f.bc", "bc", ".xml",
                         "/x/a.bc.dir/f.xml",
                         id="product-extension-in-directory"),
            pytest.param("/x/a.xml.dir/f.bc", "bc", ".xml",
                         "/x/a.xml.dir/f.xml",
                         id="label-extension-in-directory"),
            pytest.param("/staging/bundle.xml", "xml", ".xml",
                         "/staging/bundle.xml",
                         id="bundle-label-unchanged"),
        ])
    def test_name_is_built_from_the_file_suffix(
            self, label_test_helpers, product_path: str, extension: str,
            label_extension: str, expected: str) -> None:
        """The label name is the product path with its file suffix swapped
        for the label extension. Dots elsewhere in the path do not matter,
        and a path that already ends in the label extension, as the bundle
        label's does, is kept as it is."""
        # A label that only knows its product and its own extension, since
        # nothing else is needed to work out the name.
        product = label_test_helpers.make_product()
        product.path = product_path
        product.extension = extension
        label = object.__new__(PDSLabel)
        label.product = product
        label._label_extension = label_extension

        # Work out the name.
        name = label._derive_name()

        # Only the suffix of the file name was touched.
        assert name == expected


# ===========================================================================
# PDSLabel.write_label
# ===========================================================================

class TestPDSLabelWriteLabel:
    """Covers PDSLabel.write_label and PDSLabel._derive_name – all branches."""

    @pytest.fixture
    def label_for(self, label_test_helpers):
        """Factory fixture: builds a bare label ready for write_label or
        _derive_name.

        Built directly off PDSLabel, with _label_extension/_eol assigned as
        plain instance attributes — decoupled from PDS3Label/PDS4Label. The
        coupling between those subclasses' real properties and write_label
        is covered separately by the integration tests in
        test_classes_label_pds3.py/test_classes_label_pds4.py.
        """
        def _build(
            pds_version="4",
            label_name_has_ext=False,
            is_checksum=False,
            has_inventory=False,
            diff=False,
            is_pds3_kernel=False,
        ):
            setup = (label_test_helpers.make_setup_pds4() if pds_version == "4"
                    else _make_setup_pds3(label_test_helpers))
            setup.args.diff = diff
            setup.pds_version = pds_version

            product = label_test_helpers.make_product()

            if label_name_has_ext:
                ext = ".xml" if pds_version == "4" else ".lbl"
                product.path = f"/staging/bundle{ext}"
                product.extension = ext.lstrip(".")
            elif has_inventory:
                product.path = "/staging/inventory_collection.bc"
            else:
                product.path = "/staging/test_kernel.bc"
                product.extension = "bc"

            # is_pds3_kernel only matters for write_label's unrelated
            # "suppress trailing log line" check, via the real
            # _trailing_blank_log attribute (not a class-name match).
            namespace = {"_trailing_blank_log": False} if is_pds3_kernel else {}
            cls = cast(Type[PDSLabel], type("Label", (PDSLabel,), namespace))
            label = object.__new__(cls)
            # __init__ never runs, so write_label() needs this set by hand.
            label._label_fields = {}
            label.setup = setup
            label.product = product
            label._template = "/tmpl/template.xml"
            label._label_extension = ".xml" if pds_version == "4" else ".lbl"
            label._eol = "\r\n"
            label.name = label._derive_name()

            if is_checksum:
                label.__class__ = type("ChecksumLabelClass", (PDSLabel,), {})
                label.name = f"/staging{os.sep}checksum.lbl"
                product.path = label.name
                label._template = "/tmpl/template.lbl"
                product.extension = "lbl"
                product.record_bytes = 80

            return label
        return _build

    @staticmethod
    def _run_write(label, mocker, template_content="Line with $name\n"):
        mocker.patch("builtins.open", mock_open(read_data=template_content))
        mocker.patch(_PATCH_ADD_CR, side_effect=lambda line, eol: line + "\n")
        mocker.patch.object(Path, "relative_to", return_value=Path("rel/path"))
        return label.write_label()

    def test_pds4_writes_xml_label(self, label_for, mocker):
        """A PDS4 label is written as XML and write_label returns its path."""

        label = label_for(pds_version="4")

        # relative_to is mocked, so the returned path is the mocked one.
        written_path = self._run_write(label, mocker)

        assert label.name.endswith(".xml")
        assert written_path == str(Path("rel/path"))

    def test_derive_name_pds4_uses_xml_extension(self, label_for):
        """A PDS4 label swaps the product's own extension for '.xml' when
        working out its destination filename."""
        # A PDS4 label built from a plain product path (no existing '.xml'
        # extension, no 'inventory' in the name).
        label = label_for(pds_version="4")

        # Work out the destination filename.
        derived_name = label._derive_name()

        # The extension was swapped to '.xml'.
        assert derived_name.endswith(".xml")

    def test_derive_name_pds3_uses_lbl_extension(self, label_for):
        """A PDS3 label swaps the product's own extension for '.lbl' when
        working out its destination filename."""
        # Same as the PDS4 case above, but for PDS3.
        label = label_for(pds_version="3")

        # Work out the destination filename.
        derived_name = label._derive_name()

        # The extension was swapped to '.lbl'.
        assert derived_name.endswith(".lbl")

    def test_derive_name_label_ext_already_in_path_uses_path_directly(self, label_for):
        """When the product's path already ends in the label's own
        extension (the bundle label's case), it is used as-is instead of
        trying to swap an extension that isn't there."""
        # A product path that already ends in '.xml', the way the bundle
        # label's readme product does.
        label = label_for(pds_version="4", label_name_has_ext=True)

        # Work out the destination filename.
        derived_name = label._derive_name()

        # The original path came through untouched.
        assert "bundle" in derived_name

    def test_derive_name_keeps_inventory_prefix(self, label_for):
        """A generic label keeps the 'inventory_' token of the product path;
        only the inventory labels drop it, in their own classes."""
        # A product path containing 'inventory_'.
        label = label_for(has_inventory=True)

        # Work out the destination filename.
        derived_name = label._derive_name()

        # The 'inventory_' token is still there.
        assert derived_name == "/staging/inventory_collection.xml"

    def test_write_label_uses_self_name_verbatim(self, label_for, mocker):
        """write_label() must open self.name as given, not recompute it --
        proven by giving it a name that deliberately differs from what
        _derive_name() would produce."""
        # Build a label, then overwrite its name with a value _derive_name()
        # would never produce for this product.
        label = label_for(pds_version="4")
        label.name = "/staging/custom_name.xml"
        mock_open_fn = mocker.patch("builtins.open",
                                    mock_open(read_data="Line with $name\n"))
        mocker.patch(_PATCH_ADD_CR, side_effect=lambda line, eol: line + "\n")
        mocker.patch.object(Path, "relative_to", return_value=Path("rel/path"))

        # Write the label.
        label.write_label()

        # The file was opened at the custom path, proving write_label()
        # trusted self.name instead of recomputing it.
        mock_open_fn.assert_any_call(
            "/staging/custom_name.xml", "w+", encoding='utf-8', newline='')

    @pytest.mark.parametrize("line", [
        pytest.param("text", id="plain-text"),
        pytest.param("", id="empty-line"),
        pytest.param("  indented", id="leading-spaces"),
        pytest.param("with $KEY", id="unreplaced-key"),
    ])
    def test_format_line_leaves_the_line_unchanged(self, line: str) -> None:
        """A generic label has nothing to add to a line, so the hook that
        runs on every line before its line end is added returns it as it
        is."""
        # A label that needs no setup, since the hook does not read any.
        label = object.__new__(PDSLabel)

        # Run the hook.
        formatted = label._format_line(line)

        # Not even the spaces at the ends were touched.
        assert formatted == line

    def test_write_label_runs_format_line_on_every_line(
            self, label_for, mocker):
        """Each line of the template goes through the hook of the label,
        and what the hook returns is what is written."""
        # A label whose hook wraps the line in brackets.
        label = label_for()
        label.__class__ = type(
            "BracketedLabel", (type(label),),
            {"_format_line": lambda self, line: f"[{line}]"})
        mock_file = mocker.patch(
            "builtins.open", mock_open(read_data="one\ntwo\n"))
        mocker.patch(_PATCH_ADD_CR, side_effect=lambda line, eol: line + "\n")
        mocker.patch.object(Path, "relative_to", return_value=Path("c"))

        # Write the label.
        label.write_label()

        # Both lines were bracketed before being written.
        written = [c.args[0] for c in mock_file().write.call_args_list]
        assert written == ["[one]\n", "[two]\n"]

    @pytest.mark.parametrize("template_line", [
        pytest.param("short", id="short-line"),
        pytest.param("", id="empty-line"),
    ])
    def test_write_label_does_not_pad_by_file_name(
            self, label_for, mocker, template_line: str) -> None:
        """A generic label is not padded, even when its file is called
        'checksum.lbl' and its product has a record length; the padding
        belongs to the PDS3 checksum label."""
        # A generic label named 'checksum.lbl', whose product has a record
        # length of 80.
        label = label_for(pds_version="3", is_checksum=True)
        mock_file = mocker.patch(
            "builtins.open", mock_open(read_data=template_line + "\n"))
        mocker.patch(_PATCH_ADD_CR, side_effect=lambda line, eol: line + "\n")
        mocker.patch.object(Path, "relative_to", return_value=Path("c"))

        # Write the label.
        label.write_label()

        # The line was written as it came from the template.
        written = [c.args[0] for c in mock_file().write.call_args_list]
        assert written == [template_line + "\n"]

    def test_diff_true_calls_compare(self, label_for, mocker):
        label = label_for(diff=True)
        mock_cmp = mocker.patch.object(label, "compare")
        mocker.patch("builtins.open", mock_open(read_data=""))
        mocker.patch(_PATCH_ADD_CR, side_effect=lambda line, eol: line + "\n")
        mocker.patch.object(Path, "relative_to", return_value=Path("r"))
        label.write_label()
        mock_cmp.assert_called_once()

    @pytest.mark.parametrize(
        ["is_pds3_kernel", "expected_empty_calls"],
        [(True, 0), (False, 1)],
        ids=["trailing_blank_log-False-suppresses",
             "trailing_blank_log-True-default-emits"],
    )
    def test_trailing_blank_log_gates_log_info(
        self, label_for, mocker, is_pds3_kernel, expected_empty_calls
    ):
        """_trailing_blank_log (False for SpiceKernelPDS3Label, True by
        default elsewhere) must gate the trailing logging.info('') call."""
        label = label_for(is_pds3_kernel=is_pds3_kernel)
        mock_log = mocker.patch("pds.naif_pds4_bundler.classes.label.label.logging.info")
        mocker.patch("builtins.open", mock_open(read_data=""))
        mocker.patch(_PATCH_ADD_CR, side_effect=lambda line, eol: line + "\n")
        mocker.patch.object(Path, "relative_to", return_value=Path("r"))
        label.write_label()
        empty_calls = [c for c in mock_log.call_args_list if c == call("")]
        assert len(empty_calls) == expected_empty_calls

    def test_silent_mode_suppresses_print(self, label_for, mocker):
        label = label_for()
        label.setup.args.silent = True
        mock_print = mocker.patch("builtins.print")
        mocker.patch("builtins.open", mock_open(read_data=""))
        mocker.patch(_PATCH_ADD_CR, side_effect=lambda line, eol: line + "\n")
        mocker.patch.object(Path, "relative_to", return_value=Path("r"))
        label.write_label()
        mock_print.assert_not_called()


# ===========================================================================
# PDSLabel.write_label -- line endings of the written file
# ===========================================================================

class TestWriteLabelLineEndings:
    """Checks the exact bytes that write_label() puts on disk."""

    @pytest.fixture
    def make_label(self, label_test_helpers,
                   tmp_path: Path) -> Callable[[type, bytes], PDSLabel]:
        """Return a function that builds a label ready to be written."""

        def _make_label(label_cls: type, template: bytes) -> PDSLabel:
            # Both PDS versions end their lines in CRLF. The writer does not
            # read 'pds_version', so the PDS4 settings serve for both.
            setup = label_test_helpers.make_setup_pds4(
                staging_directory=str(tmp_path), eol_pds3="\r\n")
            setup.args.silent = True

            # The label is written next to this product, inside 'tmp_path'.
            product = label_test_helpers.make_product()
            product.path = str(tmp_path / "product.tab")
            product.setup = setup

            # Saved as bytes, so that no platform changes its line ends.
            template_path = tmp_path / "template"
            template_path.write_bytes(template)

            label = label_cls(product)
            label._template = str(template_path)
            label._label_fields["VALUE"] = "TEST"

            return label

        return _make_label

    @pytest.mark.parametrize("label_cls", [PDS3Label, PDS4Label])
    @pytest.mark.parametrize("template", [
        pytest.param(b"NAME = $VALUE   \n\nEND\n", id="lf-template"),
        pytest.param(b"NAME = $VALUE   \r\n\r\nEND\r\n", id="crlf-template"),
    ])
    def test_every_line_ends_in_crlf(
            self, make_label: Callable[[type, bytes], PDSLabel],
            label_cls: type, template: bytes) -> None:
        """A PDS3 or PDS4 label ends every line in CRLF, whether its template
        uses LF or CRLF, and drops the spaces at the end of a line."""
        # A label whose template has a field followed by spaces, an empty
        # line and a closing line.
        label = make_label(label_cls, template)

        # Write the label to disk.
        label.write_label()

        # Read as bytes, so that the line ends are compared as written.
        assert Path(label.name).read_bytes() == b"NAME = TEST\r\n\r\nEND\r\n"

    @pytest.mark.parametrize("label_cls", [PDS3Label, PDS4Label])
    @pytest.mark.parametrize("value", [
        pytest.param("one\ntwo\n", id="lf-value"),
        pytest.param("one\r\ntwo\r\n", id="crlf-value"),
    ])
    def test_multiline_value_lines_end_in_crlf(
            self, make_label: Callable[[type, bytes], PDSLabel],
            label_cls: type, value: str) -> None:
        """A field value of several lines that ends with a line break, using LF
        or CRLF, is written with CRLF at the end of every line."""
        # A label whose field is filled with two lines of text.
        label = make_label(label_cls, b"NAME = $VALUE\nEND\n")
        label._label_fields["VALUE"] = value

        # Write the label to disk.
        label.write_label()

        # The two lines of the value and the closing line stay apart.
        assert Path(label.name).read_bytes() == b"NAME = one\r\ntwo\r\nEND\r\n"

    @pytest.mark.parametrize("label_cls", [PDS3Label, PDS4Label])
    def test_lf_label_has_no_cr(
            self, make_label: Callable[[type, bytes], PDSLabel],
            label_cls: type) -> None:
        """A label set to end its lines in LF has no CR, even if its template
        and its field value use CRLF."""
        # A label with CRLF everywhere in its input, set to be written with
        # LF. Each PDS version reads its own setting, so both are changed.
        label = make_label(label_cls, b"NAME = $VALUE\r\nEND\r\n")
        label._label_fields["VALUE"] = "one\r\ntwo\r\n"
        label.setup.eol_pds3 = "\n"
        label.setup.eol_pds4 = "\n"

        # Write the label to disk.
        label.write_label()

        # Only LF is left at the end of each line.
        assert Path(label.name).read_bytes() == b"NAME = one\ntwo\nEND\n"


# ===========================================================================
# PDSLabel.compare
# ===========================================================================

class TestPDSLabelCompare:
    """Covers PDSLabel.compare – all three fallback levels and success path."""

    @pytest.fixture
    def label_for(self, label_test_helpers):
        """Factory fixture: builds a bare label ready for compare."""

        def _build(collection_name="spice_kernels", label_name_part="kernel"):
            setup = label_test_helpers.make_setup_pds4()
            setup.args.diff = "html"
            product = label_test_helpers.make_product()
            product.collection.name = collection_name
            product.name = "kernel.bc"
            product.extension = "bc"
            label = PDSLabel.__new__(PDSLabel)
            label.setup = setup
            label.product = product
            label.name = str(Path(f"/staging/spice_kernels/ck/{label_name_part}.xml"))
            return label

        return _build

    @staticmethod
    def _level1_hit(hit):
        """Return a side_effect callable that simulates finding a prior-version
        label in the level-1 while loop, then cleanly exits that loop.
        """
        call_count = [0]

        def _side_effect(_):
            call_count[0] += 1
            if call_count[0] == 1:
                return [hit]  # i=1: val_label recorded, match_flag stays True
            else:
                return []  # i=2: match_flag=False -> while exits

        return _side_effect

    # ------------------------------------------------------------------
    # Level 1 success: a prior-version label is found.
    # The while loop runs once per character in the filename.  We use a
    # callable side_effect that returns [] for all prefix calls except the
    # last valid one, where it returns the hit, then [] to exit the loop.
    # ------------------------------------------------------------------
    def test_level1_found_calls_compare_files(self, label_for, mocker):
        label = label_for()
        hit = "/bundle/spice_kernels/ck/kernel.xml"
        mock_cmp = mocker.patch(_PATCH_COMPARE)
        mocker.patch(_PATCH_PATH_GLOB, side_effect=self._level1_hit(hit))
        label.compare()
        mock_cmp.assert_called_once()

    # ------------------------------------------------------------------
    # Level 1 no match → level 2 succeeds. _pick_val_label issues at most
    # one Path.glob call now (the exact-name glob became a .exists()
    # check), so each level-2/level-3 success case needs at most one
    # Path.glob mock plus (except for "bundle", which never checks
    # existence) one Path.exists mock.
    # ------------------------------------------------------------------
    @pytest.mark.parametrize(
        ["collection_name", "label_name_part", "name_override", "glob_return", "needs_exists"],
        [
            (
                "spice_kernels", "collection", f"/staging/spice_kernels{os.sep}collection_label.xml",
                [Path("/bundle/spice_kernels/ck/inventory_coll.bc")], True,
            ),
            (
                "spice_kernels", "bundle", str(Path("/staging/bundle_label.xml")),
                [Path("/bundle/bundle_v1.xml")], False,
            ),
            ("spice_kernels", "kernel", None, [Path("/bundle/kern.bc")], True),
            (
                "miscellaneous", "orbnum", f"/staging/miscellaneous/orb{os.sep}orbnum.xml",
                [Path("/bundle/misc/orb/old.bc")], True,
            ),
        ],
        ids=["collection-label", "bundle-label", "generic-label", "miscellaneous-appends-subdir"],
    )
    def test_level2_succeeds(
        self, label_for, mocker, collection_name, label_name_part, name_override, glob_return, needs_exists
    ):
        mock_cmp = mocker.patch(_PATCH_COMPARE)
        label = label_for(collection_name=collection_name, label_name_part=label_name_part)
        if name_override:
            label.name = name_override
        # level-1 miss, then level-2's _pick_val_label pattern glob
        mocker.patch(_PATCH_PATH_GLOB, side_effect=[[], glob_return])
        if needs_exists:
            mocker.patch(_PATCH_PATH_EXISTS, return_value=True)
        label.compare()
        mock_cmp.assert_called_once()

    # ------------------------------------------------------------------
    # Level 1 & 2 both fail → level 3 (InSight test data) succeeds.
    # ------------------------------------------------------------------
    @pytest.mark.parametrize(
        ["collection_name", "label_name_part", "name_override", "glob_return", "needs_exists"],
        [
            (
                "spice_kernels", "kernel", None,
                [Path("/root/data/insight_spice/spice_kernels/ck/insight_ck.bc")], True,
            ),
            (
                "spice_kernels", "kernel", f"/staging/spice_kernels{os.sep}collection_label.xml",
                [Path("/insight/ck/inv_coll.bc")], True,
            ),
            (
                "spice_kernels", "kernel", str(Path("/staging/bundle_label.xml")),
                [Path("/insight/bundle_v1.xml")], False,
            ),
            (
                "miscellaneous", "orbnum", f"/staging/miscellaneous/orb{os.sep}orbnum.xml",
                [Path("/root/data/insight_spice/miscellaneous/orb/insight.bc")], True,
            ),
        ],
        ids=["fallback-insight-data", "collection-label", "bundle-label", "miscellaneous-appends-subdir"],
    )
    def test_level3_succeeds(
        self, label_for, mocker, collection_name, label_name_part, name_override, glob_return, needs_exists
    ):
        mock_cmp = mocker.patch(_PATCH_COMPARE)
        label = label_for(collection_name=collection_name, label_name_part=label_name_part)
        if name_override:
            label.name = name_override
        # level-1 miss, level-2's _pick_val_label pattern glob empty, level-3 hit
        mocker.patch(_PATCH_PATH_GLOB, side_effect=[[], [], glob_return])
        if needs_exists:
            mocker.patch(_PATCH_PATH_EXISTS, return_value=True)
        label.compare()
        mock_cmp.assert_called_once()

    # ------------------------------------------------------------------
    # All three levels fail → nothing compared, no exception raised
    # ------------------------------------------------------------------
    def test_all_levels_fail_no_exception(self, label_for, mocker):
        mock_cmp = mocker.patch(_PATCH_COMPARE)
        mocker.patch(_PATCH_PATH_GLOB, return_value=[])
        label_for().compare()
        mock_cmp.assert_not_called()

    # ------------------------------------------------------------------
    # Level 1: miscellaneous collection adds product-type sub-directory
    # ------------------------------------------------------------------
    def test_level1_miscellaneous_collection(self, label_for, mocker):
        mocker.patch(_PATCH_COMPARE)
        label = label_for(collection_name="miscellaneous", label_name_part="orbnum")
        label.name = f"/staging/miscellaneous/orb{os.sep}orbnum.xml"
        hit = "/bundle/misc/orb/old_orbnum.xml"
        mocker.patch(_PATCH_PATH_GLOB, side_effect=self._level1_hit(hit))
        label.compare()

    # ------------------------------------------------------------------
    # Level 1: collection name is neither spice_kernels nor miscellaneous
    #           → no subdirectory appended
    # ------------------------------------------------------------------
    def test_level1_other_collection_no_subdir(self, label_for, mocker):
        mocker.patch(_PATCH_COMPARE)
        label = label_for(collection_name="document")
        label.name = f"/staging/document{os.sep}spiceds.xml"
        hit = "/bundle/document/spiceds_v1.xml"
        mocker.patch(_PATCH_PATH_GLOB, side_effect=self._level1_hit(hit))
        label.compare()

    # ------------------------------------------------------------------
    # Level 1: "collection" appears in the label filename → no sub-dir added
    # ------------------------------------------------------------------
    def test_level1_collection_in_label_filename(self, label_for, mocker):
        mocker.patch(_PATCH_COMPARE)
        label = label_for(
            collection_name="spice_kernels",
            label_name_part="collection_inventory",
        )
        label.name = f"/staging/spice_kernels{os.sep}collection_inventory.xml"
        hit = "/bundle/ck/old_collection_inventory.xml"
        mocker.patch(_PATCH_PATH_GLOB, side_effect=self._level1_hit(hit))
        label.compare()

    # ------------------------------------------------------------------
    # Level 2 finds a product candidate but no label file exists for it
    # on disk (candidate.exists() is False) → falls through to level 3,
    # which succeeds.
    # ------------------------------------------------------------------
    def test_level2_missing_candidate_falls_through_to_level3(self, label_for, mocker):
        mock_cmp = mocker.patch(_PATCH_COMPARE)
        mocker.patch(_PATCH_PATH_GLOB, side_effect=[
            [],  # level-1: miss
            [Path("/bundle/spice_kernels/ck/kern.bc")],  # level-2: val_products found...
            [Path("/root/data/insight_spice/spice_kernels/ck/insight_ck.bc")],  # level-3: val_products
        ])
        mocker.patch(_PATCH_PATH_EXISTS, side_effect=[False, True])  # ...but candidate missing; level-3 has one
        label_for().compare()
        mock_cmp.assert_called_once()

    # ------------------------------------------------------------------
    # Level 3 finds a product candidate but no label file exists for it
    # either → the raise is caught by level-3's own except, and
    # compare_files is never called.
    # ------------------------------------------------------------------
    def test_level3_missing_candidate_suppressed_by_except(self, label_for, mocker):
        mock_cmp = mocker.patch(_PATCH_COMPARE)
        mocker.patch(_PATCH_PATH_GLOB, side_effect=[
            [],  # level-1: miss
            [],  # level-2: val_products empty -> raises, falls to level-3
            [Path("/root/data/insight_spice/spice_kernels/ck/insight_ck.bc")],  # level-3: val_products
        ])
        mocker.patch(_PATCH_PATH_EXISTS, return_value=False)  # level-3 candidate also missing
        label_for().compare()
        mock_cmp.assert_not_called()


# ===========================================================================
# PDSLabel._val_label_directory / _pick_val_label / _find_* — direct tests
# ===========================================================================
# The TestPDSLabelCompare tests above only exercise these through compare(),
# by controlling glob.glob's call sequence. That pins compare()'s overall
# behavior but never calls the extracted helpers directly, so it doesn't
# prove each one is independently correct in isolation. These tests call
# them directly instead.

class TestPDSLabelCompareHelpers:
    """Direct calls to the fallback-strategy helpers extracted from compare()."""

    @pytest.fixture
    def label_for_helper(self, label_test_helpers):
        """Factory fixture: builds a bare label ready for compare().

        Duplicated from TestPDSLabelCompare rather than inherited via
        subclassing, since subclassing a pytest test class would cause its
        tests to be collected and re-run a second time under this class.
        """

        def _build(collection_name="spice_kernels", label_name_part="kernel", subdir="ck"):
            setup = label_test_helpers.make_setup_pds4()
            setup.args.diff = "html"
            product = label_test_helpers.make_product()
            product.collection.name = collection_name
            product.name = "kernel.bc"
            product.extension = "bc"
            label = PDSLabel.__new__(PDSLabel)
            label.setup = setup
            label.product = product
            label.name = str(Path(f"/staging/{collection_name}/{subdir}/{label_name_part}.xml"))
            return label

        return _build

    @staticmethod
    def _glob_matching_prefix(hit):
        """Return a side_effect callable that mimics real Path.glob semantics
        for the prefix-shrinking loop in _find_prior_version_label: `hit` is
        returned only while its filename still starts with the requested
        prefix (extracted from the f"{prefix}*.xml" pattern), and an empty
        list otherwise. Unlike a fixed return_value/side_effect that ignores
        the pattern argument, this ties the mock's answer to what a real
        directory listing would actually contain for `hit`'s filename --
        the match set can only shrink as the prefix grows, never flip from
        empty back to non-empty, matching the invariant the loop itself
        relies on (see the comment above the loop in label.py).
        """
        hit_name = Path(hit).name

        def _side_effect(pattern):
            prefix = pattern[: -len("*.xml")]
            return [hit] if hit_name.startswith(prefix) else []

        return _side_effect

    @staticmethod
    def _level1_hit(hit):
        """Return a side_effect callable that simulates finding a prior-version
        label in the level-1 while loop, then cleanly exits that loop.
        """
        call_count = [0]

        def _side_effect(_):
            call_count[0] += 1
            if call_count[0] == 1:
                return [hit]
            else:
                return []

        return _side_effect

    # -- _val_label_directory ------------------------------------------

    @pytest.mark.parametrize(
        ["collection_name", "name_override", "expected"],
        [
            (
                "spice_kernels",
                None,
                Path("/bundle/test_spice", "spice_kernels", "ck"),
            ),
            (
                "miscellaneous",
                str(Path("/staging/miscellaneous/orb/orbnum.xml")),
                Path("/bundle/test_spice", "miscellaneous", "orb"),
            ),
            (
                "document",
                None,
                Path("/bundle/test_spice", "document"),
            ),
            (
                "spice_kernels",
                str(Path("/staging/spice_kernels/collection.xml")),
                Path("/bundle/test_spice", "spice_kernels"),
            ),
        ],
        ids=[
            "spice_kernels-appends-subdir",
            "miscellaneous-appends-subdir",
            "other-collection-no-subdir",
            "collection-in-name-suppresses-subdir",
        ],
    )
    def test_val_label_directory(self, label_for_helper, collection_name, name_override, expected):
        label = label_for_helper(collection_name=collection_name)
        if name_override:
            label.name = name_override
        result = label._val_label_directory(Path("/bundle/test_spice"))
        assert result == expected

    # -- _pick_val_label: branch selection, unified substring-of-basename
    #    matching rule (used by both the similar-type and InSight-fallback
    #    call sites). Real product names embed "collection"/"bundle" as a
    #    basename prefix (e.g. "collection_spice_kernels_v001.xml",
    #    "bundle_insight_spice_v009.xml"), never as a standalone path
    #    component, so the match must be substring-based to work at all. --

    @pytest.mark.parametrize(
        ["name", "val_label_path", "glob_pattern", "glob_return", "expected"],
        [
            (
                f"/staging/spice_kernels{os.sep}collection_spice_kernels_v001.xml",
                Path("/insight/ck/"),
                "*.bc",
                [Path("/insight/ck/inventory_old.bc")],
                Path("/insight/ck/old.xml"),
            ),
            (
                f"/staging{os.sep}bundle_insight_spice_v009.xml",
                Path("/insight/"),
                "bundle_*.xml",
                [Path("/insight/bundle_v1.xml")],
                Path("/insight/bundle_v1.xml"),
            ),
            (
                f"/staging/ck{os.sep}kernel.xml",
                Path("/bundle/ck/"),
                "*.bc",
                [Path("/bundle/ck/kernel.v01.bc")],
                Path("/bundle/ck/kernel.v01.xml"),
                # Also a regression case for the .split(".")[0] truncation
                # bug: the stem must keep everything but the final
                # extension, not just the text before the first dot.
            ),
            (
                # A directory literally named "collection" must NOT trigger
                # the collection branch -- only the basename is checked, not
                # the full path. The basename here ("label.xml") has no
                # "collection" substring, so this falls through to else.
                f"/staging{os.sep}collection{os.sep}label.xml",
                Path("/insight/ck/"),
                "*.bc",
                [Path("/insight/ck/kernel.bc")],
                Path("/insight/ck/kernel.xml"),
            ),
            (
                # Known, accepted trade-off of substring matching: "bundle"
                # is a substring of "unbundled_data.xml" (from "unbundled"),
                # so this still triggers the bundle branch even though the
                # file is not actually a bundle label. This is the price of
                # a rule that must also match real names like
                # "bundle_insight_spice_v009.xml". The bundle branch is
                # checked first and returns immediately, so it never checks
                # candidate.exists() either -- max(matches) is the answer.
                f"/staging/spice_kernels{os.sep}unbundled_data.xml",
                Path("/insight/ck/"),
                "bundle_*.xml",
                [Path("/insight/ck/bundle_v2.xml")],
                Path("/insight/ck/bundle_v2.xml"),
            ),
        ],
        ids=[
            "collection-branch-realistic-name",
            "bundle-branch-realistic-name",
            "else-branch-multidot-stem",
            "collection-directory-without-basename-match-falls-to-else",
            "bundle-substring-collision-is-accepted-trade-off",
        ],
    )
    def test_pick_val_label_branch_selection(
        self, label_for_helper, mocker, name, val_label_path, glob_pattern, glob_return, expected
    ):
        label = label_for_helper()
        label.name = name
        mocker.patch.object(label, "_val_label_directory", return_value=val_label_path)
        mock_glob = mocker.patch(_PATCH_PATH_GLOB, return_value=glob_return)
        mocker.patch(_PATCH_PATH_EXISTS, return_value=True)
        result = label._pick_val_label(Path("/unused"))
        assert result == expected
        mock_glob.assert_called_once_with(glob_pattern)

    # -- _pick_val_label: failure paths ---------------------------------
    # The three no-match sites: bundle's own glob comes up empty, the shared
    # path's val_products glob comes up empty (can't call max()), or the
    # shared path derives a candidate that doesn't exist on disk.

    @pytest.mark.parametrize(
        ["name", "val_label_path", "glob_return", "exists_return"],
        [
            (f"/staging{os.sep}bundle_insight_spice_v009.xml", Path("/insight/"), [], False),
            (f"/staging/ck{os.sep}kernel.xml", Path("/bundle/ck/"), [], False),
            (
                f"/staging/ck{os.sep}kernel.xml",
                Path("/bundle/ck/"),
                [Path("/bundle/ck/kernel.v01.bc")],
                False,
            ),
        ],
        ids=[
            "bundle-branch-glob-empty",
            "shared-branch-val-products-empty",
            "shared-branch-candidate-missing",
        ],
    )
    def test_pick_val_label_returns_none_when_no_match(
        self, label_for_helper, mocker, name, val_label_path, glob_return, exists_return
    ):
        label = label_for_helper()
        label.name = name
        mocker.patch.object(label, "_val_label_directory", return_value=val_label_path)
        mocker.patch(_PATCH_PATH_GLOB, return_value=glob_return)
        mocker.patch(_PATCH_PATH_EXISTS, return_value=exists_return)
        assert label._pick_val_label(Path("/unused")) is None

    # -- _find_prior_version_label ---------------------------------------

    def test_find_prior_version_label_returns_hit(self, label_for_helper, mocker):
        """"kernel_old.xml" shares the "kernel" prefix (i=1..6) with the
        label being generated ("kernel.xml") but diverges at i=7 ("kernel."
        vs "kernel_"), so the loop matches for a while, then the first miss
        at i=7 triggers `break` -- exercising the loop's early-exit branch.
        """
        label = label_for_helper()
        hit = "/bundle/spice_kernels/ck/kernel_old.xml"
        mocker.patch(_PATCH_PATH_GLOB, side_effect=self._glob_matching_prefix(hit))
        assert label._find_prior_version_label() == hit

    def test_find_prior_version_label_returns_none_on_no_match(self, label_for_helper, mocker):
        label = label_for_helper()
        mocker.patch(_PATCH_PATH_GLOB, return_value=[])
        assert label._find_prior_version_label() is None

    def test_find_prior_version_label_matches_every_prefix(self, label_for_helper, mocker):
        """"kernel.x001.xml" shares every prefix of "kernel.xml" tested by
        the loop (i=1..8, up to and including "kernel.x"), so the loop never
        misses and exhausts the `for` naturally instead of exiting early via
        `break` -- the loop's other branch, not reached by
        test_find_prior_version_label_returns_hit's diverging hit.
        """
        label = label_for_helper()
        hit = "/bundle/spice_kernels/ck/kernel.x001.xml"
        mocker.patch(_PATCH_PATH_GLOB, side_effect=self._glob_matching_prefix(hit))
        assert label._find_prior_version_label() == hit

    # -- _find_similar_type_label -----------------------------------------

    def test_find_similar_type_label_returns_hit(self, label_for_helper, mocker):
        label = label_for_helper()
        mocker.patch(_PATCH_PATH_GLOB, return_value=[Path("/bundle/spice_kernels/ck/kern.bc")])
        mocker.patch(_PATCH_PATH_EXISTS, return_value=True)
        assert label._find_similar_type_label() == Path("/bundle/spice_kernels/ck/kern.xml")

    def test_find_similar_type_label_returns_none_when_val_products_empty(self, label_for_helper, mocker):
        label = label_for_helper()
        mocker.patch(_PATCH_PATH_GLOB, return_value=[])
        assert label._find_similar_type_label() is None

    # -- _find_insight_fallback_label -------------------------------------

    def test_find_insight_fallback_label_returns_hit_and_logs(self, label_for_helper, mocker):
        label = label_for_helper()
        mocker.patch(
            _PATCH_PATH_GLOB,
            return_value=[Path("/root/data/insight_spice/spice_kernels/ck/insight_ck.bc")],
        )
        mocker.patch(_PATCH_PATH_EXISTS, return_value=True)
        mock_log = mocker.patch("pds.naif_pds4_bundler.classes.label.label.logging.warning")
        result = label._find_insight_fallback_label()
        assert result == Path("/root/data/insight_spice/spice_kernels/ck/insight_ck.xml")
        # The "Comparing with..." message must only fire on success, and
        # must be the ONLY warning logged (no leftover "not found" message).
        mock_log.assert_called_once_with("-- Comparing with InSight test label.")

    def test_find_insight_fallback_label_returns_none_when_val_products_empty(self, label_for_helper, mocker):
        label = label_for_helper()
        mocker.patch(_PATCH_PATH_GLOB, return_value=[])
        mock_log = mocker.patch("pds.naif_pds4_bundler.classes.label.label.logging.warning")
        assert label._find_insight_fallback_label() is None
        mock_log.assert_called_once_with("-- No label for comparison found.")


# ===========================================================================
# PDSLabel context/logging attribute defaults
# ===========================================================================
# Each leaf class's own override of these attributes is pinned in that
# class's own test file instead of here.

class TestPDSLabelContextAttributeDefaults:
    """Pin the base PDSLabel defaults for _context_from_product/
    _trailing_blank_log."""

    @pytest.mark.parametrize(
        ["attr", "expected"],
        [
            ("_context_from_product", False),
            ("_trailing_blank_log", True),
        ],
        ids=["context-default-False", "trailing-log-default-True"],
    )
    def test_default_attribute(self, attr, expected):
        assert getattr(PDSLabel, attr) is expected
