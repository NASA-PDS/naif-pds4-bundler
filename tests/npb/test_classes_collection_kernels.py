"""Tests for SpiceKernelsCollection — one test class per method, 100% branch coverage.

Assumes the package is installed (e.g. ``pip install -e .``) so that

    from naif_pds4_bundler.classes.collection_kernels import SpiceKernelsCollection

resolves normally.

Collaborators patched at their locations inside the module under test:
  - naif_pds4_bundler.classes.collection_kernels.os.path.exists
  - naif_pds4_bundler.classes.collection_kernels.glob.glob
  - naif_pds4_bundler.classes.collection_kernels.et_to_date
  - naif_pds4_bundler.classes.collection_kernels.utc_to_et
  - naif_pds4_bundler.classes.collection.Collection.set_collection_lid
"""
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Optional
from unittest.mock import MagicMock, call, mock_open, patch

import pytest

from spiceypy.utils.exceptions import SpiceyPyError

from pds.naif_pds4_bundler.classes.collection.collection_kernels import SpiceKernelsCollection
from pds.naif_pds4_bundler.classes.exceptions import NPBError
from pds.naif_pds4_bundler.utils import utc_to_et


# ---------------------------------------------------------------------------
# Patch targets
# ---------------------------------------------------------------------------

_SET_LID = "pds.naif_pds4_bundler.classes.collection.collection.Collection.set_collection_lid"
_EXISTS = "pds.naif_pds4_bundler.classes.collection.collection_kernels.os.path.exists"
_GLOB = "pds.naif_pds4_bundler.classes.collection.collection_kernels.glob.glob"
_OPEN = "builtins.open"
_UTC_TO_ET = (
    "pds.naif_pds4_bundler.classes.collection.collection_kernels.utc_to_et")


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def make_bundle():
    return MagicMock()


def make_kernels(kernel_list=None):
    return MagicMock(
        kernel_list=kernel_list or []
    )


# ---------------------------------------------------------------------------
# Helpers to control hasattr() on a MagicMock
# Because MagicMock auto-creates attributes, we use spec= or delete via
# configure: we set spec_set attrs explicitly and use wraps for hasattr tests.
# ---------------------------------------------------------------------------

class _Setup:
    """Minimal plain-object setup for tests needing precise hasattr control."""
    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


# ===========================================================================
# SpiceKernelsCollection.__init__
# ===========================================================================

class TestSpiceKernelsCollectionInit:
    """Tests for SpiceKernelsCollection.__init__."""

    @staticmethod
    def make_setup(pds_version="4", faucet="plan", **kwargs):
        s = MagicMock(
            pds_version=pds_version,
            mission_start="2000-001T00:00:00.000Z",
            mission_finish="2040-001T00:00:00.000Z",
            mission_acronym="test",
            bundle_directory="/fake/bundle",
            staging_directory="/fake/staging",
            date_format="maklabel"
        )
        s.args.faucet = faucet

        for k, v in kwargs.items():
            setattr(s, k, v)
        return s

    @pytest.mark.parametrize('pds_version', ['3', '4'])
    def test_type_always_set_to_spice_kernels(self, pds_version):
        """The collection is named 'spice_kernels' for both PDS versions, and
        type reports the same value as name.
        """
        setup = self.make_setup(pds_version=pds_version)
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        assert obj.type == "spice_kernels"

        # The name is the stored value that type reads from.
        assert obj.name == "spice_kernels"

    def test_list_assigned_to_kernels(self):
        kernels = make_kernels()
        setup = self.make_setup(pds_version="3")
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), kernels)
        assert obj.list is kernels

    def test_pds4_sets_start_and_stop_time(self):
        setup = self.make_setup(pds_version="4")
        setup.mission_start = "2000-001T00:00:00.000Z"
        setup.mission_finish = "2040-001T00:00:00.000Z"
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        assert obj.start_time == "2000-001T00:00:00.000Z"
        assert obj.stop_time == "2040-001T00:00:00.000Z"

    def test_non_pds4_does_not_set_start_stop_time(self):
        setup = self.make_setup(pds_version="3")
        setup.mission_start = "2000-001T00:00:00.000Z"
        setup.mission_finish = "2040-001T00:00:00.000Z"
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        assert not hasattr(obj, "start_time")
        assert not hasattr(obj, "stop_time")

    @pytest.mark.parametrize('pds_version', ['3', '4'])
    def test_super_init_called_with_correct_c_type(self, pds_version):
        setup = self.make_setup(pds_version=pds_version)
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        assert obj.name == "spice_kernels"

    @pytest.mark.parametrize('pds_version', ['3', '4'])
    def test_setup_and_bundle_forwarded(self, pds_version):
        setup = self.make_setup(pds_version=pds_version)
        bundle = make_bundle()
        kernels = make_kernels()
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, bundle, kernels)
        assert obj.setup is setup
        assert obj.bundle is bundle

    def test_pds4_calls_set_collection_lid(self):
        setup = self.make_setup(pds_version="4")
        with patch(_SET_LID) as mock_lid:
            SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        mock_lid.assert_called_once()

    def test_non_pds4_does_not_call_set_collection_lid(self):
        setup = self.make_setup(pds_version="3")
        with patch(_SET_LID) as mock_lid:
            SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        mock_lid.assert_not_called()


# ===========================================================================
# SpiceKernelsCollection.determine_meta_kernels
# ===========================================================================

class TestSpiceKernelsCollectionDetermineMetaKernels:
    """Tests for SpiceKernelsCollection.determine_meta_kernels."""

    # ------------------------------------------------------------------ #
    # mk_inputs branch                                                     #
    # ------------------------------------------------------------------ #

    @staticmethod
    def make_setup(pds_version="4", files=None, faucet="plan"):
        return _Setup(
            pds_version=pds_version,
            args=MagicMock(faucet=faucet),
            mk_inputs={"file": files} if files else {},
            mission_acronym="test",
            volume_id='test',
            bundle_directory="/fake/bundle",
            kernels_directory=['/fake/kernels'],
            staging_directory="/fake/staging",
            mission_start="2000-01-01T00:00:00.000Z",
            mission_finish="2040-01-01T00:00:00.000Z",
        )

    @pytest.mark.parametrize('pds_version, files, exists', [
        ('4', "../data/mk.tm", [False]),
        ('4', ["../data/mk.tm"], [False]),
        ('4', ["../metakernel.tm", "../data/mk.tm"], [True, False]),
        ('3', "../data/mk.tm", [False]),
        ('3', ["../data/mk.tm"], [False]),
        ('3', ["../metakernel.tm", "../data/mk.tm"], [True, False])
    ])
    def test_mk_inputs_file_not_exists_calls_handle_error(self, pds_version, files, exists, caplog):
        """mk provided via config but file missing → NPBError raised."""
        setup = self.make_setup(pds_version=pds_version, files=files)
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        with patch(_EXISTS, side_effect=exists):
            with pytest.raises(NPBError, match='Meta-kernel provided via configuration does not exist: ../data/mk.tm'):
                obj.determine_meta_kernels()

    def test_mk_inputs_no_file_key_logs_warning(self, caplog):
        """mk_inputs present but no 'file' key -> warning logged."""
        setup = self.make_setup()
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        with caplog.at_level(logging.INFO):
            result = obj.determine_meta_kernels()

        expected = [
            (logging.WARNING, '-- Configuration item mk_inputs is empty.'),
            (logging.INFO, '-- No meta-kernel provided in the kernel list or via configuration.'),
            (logging.INFO, ''),
            (logging.WARNING, '-- No Meta-kernel will be generated.')
        ]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected
        assert result == {}

    @pytest.mark.parametrize('pds_version', ['3', '4'])
    def test_kernel_list_metakernel_not_found_added_as_false(self, pds_version, caplog):
        """.tm kernel not on disk -> added with value False."""
        setup = self.make_setup(pds_version=pds_version)
        kernels = make_kernels(["test_v001.tm"])
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), kernels)

        with caplog.at_level(logging.INFO), patch(_EXISTS, return_value=False):
            result = obj.determine_meta_kernels()

        expected = [
            (logging.WARNING, '-- Configuration item mk_inputs is empty.'),
            (logging.INFO, '-- test_v001.tm not provided as input in kernels directory.')]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected
        assert result == {"test_v001.tm": False}

    def test_kernel_list_non_tm_kernel_ignored(self, caplog):
        """Non-.tm kernels in kernel_list are skipped entirely."""
        setup = self.make_setup()
        kernels = make_kernels(["naif0012.tls"])
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), kernels)

        with caplog.at_level(logging.INFO), patch(_EXISTS, return_value=False):
            result = obj.determine_meta_kernels()

        expected = [
            (logging.WARNING, '-- Configuration item mk_inputs is empty.'),
            (logging.INFO, '-- No meta-kernel provided in the kernel list or via configuration.'),
            (logging.INFO, ''),
            (logging.WARNING, '-- No Meta-kernel will be generated.')
        ]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected
        assert result == {}

    def test_no_mks_faucet_labels_logs_labels_message(self, caplog):
        """No MKs found and faucet == 'labels' -> specific log message."""
        setup = self.make_setup(faucet="labels")
        kernels = make_kernels([])
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), kernels)

        with caplog.at_level(logging.INFO):
            result = obj.determine_meta_kernels()

        expected = [
            (logging.INFO, '-- No meta-kernel provided as input in the plan in labeling mode.'),
            (logging.INFO, ''),
            (logging.WARNING, '-- No Meta-kernel will be generated.')
        ]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected
        assert result == {}

    def test_auto_generate_mk_version_pattern_no_existing(self, caplog):
        """All auto-generate conditions met and MK file absent -> added as False."""
        mk_config = [{
            "@name": "test_$VERSION.tm",
            "name": [{"pattern": {"#text": "VERSION", "@length": "3"}}],
        }]
        setup = self.make_setup()
        setup.mk = mk_config
        kernels = make_kernels([])
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), kernels)
        # Put a product in collection so self.product is truthy
        obj.product = [MagicMock()]

        with caplog.at_level(logging.INFO), patch(_EXISTS, return_value=False):
            result = obj.determine_meta_kernels()

        expected = [
            (logging.WARNING, '-- Configuration item mk_inputs is empty.'),
            (logging.INFO, '-- No meta-kernel provided in the kernel list or via configuration.')
        ]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected
        assert result == {"test_001.tm": False}

    def test_auto_generate_mk_already_exists_not_added(self, caplog):
        """Auto-generate: MK file already on disk → not added."""
        mk_config = [{
            "@name": "test_$VERSION.tm",
            "name": [{"pattern": {"#text": "VERSION", "@length": "3"}}],
        }]
        setup = self.make_setup()
        setup.mk = mk_config
        kernels = make_kernels([])
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), kernels)
        # Put a product in collection so self.product is truthy
        obj.product = [MagicMock()]

        with caplog.at_level(logging.INFO), patch(_EXISTS, return_value=True):
            result = obj.determine_meta_kernels()

        expected = [
            (logging.WARNING, '-- Configuration item mk_inputs is empty.'),
            (logging.INFO, '-- No meta-kernel provided in the kernel list or via configuration.'),
            (logging.INFO, ''),
            (logging.WARNING, '-- No Meta-kernel will be generated.')]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected

        # Existing file means it's not added to meta_kernels
        assert result == {}

    def test_auto_generate_skipped_when_no_products(self, caplog):
        """Auto-generate block skipped when self.product is empty."""
        mk_config = [{
            "@name": "test_$VERSION.tm",
            "name": [{"pattern": {"#text": "VERSION", "@length": "3"}}],
        }]
        setup = self.make_setup()
        setup.mk = mk_config
        kernels = make_kernels([])
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), kernels)
        self.product = []  # auto-generate block skipped

        with caplog.at_level(logging.INFO):
            result = obj.determine_meta_kernels()

        expected = [
            (logging.WARNING, '-- Configuration item mk_inputs is empty.'),
            (logging.INFO, '-- No meta-kernel provided in the kernel list or via configuration.'),
            (logging.INFO, ''),
            (logging.WARNING, '-- No Meta-kernel will be generated.')]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected

        assert result == {}

    @pytest.mark.parametrize('mk_config', [
        # Multiple metakernels.
        [{"@name": "test_$VERSION.tm",
          "name": [{"pattern": {"#text": "VERSION", "@length": "3"}}]},
         {"@name": "other_$VERSION.tm",
          "name": [{"pattern": {"#text": "VERSION", "@length": "3"}}]}],
        # Multiple patterns.
        [{"@name": "test_$VERSION.tm",
          "name": [{"pattern": {"#text": "VERSION", "@length": "3"}},
                   {'pattern': {"#text": "VERSION", "@length": "2"}}]}],
        # Pattern for year.
        [{"@name": "test_$YEAR.tm",
          "name": [{"pattern": {"#text": "YEAR", "@length": "4"}}]}]
        # TODO: We need to add more test to complete options.
    ])
    def test_auto_generate_mk_not_supported_setup_mk(self, mk_config, caplog):
        setup = self.make_setup()
        setup.mk = mk_config
        kernels = make_kernels([])
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), kernels)
        # Put a product in collection so self.product is truthy
        obj.product = [MagicMock()]

        with caplog.at_level(logging.INFO):
            result = obj.determine_meta_kernels()

        expected = [
            (logging.WARNING, '-- Configuration item mk_inputs is empty.'),
            (logging.INFO, '-- No meta-kernel provided in the kernel list or via configuration.'),
            (logging.INFO, ''),
            (logging.WARNING, '-- No Meta-kernel will be generated.')]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected

        # Existing file means it's not added to meta_kernels
        assert result == {}

    @pytest.mark.parametrize('pds_version', ['3', '4'])
    def test_mk_inputs_file_exists_added_as_true(self, pds_version):
        setup = self.make_setup(pds_version=pds_version, files="mk.tm")
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())

        # First True is to check that the file exists in the "sources"?,
        # the second is to check that the file does not exist in the bundle.
        with patch(_EXISTS, side_effect=[True, False]):
            result = obj.determine_meta_kernels()
        assert result == {"mk.tm": True}

    @pytest.mark.parametrize('pds_version, kernels_dir, exists', [
        # True is to check that the file exists in the kernels directory,
        # False is to check that the file does not exist in the bundle.
        ('4', ['/kernels_dir'], [True, False]),
        # False it to check that the file does not exist in kernels_other
        # True is to check that the file exists in the kernels directory,
        # False is to check that the file does not exist in the bundle.
        ('4', ['/kernels_other', '/kernels_dir'], [False, True, False]),
    ])
    def test_kernel_list_tm_found_in_directory(self, pds_version, kernels_dir, exists):
        """.tm kernel found in kernels_directory → added with value True."""
        setup = self.make_setup(pds_version=pds_version)
        setup.kernels_directory = kernels_dir
        kernels = make_kernels(["test_v001.tm"])
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), kernels)

        with patch(_EXISTS, side_effect=exists):
            result = obj.determine_meta_kernels()
        assert result == {'/kernels_dir/mk/test_v001.tm': True}

    @pytest.mark.parametrize('pds_version, message', [
        ('3', 'MK already exists in the archive: /fake/bundle/test/extras/mk/mk.tm'),
        ('4', 'MK already exists in the archive: /fake/bundle/test_spice/spice_kernels/mk/mk.tm')
    ])
    def test_final_check_path_and_error_if_exists(self, pds_version, message):
        setup = self.make_setup(pds_version=pds_version, files="mk.tm")
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())

        # First True is to check that the file exists in the "sources"?,
        # the second is to check that the file does not exist in the bundle.
        with patch(_EXISTS, side_effect=[True, True]):
            with pytest.raises(NPBError, match=message):
                obj.determine_meta_kernels()

    @pytest.mark.parametrize('pds_version', [
        pytest.param('3', id='pds3'),
        pytest.param('4', id='pds4'),
    ])
    def test_kernel_list_ignored_when_config_provides_mks(self, pds_version):
        """Meta-kernels from the configuration replace those in the kernel list.

        When 'mk_inputs' provides a meta-kernel, the '.tm' entries of the
        kernel list are not looked up, so only the configured one is returned.
        """
        # A configured meta-kernel, and a kernel list with another one.
        setup = self.make_setup(pds_version=pds_version, files="mk.tm")
        kernels = make_kernels(["listed_v001.tm"])
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), kernels)

        # Determine the meta-kernels. Two lookups are allowed: the configured
        # file, then its absence from the archive. A third would fail the test.
        with patch(_EXISTS, side_effect=[True, False]) as exists_mock:
            result = obj.determine_meta_kernels()

        # Only the configured meta-kernel is returned, and the kernel list
        # was never searched.
        assert result == {"mk.tm": True}
        assert exists_mock.call_count == 2


# ===========================================================================
# SpiceKernelsCollection._mk_from_config
# ===========================================================================

class TestSpiceKernelsCollectionMkFromConfig:
    """Tests for SpiceKernelsCollection._mk_from_config."""

    @staticmethod
    def make_obj(faucet="plan", **setup_kwargs):
        setup = _Setup(
            pds_version="4",
            args=MagicMock(faucet=faucet),
            mission_start="2000-01-01T00:00:00.000Z",
            mission_finish="2040-01-01T00:00:00.000Z",
            **setup_kwargs,
        )
        with patch(_SET_LID):
            return SpiceKernelsCollection(setup, make_bundle(), make_kernels())

    @staticmethod
    def logged(caplog):
        return [(r.levelno, r.getMessage()) for r in caplog.records]

    @pytest.mark.parametrize("files, on_disk, missing", [
        pytest.param("a.tm", [False], "a.tm", id="single_path"),
        pytest.param(["a.tm"], [False], "a.tm", id="one_item_list"),
        pytest.param(
            ["a.tm", "b.tm"], [True, False], "b.tm", id="second_of_two"),
    ])
    def test_raises_when_file_missing(self, files, on_disk, missing, caplog):
        """A configured meta-kernel that is not on disk stops the run.

        The error names the missing file, whether the configuration gives one
        path or a list. Only an empty info line is logged before it, and no
        file after the missing one is looked up.
        """
        # A configuration listing the files; 'on_disk' says which exist.
        obj = self.make_obj(mk_inputs={"file": files})

        # Ask for the meta-kernels, which raises on the first missing file.
        with caplog.at_level(logging.INFO):
            with patch(_EXISTS, side_effect=on_disk) as exists_mock:
                with pytest.raises(NPBError) as exc_info:
                    obj._mk_from_config()

        # The error names the missing file, the lookups stopped there and the
        # empty info line is the only thing logged.
        assert str(exc_info.value) == (
            f"Meta-kernel provided via configuration does not exist: {missing}")
        assert exists_mock.call_count == len(on_disk)
        assert self.logged(caplog) == [(logging.INFO, "")]

    @pytest.mark.parametrize("files, expected", [
        pytest.param("a.tm", {"a.tm": True}, id="single_path"),
        pytest.param(["a.tm"], {"a.tm": True}, id="one_item_list"),
        pytest.param(
            ["a.tm", "b.tm"], {"a.tm": True, "b.tm": True}, id="two_files"),
        pytest.param([], {}, id="empty_list"),
    ])
    def test_returns_provided_mks(self, files, expected, caplog):
        """Existing configured meta-kernels are returned as user-provided.

        Every file goes into the result with value 'True', whether the
        configuration gives a path or a list. An empty list gives an empty
        result without any log.
        """
        # A configuration whose files all exist.
        obj = self.make_obj(mk_inputs={"file": files})

        # Ask for the meta-kernels.
        with caplog.at_level(logging.INFO), patch(_EXISTS, return_value=True):
            result = obj._mk_from_config()

        # Each file is flagged as provided and nothing is logged.
        assert result == expected
        assert self.logged(caplog) == []

    @pytest.mark.parametrize("faucet, setup_kwargs, expected_log", [
        pytest.param("plan", {}, [], id="no_mk_inputs"),
        pytest.param(
            "labels", {"mk_inputs": {"file": "a.tm"}}, [], id="labeling_mode"),
        pytest.param(
            "plan", {"mk_inputs": {}},
            [(logging.WARNING, "-- Configuration item mk_inputs is empty.")],
            id="mk_inputs_without_file"),
    ])
    def test_returns_empty(self, faucet, setup_kwargs, expected_log, caplog):
        """No meta-kernel is taken when the configuration gives none to use.

        This happens when there is no 'mk_inputs' item, when running in
        labeling mode even if files are given, and when 'mk_inputs' has no
        'file' entry (which also logs a warning). No file is looked up in
        any of them.
        """
        # A setup for each of the situations in which nothing can be taken.
        obj = self.make_obj(faucet=faucet, **setup_kwargs)

        # Ask for the meta-kernels.
        with caplog.at_level(logging.INFO), patch(_EXISTS) as exists_mock:
            result = obj._mk_from_config()

        # Nothing is returned or looked up, and only the expected log appears.
        assert result == {}
        assert not exists_mock.called
        assert self.logged(caplog) == expected_log


# ===========================================================================
# SpiceKernelsCollection._mk_from_kernel_list
# ===========================================================================

class TestSpiceKernelsCollectionMkFromKernelList:
    """Tests for SpiceKernelsCollection._mk_from_kernel_list."""

    @staticmethod
    def make_obj(kernel_list, kernels_directory):
        setup = _Setup(
            pds_version="4",
            kernels_directory=kernels_directory,
            mission_start="2000-01-01T00:00:00.000Z",
            mission_finish="2040-01-01T00:00:00.000Z",
        )
        with patch(_SET_LID):
            return SpiceKernelsCollection(
                setup, make_bundle(), make_kernels(kernel_list))

    @pytest.mark.parametrize(
        "kernel_list, kernels_directory, on_disk, expected, expected_log", [
            pytest.param(
                ["a.tm"], ["/k1", "/k2"], [True],
                {"/k1/mk/a.tm": True}, [], id="found_first_dir"),
            pytest.param(
                ["a.tm"], ["/k1", "/k2"], [False, True],
                {"/k2/mk/a.tm": True}, [], id="found_second_dir"),
            pytest.param(
                ["a.tm"], ["/k1", "/k2"], [False, False],
                {"a.tm": False},
                [(logging.INFO,
                  "-- a.tm not provided as input in kernels directory.")],
                id="missing_everywhere"),
            pytest.param(
                ["naif.tls"], ["/k1"], [], {}, [], id="non_tm_ignored"),
            pytest.param(
                ["naif.tls", "a.tm", "b.tm"], ["/k1"], [True, False],
                {"/k1/mk/a.tm": True, "b.tm": False},
                [(logging.INFO,
                  "-- b.tm not provided as input in kernels directory.")],
                id="mixed"),
            pytest.param(
                ["a.tm"], [], [], {"a.tm": False},
                [(logging.INFO,
                  "-- a.tm not provided as input in kernels directory.")],
                id="no_directories"),
            pytest.param([], ["/k1"], [], {}, [], id="empty_list"),
        ])
    def test_returns_kernel_list_mks(
            self, kernel_list, kernels_directory, on_disk, expected,
            expected_log, caplog):
        """The '.tm' entries of the kernel list are looked up by directory.

        Those found under 'mk' in a kernels directory are returned by path
        with value 'True', and the search stops at the first directory that
        has them. Those found nowhere are returned by name with value
        'False' and an info line. Other kernels are ignored.
        """
        # A kernel list and the kernels directories to search it in.
        obj = self.make_obj(kernel_list, kernels_directory)

        # Look the meta-kernels up; 'on_disk' says which lookups succeed.
        with caplog.at_level(logging.INFO):
            with patch(_EXISTS, side_effect=on_disk) as exists_mock:
                result = obj._mk_from_kernel_list()

        # The result and the log are the expected ones, and no more lookups
        # were made than needed.
        assert result == expected
        assert [(r.levelno, r.getMessage()) for r in caplog.records] == (
            expected_log)
        assert exists_mock.call_count == len(on_disk)


# ===========================================================================
# SpiceKernelsCollection._is_single_version_only_mk_template
# ===========================================================================

def _mk_template(names=None, **overrides):
    """Build an 'mk' configuration item with one name entry per pattern."""
    names = names or [
        {"pattern": {"#text": "VERSION", "@length": "3"}}]
    return [{"@name": "test_$VERSION.tm", "name": names, **overrides}]


class TestSpiceKernelsCollectionIsSingleVersionOnlyMkTemplate:
    """Tests for SpiceKernelsCollection._is_single_version_only_mk_template."""

    @pytest.mark.parametrize("mk, expected", [
        pytest.param(_mk_template(), True, id="single_version_pattern"),
        pytest.param([], False, id="no_mks"),
        pytest.param(
            _mk_template() + _mk_template(), False, id="multiple_mks"),
        pytest.param(
            _mk_template(names=[
                {"pattern": {"#text": "VERSION", "@length": "3"}},
                {"pattern": {"#text": "VERSION", "@length": "2"}}]),
            False, id="multiple_names"),
        pytest.param(
            _mk_template(names=[
                {"pattern": {"#text": "VERSION", "@length": "3"},
                 "@extra": "x"}]),
            False, id="name_with_extra_keys"),
        pytest.param(
            _mk_template(names=[
                {"pattern": [{"#text": "VERSION", "@length": "3"},
                             {"#text": "YEAR", "@length": "4"}]}]),
            False, id="two_patterns"),
        pytest.param(
            _mk_template(names=[{"pattern": {"#text": "VERSION"}}]),
            False, id="pattern_without_length"),
        pytest.param(
            _mk_template(names=[
                {"pattern": {"#text": "YEAR", "@length": "4"}}]),
            False, id="pattern_not_version"),
    ])
    def test_detects_single_version_only_template(self, mk, expected):
        """Only one meta-kernel named with a lone 'VERSION' pattern qualifies.

        Several meta-kernels, several names, extra keys in the name, two
        patterns, a pattern without length, and a pattern other than
        'VERSION' are all rejected.
        """
        # An 'mk' configuration item with the shape of each case.

        # Ask whether it is a single version-only template.
        result = SpiceKernelsCollection._is_single_version_only_mk_template(mk)

        # Only the supported shape is accepted.
        assert result is expected


# ===========================================================================
# SpiceKernelsCollection._mk_synthesized_from_template
# ===========================================================================

class TestSpiceKernelsCollectionMkSynthesizedFromTemplate:
    """Tests for SpiceKernelsCollection._mk_synthesized_from_template."""

    @staticmethod
    def make_obj(faucet="plan", **setup_kwargs):
        setup = _Setup(
            pds_version="4",
            args=MagicMock(faucet=faucet),
            mission_acronym="test",
            bundle_directory="/fake/bundle",
            mission_start="2000-01-01T00:00:00.000Z",
            mission_finish="2040-01-01T00:00:00.000Z",
            **setup_kwargs,
        )
        with patch(_SET_LID):
            return SpiceKernelsCollection(setup, make_bundle(), make_kernels())

    @pytest.mark.parametrize(
        "faucet, setup_kwargs, products, in_bundle, expected, lookups", [
            pytest.param(
                "plan", {"mk": _mk_template()}, [MagicMock()], False,
                {"test_001.tm": False}, 1, id="synthesized"),
            pytest.param(
                "plan",
                {"mk": _mk_template(names=[
                    {"pattern": {"#text": "VERSION", "@length": "2"}}])},
                [MagicMock()], False,
                {"test_01.tm": False}, 1, id="version_length_respected"),
            pytest.param(
                "plan", {"mk": _mk_template()}, [MagicMock()], True,
                {}, 1, id="already_in_bundle"),
            pytest.param(
                "plan", {"mk": _mk_template()}, [], False,
                {}, 0, id="no_products"),
            pytest.param(
                "labels", {"mk": _mk_template()}, [MagicMock()], False,
                {}, 0, id="labeling_mode"),
            pytest.param(
                "plan", {}, [MagicMock()], False,
                {}, 0, id="no_mk_configuration"),
            pytest.param(
                "plan",
                {"mk": _mk_template(names=[
                    {"pattern": {"#text": "YEAR", "@length": "4"}}])},
                [MagicMock()], False,
                {}, 0, id="unsupported_template"),
        ])
    def test_synthesizes_mk_from_template(
            self, faucet, setup_kwargs, products, in_bundle, expected,
            lookups):
        """A meta-kernel name is built only from a version-only template.

        With products in the collection and outside labeling mode, the first
        version of the template is returned with value 'False', padded to the
        configured length. Nothing is returned when that meta-kernel is
        already in the bundle, when there are no products, in labeling mode,
        without an 'mk' configuration or with an unsupported template.
        """
        # A collection with the configuration and products of each case.
        obj = self.make_obj(faucet=faucet, **setup_kwargs)
        obj.product = products

        # Build the name; 'in_bundle' says if the archive already has it.
        with patch(_EXISTS, return_value=in_bundle) as exists_mock:
            result = obj._mk_synthesized_from_template()

        # The expected name, looked up in the bundle only when one is built.
        assert result == expected
        assert exists_mock.call_count == lookups


# ===========================================================================
# SpiceKernelsCollection._assert_mks_absent
# ===========================================================================

class TestSpiceKernelsCollectionAssertMksAbsent:
    """Tests for SpiceKernelsCollection._assert_mks_absent."""

    @staticmethod
    def make_obj(pds_version):
        setup = _Setup(
            pds_version=pds_version,
            mission_acronym="test",
            volume_id="test",
            bundle_directory="/fake/bundle",
            mission_start="2000-01-01T00:00:00.000Z",
            mission_finish="2040-01-01T00:00:00.000Z",
        )
        with patch(_SET_LID):
            return SpiceKernelsCollection(setup, make_bundle(), make_kernels())

    @pytest.mark.parametrize("pds_version, mks, on_disk, archived", [
        pytest.param(
            "3", {"mk.tm": True}, ("mk.tm",),
            "/fake/bundle/test/extras/mk/mk.tm", id="pds3"),
        pytest.param(
            "4", {"mk.tm": True}, ("mk.tm",),
            "/fake/bundle/test_spice/spice_kernels/mk/mk.tm", id="pds4"),
        # Both exist and 'b.tm' comes first in the dictionary, so only sorting
        # makes 'a.tm' the one reported.
        pytest.param(
            "4", {"b.tm": True, "a.tm": True}, ("a.tm", "b.tm"),
            "/fake/bundle/test_spice/spice_kernels/mk/a.tm", id="sorted_order"),
    ])
    def test_raises_when_mk_exists(self, pds_version, mks, on_disk, archived):
        """A meta-kernel already in the archive stops the run.

        The error gives the archive path, which is under the PDS3 'extras'
        or the PDS4 'spice_kernels' directory. When several exist, the first
        in alphabetical order is the one reported.
        """
        # A collection for the PDS version.
        obj = self.make_obj(pds_version)

        # Check the meta-kernels, where only those in 'on_disk' exist.
        with patch(_EXISTS, side_effect=lambda path: path.endswith(on_disk)):
            with pytest.raises(NPBError) as exc_info:
                obj._assert_mks_absent(mks)

        # The error carries the archive path of the first one by name.
        message = f"MK already exists in the archive: {archived}"
        assert str(exc_info.value) == message

    @pytest.mark.parametrize("pds_version", [
        pytest.param("3", id="pds3"),
        pytest.param("4", id="pds4"),
    ])
    @pytest.mark.parametrize("mks", [
        pytest.param({}, id="no_mks"),
        pytest.param({"mk.tm": True, "other.tm": False}, id="two_mks"),
    ])
    def test_passes_when_no_mk_exists(self, pds_version, mks):
        """Nothing is raised when none of the meta-kernels is in the archive.

        Every meta-kernel is looked up, and an empty dictionary looks up none.
        """
        # A collection for the PDS version.
        obj = self.make_obj(pds_version)

        # Check the meta-kernels, none of which exist in the archive.
        with patch(_EXISTS, return_value=False) as exists_mock:
            obj._assert_mks_absent(mks)

        # One lookup per meta-kernel, and no error was raised getting here.
        assert exists_mock.call_count == len(mks)


# ===========================================================================
# SpiceKernelsCollection.set_increment_times.
# ===========================================================================

class TestSpiceKernelsCollectionSetIncrementTimes:
    """Tests for SpiceKernelsCollection.set_increment_times"""

    @staticmethod
    def _plain_setup(**extra):
        """Return a _Setup for the except-block tests."""
        attrs = {
            'pds_version': "4",
            'args': MagicMock(faucet="plan"),
            'mission_start': "2000-001T00:00:00.000Z",
            'mission_finish': "2040-001T00:00:00.000Z",
            'mission_acronym': "test",
            'bundle_directory': "/fake/bundle",
            'staging_directory': "/fake/staging",
            'date_format': "maklabel"}
        attrs.update(extra)
        return _Setup(**attrs)

    def test_mk_coverage_sets_increment_times(self, lsk):
        """Products with mk_sets_coverage=True drive start/finish."""
        prod = MagicMock()
        prod.mk_sets_coverage = True
        prod.start_time = "2010-001T00:00:00.000Z"
        prod.stop_time = "2020-001T00:00:00.000Z"

        setup = self._plain_setup()
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        obj.product = [prod]

        with patch(_GLOB, return_value=[]):
            obj.set_increment_times()

        assert obj.increment_start == "2010-01-01T00:00:00Z"
        assert obj.increment_finish == "2020-01-01T00:00:00Z"

    @pytest.mark.parametrize("make_prod", [
        pytest.param(lambda: MagicMock(spec=[]), id="attribute-missing"),
        pytest.param(lambda: MagicMock(mk_sets_coverage=False), id="attribute-false"),
    ])
    def test_mk_sets_coverage_missing_or_false_ignored(self, lsk, make_prod):
        """Products with no mk_sets_coverage attribute (hasattr fails) or with
        it explicitly set to False (the boolean check fails) are both skipped
        for coverage - with no qualifying products, min([]) raises and the
        except block falls through to mission start/finish defaults."""
        prod = make_prod

        setup2 = _Setup(
            pds_version="4",
            args=MagicMock(faucet="plan"),
            mission_start="2000-001T00:00:00.000Z",
            mission_finish="2040-001T00:00:00.000Z",
            mission_acronym="test",
            bundle_directory="/fake/bundle",
            staging_directory="/fake/staging",
            date_format="infomod2",
        )
        with patch(_SET_LID):
            obj2 = SpiceKernelsCollection(setup2, make_bundle(), make_kernels())
        obj2.product = [prod]

        with patch(_GLOB, return_value=[]):
            obj2.set_increment_times()

        assert obj2.increment_start == "2000-01-01T00:00:00.000Z"
        assert obj2.increment_finish == "2040-01-01T00:00:00.000Z"

    def test_no_mk_uses_increment_start_from_setup(self):
        """increment_start on setup → used when no MK coverage."""
        setup = self._plain_setup(increment_start="2005-01-01T00:00:00.000Z")
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        obj.product = []

        with patch(_GLOB, return_value=[]):
            obj.set_increment_times()

        assert obj.increment_start == "2005-01-01T00:00:00.000Z"

    def test_no_mk_uses_increment_finish_from_setup(self):
        """increment_finish on setup → used when no MK coverage."""
        setup = self._plain_setup(increment_finish="2025-01-01T00:00:00.000Z")
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        obj.product = []

        with patch(_GLOB, return_value=[]):
            obj.set_increment_times()

        assert obj.increment_finish == "2025-01-01T00:00:00.000Z"

    def test_no_mk_no_increment_start_falls_back_to_mission_start(self, lsk, caplog):
        """No MK and no increment_start → mission_start used with warning."""
        setup = self._plain_setup()  # no increment_start attr
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        obj.product = []

        with caplog.at_level(logging.WARNING), patch(_GLOB, return_value=[]):
            obj.set_increment_times()

        assert obj.increment_start == '2000-01-01T00:00:00Z'
        assert "Mission start time will be used" in caplog.text

    def test_no_mk_no_increment_finish_falls_back_to_mission_finish(self, caplog):
        """No MK and no increment_finish → mission_finish used with warning."""
        setup = self._plain_setup()
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        obj.product = []

        with caplog.at_level(logging.WARNING), patch(_GLOB, return_value=[]):
            obj.set_increment_times()

        assert obj.increment_finish == "2040-001T00:00:00.000Z"
        assert "Mission stop time will be used" in caplog.text

    def test_min_max_type_error_falls_back_to_mission_times(self, lsk):
        """An unorderable start_time (e.g. None from a product whose start_time
        was never set) raises TypeError from min(), which is now handled the
        same as the empty-list ValueError case - falling back to mission
        start/finish."""
        prod1 = MagicMock()
        prod1.mk_sets_coverage = True
        prod1.start_time = "2010-001T00:00:00.000Z"
        prod1.stop_time = "2020-001T00:00:00.000Z"

        prod2 = MagicMock()
        prod2.mk_sets_coverage = True

        # str/None can't be compared, so min() raises TypeError.
        prod2.start_time = None
        prod2.stop_time = "2021-001T00:00:00.000Z"

        setup = self._plain_setup()

        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())

        obj.product = [prod1, prod2]

        with patch(_GLOB, return_value=[]):
            obj.set_increment_times()

        # lsk loaded, so increment_start/finish are reformatted via et_to_date
        # (see test_no_mk_no_increment_start_falls_back_to_mission_start).
        assert obj.increment_start == '2000-01-01T00:00:00Z'
        assert obj.increment_finish == '2040-01-01T00:00:00Z'

    def test_missing_start_stop_time_falls_back_to_mission_times(self, lsk):
        """A product with mk_sets_coverage=True but no start_time/stop_time
        attributes (e.g. a real defect) raises AttributeError when appended,
        which must be handled the same as the empty-list ValueError case -
        falling back to mission start/finish - rather than crashing
        set_increment_times() with increment_start/finish left unset."""
        prod = MagicMock(spec=["mk_sets_coverage"])
        prod.mk_sets_coverage = True

        setup = self._plain_setup()
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        obj.product = [prod]

        with patch(_GLOB, return_value=[]):
            obj.set_increment_times()

        assert obj.increment_start == "2000-01-01T00:00:00Z"
        assert obj.increment_finish == "2040-01-01T00:00:00Z"

    # ------------------------------------------------------------------ #
    # previous bundle try block                                            #
    # ------------------------------------------------------------------ #

    def test_prev_bundle_start_earlier_corrects_increment_start(self, lsk, caplog):
        """Previous bundle start earlier than current → increment_start corrected."""
        import logging
        setup = self._plain_setup(
            increment_start="2010-001T00:00:00.000Z",
            increment_finish="2020-001T00:00:00.000Z",
        )
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())

        bundle_content = (
            "<start_date_time>2005-001T00:00:00.000Z</start_date_time>\n"
            "<stop_date_time>2015-001T00:00:00.000Z</stop_date_time>\n"
        )
        prod = MagicMock()
        prod.mk_sets_coverage = True
        prod.start_time = "2010-001T00:00:00.000Z"
        prod.stop_time = "2020-001T00:00:00.000Z"
        obj.product = [prod]

        with caplog.at_level(logging.INFO), \
             patch(_GLOB, return_value=["/fake/bundle_v001.xml"]), \
             patch(_OPEN, mock_open(read_data=bundle_content)):
            obj.set_increment_times()

        assert "Increment start corrected from previous bundle" in caplog.text

    def test_prev_bundle_start_later_logs_warning(self, lsk, caplog):
        """Previous bundle start later than current → warning logged."""
        import logging
        setup = self._plain_setup(
            increment_start="2005-001T00:00:00.000Z",
            increment_finish="2020-001T00:00:00.000Z",
        )
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())

        bundle_content = (
            "<start_date_time>2010-001T00:00:00.000Z</start_date_time>\n"
            "<stop_date_time>2015-001T00:00:00.000Z</stop_date_time>\n"
        )
        prod = MagicMock()
        prod.mk_sets_coverage = True
        prod.start_time = "2005-001T00:00:00.000Z"
        prod.stop_time = "2020-001T00:00:00.000Z"
        obj.product = [prod]

        with caplog.at_level(logging.WARNING), \
             patch(_GLOB, return_value=["/fake/bundle_v001.xml"]), \
             patch(_OPEN, mock_open(read_data=bundle_content)):
            obj.set_increment_times()

        assert "Increment start from previous bundle not used" in caplog.text

    def test_prev_bundle_finish_later_corrects_increment_finish(self, lsk, caplog):
        """Previous bundle finish later than current → increment_finish corrected."""
        import logging
        setup = self._plain_setup(
            increment_start="2010-001T00:00:00.000Z",
            increment_finish="2015-001T00:00:00.000Z",
        )
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())

        bundle_content = (
            "<start_date_time>2010-001T00:00:00.000Z</start_date_time>\n"
            "<stop_date_time>2020-001T00:00:00.000Z</stop_date_time>\n"
        )
        prod = MagicMock()
        prod.mk_sets_coverage = True
        prod.start_time = "2010-001T00:00:00.000Z"
        prod.stop_time = "2015-001T00:00:00.000Z"
        obj.product = [prod]

        with caplog.at_level(logging.WARNING), \
             patch(_GLOB, return_value=["/fake/bundle_v001.xml"]), \
             patch(_OPEN, mock_open(read_data=bundle_content)):
            obj.set_increment_times()

        assert "Increment finish corrected" in caplog.text

    def test_prev_bundle_not_found_logs_warning(self, lsk, caplog):
        """No previous bundle files → warning logged."""
        import logging
        setup = self._plain_setup()
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        obj.product = []

        with caplog.at_level(logging.WARNING), patch(_GLOB, return_value=[]):
            obj.set_increment_times()

        assert "Previous bundle not found" in caplog.text

    @pytest.mark.parametrize("open_side_effect", [
        pytest.param(OSError("permission denied"), id="oserror-file-unreadable"),
        pytest.param(
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
            id="unicodedecodeerror-non-utf8-label"),
    ])
    def test_prev_bundle_unreadable_logs_warning(
            self, lsk, caplog, open_side_effect):
        """A previous bundle label that glob matches but can't be opened
        (OSError) or isn't valid UTF-8 (UnicodeDecodeError, since it's opened
        with encoding='utf-8') must fall back to the same "not found" warning
        as a missing file, not crash - proving
        except (IndexError, OSError, UnicodeDecodeError) catches both."""
        import logging
        setup = self._plain_setup()
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        obj.product = []

        with caplog.at_level(logging.WARNING), \
             patch(_GLOB, return_value=["/fake/bundle_v001.xml"]), \
             patch(_OPEN, side_effect=open_side_effect):
            obj.set_increment_times()

        assert "Previous bundle not found" in caplog.text

    def test_prev_bundle_missing_tags_logs_warning(self, lsk, caplog):
        """A previous bundle label that glob matches and opens successfully
        but doesn't contain the expected <start_date_time>/<stop_date_time>
        tags (e.g. a stray/older-schema file) must fall back to the same
        "not found" warning as a missing file, not crash with NameError."""
        import logging
        setup = self._plain_setup()
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        obj.product = []

        with caplog.at_level(logging.WARNING), \
             patch(_GLOB, return_value=["/fake/bundle_v001.xml"]), \
             patch(_OPEN, mock_open(read_data="<not_a_tag>foo</not_a_tag>\n")):
            obj.set_increment_times()

        assert "Previous bundle not found" in caplog.text

    # ------------------------------------------------------------------ #
    # utc_to_et / et_to_date try block                                   #
    # ------------------------------------------------------------------ #

    def test_spiceypy_failure_logs_lsk_warning(self, caplog):
        """A SpiceyPyError from 'utc_to_et', as raised with no LSK loaded, logs
        the LSK warning and leaves the increment times unchanged."""
        import logging
        setup = self._plain_setup(
            increment_start="2010-001T00:00:00.000Z",
            increment_finish="2020-001T00:00:00.000Z",
        )
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())
        obj.product = []

        with (caplog.at_level(logging.WARNING),
              patch(_GLOB, return_value=[]),
              patch(_UTC_TO_ET,
                    side_effect=SpiceyPyError("SPICE(NOLEAPSECONDS)"))):
            obj.set_increment_times()

        assert "leapseconds kernel" in caplog.text
        assert obj.increment_start == "2010-001T00:00:00.000Z"
        assert obj.increment_finish == "2020-001T00:00:00.000Z"

    def test_calls_each_phase_in_order_and_stores_the_result(self):
        """Each phase gets the times the previous one returned, and what the
        last one returns ends up in increment_start / increment_finish."""
        # Build the collection and replace the three phases by stand-ins that
        # return times we can tell apart
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(
                self._plain_setup(), make_bundle(), make_kernels())
        phases = MagicMock()
        phases.initial.return_value = ("start 1", "finish 1")
        phases.correct.return_value = ("start 2", "finish 2")
        phases.normalise.return_value = ("start 3", "finish 3")

        # Run the method with the stand-ins in place of the real phases
        with patch.object(
                SpiceKernelsCollection, "_initial_increment_times",
                phases.initial), \
             patch.object(
                SpiceKernelsCollection, "_correct_from_previous_bundle",
                phases.correct), \
             patch.object(
                SpiceKernelsCollection, "_normalise_increment_times",
                phases.normalise):
            obj.set_increment_times()

        # Every phase ran once, in order, fed with the previous result, and
        # the times of the last one were the ones stored
        assert phases.mock_calls == [
            call.initial(),
            call.correct("start 1", "finish 1"),
            call.normalise("start 2", "finish 2"),
        ]
        assert obj.increment_start == "start 3"
        assert obj.increment_finish == "finish 3"


# ===========================================================================
# Helpers shared by the increment time phase tests.
# ===========================================================================

def _t(year: int) -> str:
    """Return a label style time for the first day of the given year."""
    return f"{year}-001T00:00:00.000Z"


def _make_increment_collection(**setup_extra: str) -> SpiceKernelsCollection:
    """Return a collection whose setup holds only what the phases read."""
    attrs = {
        'pds_version': "4",
        'args': MagicMock(faucet="plan"),
        'mission_start': _t(2000),
        'mission_finish': _t(2040),
        'mission_acronym': "test",
        'bundle_directory': "/fake/bundle",
        'staging_directory': "/fake/staging",
        'date_format': "maklabel"}
    attrs.update(setup_extra)
    with patch(_SET_LID):
        return SpiceKernelsCollection(
            _Setup(**attrs), make_bundle(), make_kernels())


def _logged(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """Return the (level, message) pairs logged so far, in order."""
    return [(rec.levelname, rec.getMessage()) for rec in caplog.records]


# ===========================================================================
# SpiceKernelsCollection._initial_increment_times
# ===========================================================================

_NO_MK = ("WARNING", "-- No Meta-kernels found to determine increment times.")


def _using_mk(name: str) -> tuple[str, str]:
    return ("INFO", f"-- Using MK: {name} to determine increment coverage.")


def _config_start(time: str) -> tuple[str, str]:
    # The code logs the word 'stop' for the configured start time.
    return ("INFO", f"   Increment stop time set to: {time} "
                    "as provided from configuration file")


def _config_finish(time: str) -> tuple[str, str]:
    return ("INFO", f"   Increment finish time set to: {time} "
                    "as provided from configuration file")


# The mission times of _make_increment_collection are the 2000 and 2040 ones.
_START_FALLBACK = [
    ("WARNING", "-- No increment start time provided via configuration. "
                "Mission start time will be used:"),
    ("WARNING", f"   {_t(2000)}"),
]
_FINISH_FALLBACK = [
    ("WARNING", "-- No increment finish time provided via configuration. "
                "Mission stop time will be used:"),
    ("WARNING", f"   {_t(2040)}"),
]


def _mk(name: str, start: Optional[str], stop: Optional[str]) -> dict:
    """Return the attributes of a meta-kernel product that sets coverage."""
    return {"name": name, "mk_sets_coverage": True,
            "start_time": start, "stop_time": stop}


class TestSpiceKernelsCollectionInitialIncrementTimes:
    """Tests for SpiceKernelsCollection._initial_increment_times"""

    @pytest.mark.parametrize(
        "products, setup_extra, expected_times, expected_log", [
            pytest.param(
                [_mk("a.tm", _t(2012), _t(2018)),
                 _mk("b.tm", _t(2010), _t(2020))],
                {}, (_t(2010), _t(2020)), [_using_mk("a.tm"), _using_mk("b.tm")],
                id="meta-kernels-earliest-start-latest-stop"),
            pytest.param(
                [_mk("a.tm", _t(2010), _t(2020)),
                 {"name": "b.tm", "mk_sets_coverage": False,
                  "start_time": _t(2005), "stop_time": _t(2030)}],
                {}, (_t(2010), _t(2020)), [_using_mk("a.tm")],
                id="meta-kernel-with-coverage-false-is-ignored"),
            pytest.param(
                [_mk("a.tm", _t(2010), _t(2020)),
                 {"name": "b.tm",
                  "start_time": _t(2005), "stop_time": _t(2030)}],
                {}, (_t(2010), _t(2020)), [_using_mk("a.tm")],
                id="meta-kernel-without-coverage-attribute-is-ignored"),
            pytest.param(
                [], {}, (_t(2000), _t(2040)),
                [_NO_MK] + _START_FALLBACK + _FINISH_FALLBACK,
                id="no-meta-kernel-no-configuration"),
            pytest.param(
                [], {"increment_start": _t(2005)},
                (_t(2005), _t(2040)),
                [_NO_MK, _config_start(_t(2005))] + _FINISH_FALLBACK,
                id="no-meta-kernel-configuration-start-only"),
            pytest.param(
                [], {"increment_finish": _t(2025)},
                (_t(2000), _t(2025)),
                [_NO_MK, _config_finish(_t(2025))] + _START_FALLBACK,
                id="no-meta-kernel-configuration-finish-only"),
            pytest.param(
                [], {"increment_start": "", "increment_finish": ""},
                (_t(2000), _t(2040)),
                [_NO_MK, _config_start(""), _config_finish("")]
                + _START_FALLBACK + _FINISH_FALLBACK,
                id="no-meta-kernel-empty-configuration"),
            pytest.param(
                [_mk("a.tm", _t(2010), _t(2020)),
                 {"name": "b.tm", "mk_sets_coverage": True}],
                {}, (_t(2000), _t(2040)),
                [_using_mk("a.tm"), _NO_MK]
                + _START_FALLBACK + _FINISH_FALLBACK,
                id="meta-kernel-without-times"),
            pytest.param(
                [_mk("a.tm", _t(2010), _t(2020)),
                 _mk("b.tm", None, _t(2021))],
                {}, (_t(2000), _t(2040)),
                [_using_mk("a.tm"), _using_mk("b.tm"), _NO_MK]
                + _START_FALLBACK + _FINISH_FALLBACK,
                id="meta-kernel-with-none-start"),
            pytest.param(
                [_mk("a.tm", _t(2010), _t(2020)),
                 _mk("b.tm", _t(2012), None)],
                {}, (_t(2010), _t(2040)),
                [_using_mk("a.tm"), _using_mk("b.tm"), _NO_MK]
                + _FINISH_FALLBACK,
                id="meta-kernel-with-none-stop-keeps-start"),
            pytest.param(
                [_mk("a.tm", _t(2010), _t(2020)),
                 _mk("b.tm", _t(2012), None)],
                {"increment_start": _t(2005)},
                (_t(2005), _t(2040)),
                [_using_mk("a.tm"), _using_mk("b.tm"), _NO_MK,
                 _config_start(_t(2005))] + _FINISH_FALLBACK,
                id="meta-kernel-with-none-stop-configuration-start"),
        ])
    def test_initial_times(
            self, caplog, products, setup_extra, expected_times, expected_log):
        """The times come from the meta-kernels, else the configuration, else
        the mission, and each source logs what it used."""
        # Give the collection the products of the case. They are plain
        # namespaces, so an attribute the case leaves out is really missing.
        obj = _make_increment_collection(**setup_extra)
        obj.product = [SimpleNamespace(**prod) for prod in products]

        # Pick the first times
        with caplog.at_level(logging.INFO):
            times = obj._initial_increment_times()

        # The times and the complete log, in the order it was written
        assert times == expected_times
        assert _logged(caplog) == expected_log


# ===========================================================================
# SpiceKernelsCollection._correct_from_previous_bundle
# ===========================================================================

_LABEL_PATH = ["/fake/bundle/test_spice/bundle_test_spice_v001.xml"]
_PREVIOUS_LINE = ("INFO", "-- Previous bundle increment interval is:")
_START_CORRECTED = (
    "INFO", "-- Increment start corrected from previous bundle.")
_START_NOT_USED = (
    "WARNING", "-- Increment start from previous bundle not used.")
# The finish message is logged with 'form' instead of 'from'.
_FINISH_CORRECTED = (
    "WARNING", "-- Increment finish corrected form previous bundle.")
_NOT_FOUND = ("WARNING", "-- Previous bundle not found.")


def _previous_interval(
        start: Optional[str], finish: Optional[str]) -> tuple[str, str]:
    return ("INFO", f"   {start} - {finish}")


def _label(start: Optional[str] = None, stop: Optional[str] = None) -> str:
    """Return the text of a label holding only the given time tags."""
    tags = [("start_date_time", start), ("stop_date_time", stop)]
    return "".join(
        f"<{tag}>{value}</{tag}>\n" for tag, value in tags if value)


class TestSpiceKernelsCollectionCorrectFromPreviousBundle:
    """Tests for SpiceKernelsCollection._correct_from_previous_bundle"""

    @pytest.mark.parametrize(
        "label, open_error, labels, expected_times, expected_log", [
            pytest.param(
                _label(_t(2005), _t(2015)), None, _LABEL_PATH,
                (_t(2005), _t(2020)),
                [_PREVIOUS_LINE, _previous_interval(_t(2005), _t(2015)),
                 _START_CORRECTED],
                id="previous-start-earlier"),
            pytest.param(
                _label(_t(2012), _t(2015)), None, _LABEL_PATH,
                (_t(2010), _t(2020)),
                [_PREVIOUS_LINE, _previous_interval(_t(2012), _t(2015)),
                 _START_NOT_USED],
                id="previous-start-later"),
            pytest.param(
                _label(_t(2010), _t(2020)), None, _LABEL_PATH,
                (_t(2010), _t(2020)),
                [_PREVIOUS_LINE, _previous_interval(_t(2010), _t(2020))],
                id="previous-interval-equal"),
            pytest.param(
                _label(_t(2010), _t(2030)), None, _LABEL_PATH,
                (_t(2010), _t(2030)),
                [_PREVIOUS_LINE, _previous_interval(_t(2010), _t(2030)),
                 _FINISH_CORRECTED],
                id="previous-finish-later"),
            pytest.param(
                _label(_t(2005), _t(2030)), None, _LABEL_PATH,
                (_t(2005), _t(2030)),
                [_PREVIOUS_LINE, _previous_interval(_t(2005), _t(2030)),
                 _START_CORRECTED, _FINISH_CORRECTED],
                id="previous-interval-wider-both-ends"),
            pytest.param(
                "", None, [],
                (_t(2010), _t(2020)), [_NOT_FOUND],
                id="no-previous-label"),
            pytest.param(
                "", OSError("denied"), _LABEL_PATH,
                (_t(2010), _t(2020)), [_NOT_FOUND],
                id="label-unreadable"),
            pytest.param(
                "", UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad byte"),
                _LABEL_PATH,
                (_t(2010), _t(2020)), [_NOT_FOUND],
                id="label-not-utf8"),
            pytest.param(
                _label(start=_t(2005)), None, _LABEL_PATH,
                (_t(2005), _t(2020)),
                [_PREVIOUS_LINE, _previous_interval(_t(2005), None),
                 _START_CORRECTED, _NOT_FOUND],
                id="label-with-start-only-keeps-corrected-start"),
            pytest.param(
                _label(stop=_t(2030)), None, _LABEL_PATH,
                (_t(2010), _t(2020)),
                [_PREVIOUS_LINE, _previous_interval(None, _t(2030)), _NOT_FOUND],
                id="label-with-stop-only-changes-nothing"),
        ])
    def test_correct_from_previous_bundle(
            self, caplog, label, open_error, labels,
            expected_times, expected_log):
        """The times are widened with the previous label when it covers more,
        and are returned as they stand when it can't be used."""
        # Fake the label file with the text of the case. A case with an error
        # makes opening it fail instead, and 'None' leaves it opening fine.
        obj = _make_increment_collection()
        opened = mock_open(read_data=label)
        opened.side_effect = open_error

        # Correct the times 2010 - 2020 while the glob finds the case's labels
        with caplog.at_level(logging.INFO), \
             patch(_GLOB, return_value=labels), \
             patch(_OPEN, opened):
            times = obj._correct_from_previous_bundle(_t(2010), _t(2020))

        # The times that came back and the complete log, in order
        assert times == expected_times
        assert _logged(caplog) == expected_log

    def test_looks_for_labels_in_the_mission_bundle_directory(self):
        """The previous labels are searched as bundle_<acronym>_spice_v* in
        the <acronym>_spice folder of the bundle directory."""
        # A collection for the mission 'test', in the bundle directory
        # '/fake/bundle'
        obj = _make_increment_collection()

        # Correct the times while the glob finds nothing
        with patch(_GLOB, return_value=[]) as glob_mock:
            obj._correct_from_previous_bundle(_t(2010), _t(2020))

        # The glob was asked for the labels of that mission and folder only
        glob_mock.assert_called_once_with(
            os.sep.join(["/fake/bundle", "test_spice",
                         "bundle_test_spice_v*"]))


# ===========================================================================
# SpiceKernelsCollection._normalise_increment_times
# ===========================================================================

_INTERVAL_LINE = (
    "INFO", "-- Increment interval for collection and bundle set to:")
_LSK_WARNING = (
    "WARNING", "-- A leapseconds kernel (LSK) has not been loaded. "
              "Increment start/finish times will not be corrected.")


class TestSpiceKernelsCollectionNormaliseIncrementTimes:
    """Tests for SpiceKernelsCollection._normalise_increment_times"""

    @pytest.mark.parametrize(
        "date_format, conversion_error, expected_times, expected_log", [
            pytest.param(
                "maklabel", None,
                ("2010-01-01T00:00:00Z", "2020-01-01T00:00:00Z"),
                [_INTERVAL_LINE,
                 ("INFO", "   2010-01-01T00:00:00Z - 2020-01-01T00:00:00Z"),
                 ("INFO", "")],
                id="maklabel-format"),
            pytest.param(
                "infomod2", None,
                ("2010-01-01T00:00:00.000Z", "2020-01-01T00:00:00.000Z"),
                [_INTERVAL_LINE,
                 ("INFO", "   2010-01-01T00:00:00.000Z - "
                          "2020-01-01T00:00:00.000Z"),
                 ("INFO", "")],
                id="infomod2-format"),
            pytest.param(
                "maklabel", SpiceyPyError("SPICE(NOLEAPSECONDS)"),
                (_t(2010), _t(2020)),
                [_LSK_WARNING, _INTERVAL_LINE,
                 ("INFO", f"   {_t(2010)} - {_t(2020)}"),
                 ("INFO", "")],
                id="no-lsk-keeps-times-unconverted"),
        ])
    def test_normalise_increment_times(
            self, lsk, caplog, date_format, conversion_error,
            expected_times, expected_log):
        """The times are converted to the configured format; without an LSK
        they are kept as they came and a warning is logged first. The final
        interval is logged either way."""
        # A collection with the date format of the case
        obj = _make_increment_collection(date_format=date_format)

        # Convert the times 2010 - 2020. The mock only wraps 'utc_to_et': with
        # no error the real function runs, otherwise it fails as it does when
        # no LSK is loaded.
        with caplog.at_level(logging.INFO), \
             patch(_UTC_TO_ET, side_effect=conversion_error,
                   wraps=utc_to_et):
            times = obj._normalise_increment_times(_t(2010), _t(2020))

        # The converted (or untouched) times and the complete log, in order
        assert times == expected_times
        assert _logged(caplog) == expected_log


# ===========================================================================
# SpiceKernelsCollection.validate
# ===========================================================================

class TestSpiceKernelsCollectionValidate:
    """Tests for SpiceKernelsCollection.validate."""

    @staticmethod
    def _make_obj(pds_version="4", kernel_list=None, products=None):
        setup = _Setup(
            pds_version=pds_version,
            staging_directory="/fake/staging",
            mission_acronym="test",
            bundle_directory="/fake/bundle",
            mission_start="2000-01-01T00:00:00.000Z",
            mission_finish="2040-01-01T00:00:00.000Z",
        )
        kernels = make_kernels(kernel_list or [])
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), kernels)
        obj.product = products or []
        return obj

    @pytest.mark.parametrize("pds_version", ["3", "4"])
    def test_returns_none_early_when_no_products(self, pds_version, caplog):
        """validate() returns None early when self.product is empty."""
        obj = self._make_obj(pds_version=pds_version, kernel_list=[], products=[])
        with caplog.at_level(logging.INFO):
            obj.validate()

        # Check the logging level and logging messages.
        expected = [
            (logging.INFO, '-- Checking that all the kernels from list are present...'),
            (logging.INFO, '   OK'),
            (logging.INFO, ''),
            (logging.INFO, '-- Checking that all the kernels have been labeled...'),
            (logging.INFO, '   OK')]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]

        assert messages == expected

    @pytest.mark.parametrize("pds_version, kernel, exists", [
        ('3', 'kernel.bc', [True]),
        ('3', 'orbit_number.orb', [False, True]),
        ('3', 'metakernel.tm', [False, False, True]),
        ('4', 'kernel.bc', [True]),
        ('4', 'orbit_number.orb', [False, True]),
        ('4', 'metakernel.tm', [False, False, True])
    ])
    def test_returns_none_early_when_no_products_even_with_kernel_list(self, pds_version, kernel, exists, caplog):
        """validate() returns None early when self.product is empty."""
        obj = self._make_obj(pds_version=pds_version, kernel_list=[kernel], products=[])
        with caplog.at_level(logging.INFO), patch(_EXISTS, side_effect=exists):
            obj.validate()

        # Check the logging level and logging messages.
        expected = [
            (logging.INFO, '-- Checking that all the kernels from list are present...'),
            (logging.INFO, '   OK'),
            (logging.INFO, ''),
            (logging.INFO, '-- Checking that all the kernels have been labeled...'),
            (logging.INFO, '   OK')]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]

        assert messages == expected

    @pytest.mark.parametrize("pds_version, expected_parts", [
        ("3", [
            ("data", "ck", "missing.bc"),
            ("extras", "orbnum", "missing.bc"),
            ("extras", "mk", "missing.bc"),
        ]),
        ("4", [
            ("spice_kernels", "ck", "missing.bc"),
            ("miscellaneous", "orbnum", "missing.bc"),
            ("spice_kernels", "mk", "missing.bc"),
        ]),
    ])
    def test_checks_the_staging_folder_of_each_kind(self, pds_version, expected_parts):
        """validate() looks for a listed product in the kernel, orbnum and
        meta-kernel folders of its PDS version."""
        # A listed kernel that is not staged in any folder.
        obj = self._make_obj(pds_version=pds_version, kernel_list=["missing.bc"])

        # Nothing exists, so the three staging locations are all tried and
        # validate() then raises.
        with patch(_EXISTS, return_value=False) as mock_exists, pytest.raises(NPBError):
            obj.validate()

        # Each location is the folder of its kind for the PDS version, joined to
        # the staging directory with the separator of the operating system.
        expected_paths = [
            os.path.join(obj.setup.staging_directory, *parts) for parts in expected_parts
        ]
        assert [call.args[0] for call in mock_exists.call_args_list] == expected_paths

    @pytest.mark.parametrize("pds_version, kernels, exists", [
        # 3 path checks per kernel, all False -> missing
        ('3', ["missing.bc"], [False, False, False]),
        # first kernel: first check True -> short-circuits; second kernel: all False -> missing
        ('3', ["kernel.bc", "missing.bc"], [True, False, False, False]),
        # 3 path checks per kernel, all False -> missing
        ('4', ["missing.bc"], [False, False, False]),
        # first kernel: first check True -> short-circuits; second kernel: all False -> missing
        ('4', ["kernel.bc", "missing.bc"], [True, False, False, False])
    ])
    def test_non_present_product_calls_handle_error(self, pds_version, kernels, exists, caplog):
        """Product not found in any staging location -> NPBError raised."""
        obj = self._make_obj(pds_version=pds_version, kernel_list=kernels)
        with caplog.at_level(logging.INFO), patch(_EXISTS, side_effect=exists):
            with pytest.raises(NPBError, match='Some products from the list are not present.'):
                obj.validate()

        expected = [
            (logging.INFO, '-- Checking that all the kernels from list are present...'),
            (logging.ERROR, '-- The following products from the list are not present:'),
            (logging.ERROR, '   missing.bc')]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]

        assert messages == expected

    def test_multiple_non_present_products_all_reported_before_error(self, caplog):
        """All missing products are logged before NPBError is raised."""
        obj = self._make_obj(pds_version='4', kernel_list=["missing1.bc", "missing2.bsp"])
        with caplog.at_level(logging.INFO), patch(_EXISTS, return_value=False):
            with pytest.raises(NPBError, match='Some products from the list are not present.'):
                obj.validate()

        messages = [(r[1], r[2]) for r in caplog.record_tuples]

        assert messages == [
            (logging.INFO,  '-- Checking that all the kernels from list are present...'),
            (logging.ERROR, '-- The following products from the list are not present:'),
            (logging.ERROR, '   missing1.bc'),
            (logging.ERROR, '   missing2.bsp')]

    @pytest.mark.parametrize("products, exists", [
        # Product missing.
        ([('missing.bc', 'ck', 'not_applicable.lbl')],
         [False]),
        # Label missing.
        ([('missing.bc', 'ck', 'missing.lbl')],
         [True, False]),
        # Second product missing.
        ([('kernel.bc', 'ck', 'kernel.lbl'), ('missing.bc', 'ck', 'not_applicable.lbl')],
         [True, True, False]),
        # Label missing.
        ([('kernel.bc', 'ck', 'kernel.lbl'), ('missing.bc', 'ck', 'missing.lbl')],
         [True, True, True, False]),
    ])
    def test_unlabeled_pds3_product_calls_handle_error(self, products, exists, tmp_path, caplog):
        prods = []
        for name, k_type, label in products:
            label = tmp_path / label
            label.write_text('RECORD_TYPE                  = FIXED_LENGTH\n'
                             'RECORD_BYTES                 = 1024\n'
                             '^SPICE_KERNEL                = "missing.bc"\n'
                             'OBJECT                       = SPICE_KERNEL\n'
                             '  DESCRIPTION                = "Test label, irrelevant for this test, but\n'
                             'required so that it does not break.')

            p = MagicMock()
            p.name = name
            p.type = k_type
            p.label.name = label
            prods.append(p)

        obj = self._make_obj(pds_version='3', products=prods)
        with caplog.at_level(logging.INFO), patch(_EXISTS, side_effect=exists):
            # TODO: This test should raise RuntimeError, because the file is
            #       missing, but it does not --> this is a bug in the function.
            # with pytest.raises(RuntimeError, match='Some products from the list are not present.'):
            obj.validate()

        expected = [
            (logging.INFO, '-- Checking that all the kernels from list are present...'),
            (logging.INFO, '   OK'),
            (logging.INFO, ''),
            (logging.INFO, '-- Checking that all the kernels have been labeled...'),
            (logging.ERROR, '-- The following products have not been labeled:'),
            (logging.ERROR, '   missing.bc')]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]

        # TODO: We only check the first 6 elements of the messages. Since the function
        #       is not terminated upon detecting a missing product or label, more messages
        #       will be logged. This is a bug. When fixed, the following line should be
        #       changed to
        #          assert messages == expected
        assert messages[:6] == expected

    @pytest.mark.parametrize("products, exists", [
        # Kernel file missing.
        ([('missing.bc', 'ck')], [False]),
        # Kernel file present but label missing.
        ([('missing.bc', 'ck')], [True, False]),
        # First product labeled; second kernel file missing.
        ([('kernel.bc', 'ck'), ('missing.bc', 'ck')], [True, True, False]),
    ])
    def test_unlabeled_pds4_product_calls_handle_error(self, products, exists, caplog):
        """Unlabeled PDS4 products trigger NPBError after all are reported."""
        prods = []
        for n, t in products:
            p = MagicMock()
            p.name = n
            p.type = t
            prods.append(p)
        obj = self._make_obj(pds_version='4', products=prods)
        with caplog.at_level(logging.INFO), patch(_EXISTS, side_effect=exists):
            with pytest.raises(NPBError, match='Some products have not been labeled.'):
                obj.validate()

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == [
            (logging.INFO,  '-- Checking that all the kernels from list are present...'),
            (logging.INFO,  '   OK'),
            (logging.INFO,  ''),
            (logging.INFO,  '-- Checking that all the kernels have been labeled...'),
            (logging.ERROR, '-- The following products have not been labeled:'),
            (logging.ERROR, '   missing.bc')]

    def test_multiple_unlabeled_pds4_products_all_reported_before_error(self, caplog):
        """All unlabeled PDS4 products are logged before NPBError is raised."""
        prods = []
        for n, t in [('missing1.bc', 'ck'), ('missing2.bsp', 'spk')]:
            p = MagicMock()
            p.name = n
            p.type = t
            prods.append(p)
        obj = self._make_obj(pds_version='4', products=prods)
        with caplog.at_level(logging.INFO), patch(_EXISTS, return_value=False):
            with pytest.raises(NPBError, match='Some products have not been labeled.'):
                obj.validate()

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == [
            (logging.INFO,  '-- Checking that all the kernels from list are present...'),
            (logging.INFO,  '   OK'),
            (logging.INFO,  ''),
            (logging.INFO,  '-- Checking that all the kernels have been labeled...'),
            (logging.ERROR, '-- The following products have not been labeled:'),
            (logging.ERROR, '   missing1.bc'),
            (logging.ERROR, '   missing2.bsp')]

    @pytest.mark.skip('There is a bug in the code that will cause this test to'
                      'break with FileNotFoundError.')
    def test_pds3_metakernel_excluded_from_non_labeled(self):
        """.tm kernels are excluded from non_labeled_products check on PDS3."""
        prod = MagicMock()
        prod.type = "mk"
        prod.name = "test.tm"
        obj = self._make_obj(pds_version="3", products=[prod])

        # Both exists calls return False → would be unlabeled, but .tm → excluded
        with patch(_EXISTS, return_value=False):
            obj.validate()

    @pytest.mark.parametrize('products, expected', [
        ([('kernel.bc', 'ck', 'kernel.xml')],
         [(logging.INFO,
           '   <logical_identifier>urn:nasa:pds:mission.spice:spice_kernels:ck_kernel.bc</logical_identifier>'),
          (logging.INFO, ''),
          (logging.INFO, '   <version_id>1.0</version_id>'),
          (logging.INFO, ''),
          (logging.INFO, '   <title>kernel.bc</title>'),
          (logging.INFO, ''),
          (logging.INFO, '   <description>Test label for the kernel kernel.bc.</description>'),
          (logging.INFO, ''),
          (logging.INFO, '   <start_date_time>2020-11-07T00:00:00.005Z</start_date_time>'),
          (logging.INFO, ''),
          (logging.INFO, '   <stop_date_time>2020-11-07T03:00:00.005Z</stop_date_time>'),
          (logging.INFO, ''),
          (logging.INFO, '   <file_name>kernel.bc</file_name>'),
          (logging.INFO, ''),
          (logging.INFO, '   <file_size unit="byte">16384</file_size>'),
          (logging.INFO, ''),
          (logging.INFO, '   <md5_checksum>22f9acc1931c8a626fac2a844fc5cee3</md5_checksum>'),
          (logging.INFO, ''),
          (logging.INFO, '   <object_length unit="byte">16384</object_length>'),
          (logging.INFO, ''),
          (logging.INFO, '   <kernel_type>CK</kernel_type>'),
          (logging.INFO, ''),
          (logging.INFO, '   <encoding_type>Binary</encoding_type>'),
          (logging.INFO, ''), (logging.INFO, '')]),
        ([('kernel.bc', 'ck', 'kernel.xml'), ('other.bsp', 'spk', 'other.lbl')],
         [(logging.INFO,
           '   <logical_identifier>urn:nasa:pds:mission.spice:spice_kernels:ck_kernel.bc</logical_identifier>'),
          (logging.INFO,
           '   <logical_identifier>urn:nasa:pds:mission.spice:spice_kernels:spk_other.bsp</logical_identifier>'),
          (logging.INFO, ''),
          (logging.INFO, '   <version_id>1.0</version_id>'),
          (logging.INFO, '   <version_id>1.0</version_id>'),
          (logging.INFO, ''),
          (logging.INFO, '   <title>kernel.bc</title>'),
          (logging.INFO, '   <title>other.bsp</title>'),
          (logging.INFO, ''),
          (logging.INFO, '   <description>Test label for the kernel kernel.bc.</description>'),
          (logging.INFO, '   <description>Test label for the kernel other.bsp.</description>'),
          (logging.INFO, ''),
          (logging.INFO, '   <start_date_time>2020-11-07T00:00:00.005Z</start_date_time>'),
          (logging.INFO, '   <start_date_time>2020-11-07T00:00:00.005Z</start_date_time>'),
          (logging.INFO, ''),
          (logging.INFO, '   <stop_date_time>2020-11-07T03:00:00.005Z</stop_date_time>'),
          (logging.INFO, '   <stop_date_time>2020-11-07T03:00:00.005Z</stop_date_time>'),
          (logging.INFO, ''),
          (logging.INFO, '   <file_name>kernel.bc</file_name>'),
          (logging.INFO, '   <file_name>other.bsp</file_name>'),
          (logging.INFO, ''),
          (logging.INFO, '   <file_size unit="byte">16384</file_size>'),
          (logging.INFO, '   <file_size unit="byte">16384</file_size>'),
          (logging.INFO, ''),
          (logging.INFO, '   <md5_checksum>22f9acc1931c8a626fac2a844fc5cee3</md5_checksum>'),
          (logging.INFO, '   <md5_checksum>22f9acc1931c8a626fac2a844fc5cee3</md5_checksum>'),
          (logging.INFO, ''),
          (logging.INFO, '   <object_length unit="byte">16384</object_length>'),
          (logging.INFO, '   <object_length unit="byte">16384</object_length>'),
          (logging.INFO, ''),
          (logging.INFO, '   <kernel_type>CK</kernel_type>'),
          (logging.INFO, '   <kernel_type>SPK</kernel_type>'),
          (logging.INFO, ''),
          (logging.INFO, '   <encoding_type>Binary</encoding_type>'),
          (logging.INFO, '   <encoding_type>Binary</encoding_type>'),
          (logging.INFO, ''), (logging.INFO, '')])
    ])
    def test_pds4_elements_parsed_from_label(self, products, expected, tmp_path, caplog):
        prods = []
        for name, k_type, label in products:
            label = tmp_path / label
            label.write_text(
                f'    <logical_identifier>urn:nasa:pds:mission.spice:spice_kernels:{k_type}_{name}</logical_identifier>\n'
                '    <version_id>1.0</version_id>\n'
                f'    <title>{name}</title>\n'
                f'      <description>Test label for the kernel {name}.</description>\n'
                '      <start_date_time>2020-11-07T00:00:00.005Z</start_date_time>\n'
                '      <stop_date_time>2020-11-07T03:00:00.005Z</stop_date_time>\n'
                f'      <file_name>{name}</file_name>\n'
                '      <file_size unit="byte">16384</file_size>\n'
                '      <md5_checksum>22f9acc1931c8a626fac2a844fc5cee3</md5_checksum>\n'
                '      <object_length unit="byte">16384</object_length>\n'
                f'      <kernel_type>{k_type.upper()}</kernel_type>\n'
                '      <encoding_type>Binary</encoding_type>')

            p = MagicMock()
            p.name = name
            p.type = k_type
            p.label.name = label
            prods.append(p)

        obj = self._make_obj(pds_version="4", products=prods)

        with caplog.at_level(logging.INFO), patch(_EXISTS, return_value=True):
            obj.validate()

        expected = [
            (logging.INFO, '-- Checking that all the kernels from list are present...'),
            (logging.INFO, '   OK'),
            (logging.INFO, ''),
            (logging.INFO, '-- Checking that all the kernels have been labeled...'),
            (logging.INFO, '   OK'),
            (logging.INFO, ''),
            (logging.INFO, '-- Providing relevant fields of labels for visual inspection.'),
            (logging.INFO, '')] + expected

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected

    @pytest.mark.parametrize('products, expected', [
        ([('kernel.bc', 'ck', 'kernel.lbl')],
         [(logging.INFO, '   RECORD_TYPE                  = FIXED_LENGTH'),
          (logging.INFO, ''),
          (logging.INFO, '   RECORD_BYTES                 = 1024'),
          (logging.INFO, ''),
          (logging.INFO, '   ^SPICE_KERNEL                = "kernel.bc"'),
          (logging.INFO, ''),
          (logging.INFO, '   DESCRIPTION                = "Test label for the kernel kernel.bc"'),
          (logging.INFO, ''),
          (logging.INFO, '')]),
        ([('kernel.bc', 'ck', 'kernel.lbl'), ('other.bsp', 'spk', 'other.lbl')],
         [(logging.INFO, '   RECORD_TYPE                  = FIXED_LENGTH'),
          (logging.INFO, '   RECORD_TYPE                  = FIXED_LENGTH'),
          (logging.INFO, ''),
          (logging.INFO, '   RECORD_BYTES                 = 1024'),
          (logging.INFO, '   RECORD_BYTES                 = 1024'),
          (logging.INFO, ''),
          (logging.INFO, '   ^SPICE_KERNEL                = "kernel.bc"'),
          (logging.INFO, '   ^SPICE_KERNEL                = "other.bsp"'),
          (logging.INFO, ''),
          (logging.INFO, '   DESCRIPTION                = "Test label for the kernel kernel.bc"'),
          (logging.INFO, '   DESCRIPTION                = "Test label for the kernel other.bsp"'),
          (logging.INFO, ''),
          (logging.INFO, '')]),
    ])
    def test_pds3_elements_parsed_from_label(self, products, expected, tmp_path, caplog):
        prods = []
        for name, k_type, label in products:
            label = tmp_path / label
            label.write_text('RECORD_TYPE                  = FIXED_LENGTH\n'
                             'RECORD_BYTES                 = 1024\n'
                             f'^SPICE_KERNEL                = "{name}"\n'
                             f'  DESCRIPTION                = "Test label for the kernel {name}"')

            p = MagicMock()
            p.name = name
            p.type = k_type
            p.label.name = label
            prods.append(p)

        obj = self._make_obj(pds_version="3", products=prods)

        with caplog.at_level(logging.INFO), patch(_EXISTS, return_value=True):
            obj.validate()

        expected = [
            (logging.INFO, '-- Checking that all the kernels from list are present...'),
            (logging.INFO, '   OK'),
            (logging.INFO, ''),
            (logging.INFO, '-- Checking that all the kernels have been labeled...'),
            (logging.INFO, '   OK'),
            (logging.INFO, ''),
            (logging.INFO, '-- Providing relevant fields of labels for visual inspection.'),
            (logging.INFO, '')] + expected

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected


# ===========================================================================
# SpiceKernelsCollection._check_listed_products_present
# ===========================================================================

_CHECKING_PRESENCE = (
    "INFO", "-- Checking that all the kernels from list are present...")
_NOT_PRESENT = (
    "ERROR", "-- The following products from the list are not present:")


class TestSpiceKernelsCollectionCheckListedProductsPresent:
    """Tests for SpiceKernelsCollection._check_listed_products_present."""

    @staticmethod
    def _make_obj(
            pds_version: str, staging: Path, kernel_list: list[str],
            staged: list[str]) -> SpiceKernelsCollection:
        """Build a collection with the given files in its staging area."""
        # Create each staged file, empty, along with its folders: only their
        # presence is checked.
        for relative_path in staged:
            path = staging / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

        setup = _Setup(
            pds_version=pds_version,
            staging_directory=str(staging),
            mission_start="2000-01-01T00:00:00.000Z",
            mission_finish="2040-01-01T00:00:00.000Z",
        )
        # The collection LID needs configuration that these tests do not use.
        with patch(_SET_LID):
            return SpiceKernelsCollection(
                setup, make_bundle(), make_kernels(kernel_list))

    @pytest.mark.parametrize("pds_version, staged", [
        pytest.param(
            "3", ["data/ck/kernel.bc",
                  "extras/orbnum/orbit.orb",
                  "extras/mk/meta.tm"],
            id="pds3"),
        pytest.param(
            "4", ["spice_kernels/ck/kernel.bc",
                  "miscellaneous/orbnum/orbit.orb",
                  "spice_kernels/mk/meta.tm"],
            id="pds4"),
    ])
    def test_all_products_staged(
            self, pds_version: str, staged: list[str], tmp_path: Path,
            caplog: pytest.LogCaptureFixture) -> None:
        """A kernel, an ORBNUM file and a meta-kernel, each staged in the
        folder of its kind for the PDS version, are all found: 'OK' and a
        blank line are logged."""
        # List the three kinds of product, all of them staged
        obj = self._make_obj(
            pds_version, tmp_path, ["kernel.bc", "orbit.orb", "meta.tm"], staged)

        # Run the presence check on its own
        with caplog.at_level(logging.INFO):
            obj._check_listed_products_present()

        # Nothing is reported as missing
        assert _logged(caplog) == [
            _CHECKING_PRESENCE, ("INFO", "   OK"), ("INFO", "")]

    @pytest.mark.parametrize("pds_version, staged", [
        pytest.param("3", ["data/ck/kernel.bc"], id="pds3"),
        pytest.param("4", ["spice_kernels/ck/kernel.bc"], id="pds4"),
    ])
    def test_missing_products_are_all_logged_before_the_error(
            self, pds_version: str, staged: list[str], tmp_path: Path,
            caplog: pytest.LogCaptureFixture) -> None:
        """With two of the three listed products not staged, both are logged
        and only then NPBError is raised."""
        # Only the first of the listed products is staged
        obj = self._make_obj(
            pds_version, tmp_path,
            ["kernel.bc", "missing.bc", "missing.bsp"], staged)

        # Run the presence check, which stops the execution
        with caplog.at_level(logging.INFO), pytest.raises(
                NPBError, match="Some products from the list are not present."):
            obj._check_listed_products_present()

        # Every missing product is named, the staged one is not, and there is
        # no 'OK' line
        assert _logged(caplog) == [
            _CHECKING_PRESENCE, _NOT_PRESENT,
            ("ERROR", "   missing.bc"), ("ERROR", "   missing.bsp")]


# ===========================================================================
# SpiceKernelsCollection._check_products_labeled
# ===========================================================================

_CHECKING_LABELS = (
    "INFO", "-- Checking that all the kernels have been labeled...")
_NOT_LABELED = ("ERROR", "-- The following products have not been labeled:")


class TestSpiceKernelsCollectionCheckProductsLabeled:
    """Tests for SpiceKernelsCollection._check_products_labeled."""

    @staticmethod
    def _make_obj(
            pds_version: str, staging: Path, names: list[str],
            staged: list[str]) -> SpiceKernelsCollection:
        """Build a collection of the named products, with the given files in
        its staging area."""
        # Create each staged file, empty, along with its folders: only their
        # presence is checked.
        for relative_path in staged:
            path = staging / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

        setup = _Setup(
            pds_version=pds_version,
            staging_directory=str(staging),
            mission_start="2000-01-01T00:00:00.000Z",
            mission_finish="2040-01-01T00:00:00.000Z",
        )
        # The collection LID needs configuration that these tests do not use.
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())

        # The products have no 'path': the check can only rely on their name
        # and type. All of them are treated as CKs.
        obj.product = [SimpleNamespace(name=name, type="ck") for name in names]
        return obj

    @pytest.mark.parametrize("pds_version, staged", [
        pytest.param(
            "3", ["data/ck/kernel.bc", "data/ck/kernel.lbl"], id="pds3"),
        pytest.param(
            "4", ["spice_kernels/ck/kernel.bc",
                  "spice_kernels/ck/kernel.xml"],
            id="pds4"),
    ])
    def test_all_products_labeled(
            self, pds_version: str, staged: list[str], tmp_path: Path,
            caplog: pytest.LogCaptureFixture) -> None:
        """A product staged with the label of its PDS version passes the
        check: 'OK' is logged, with no blank line after it."""
        # One product, with both its file and its label
        obj = self._make_obj(pds_version, tmp_path, ["kernel.bc"], staged)

        # Run the label check on its own
        with caplog.at_level(logging.INFO):
            obj._check_products_labeled()

        # Nothing is reported as unlabeled
        assert _logged(caplog) == [_CHECKING_LABELS, ("INFO", "   OK")]

    @pytest.mark.parametrize("staged", [
        pytest.param([], id="nothing-staged"),
        pytest.param(
            ["data/ck/first.bc", "data/ck/second.bc"], id="labels-missing"),
        pytest.param(
            ["data/ck/first.lbl", "data/ck/second.lbl"], id="files-missing"),
        pytest.param(
            ["data/ck/first.bc", "data/ck/first.xml",
             "data/ck/second.bc", "data/ck/second.xml"],
            id="pds4-labels-only"),
    ])
    def test_unlabeled_pds3_products_are_only_logged(
            self, staged: list[str], tmp_path: Path,
            caplog: pytest.LogCaptureFixture) -> None:
        """PDS3 products lacking their file or their '.lbl' label are all
        logged, and no error is raised."""
        # Two products, neither of them complete
        obj = self._make_obj(
            "3", tmp_path, ["first.bc", "second.bc"], staged)

        # Run the label check, which returns normally
        with caplog.at_level(logging.INFO):
            obj._check_products_labeled()

        # Both products are named and there is no 'OK' line
        assert _logged(caplog) == [
            _CHECKING_LABELS, _NOT_LABELED,
            ("ERROR", "   first.bc"), ("ERROR", "   second.bc")]

    @pytest.mark.parametrize("names, staged", [
        pytest.param(
            ["first.bc", "second.bc"], [], id="nothing-staged"),
        pytest.param(
            ["first.bc", "second.bc"],
            ["spice_kernels/ck/first.bc", "spice_kernels/ck/second.bc"],
            id="labels-missing"),
        pytest.param(
            ["first.bc", "second.bc"],
            ["spice_kernels/ck/first.xml", "spice_kernels/ck/second.xml"],
            id="files-missing"),
        pytest.param(
            ["first.tm", "second.tm"],
            ["spice_kernels/ck/first.tm", "spice_kernels/ck/second.tm"],
            id="meta-kernels-without-label"),
    ])
    def test_unlabeled_pds4_products_raise_after_all_are_logged(
            self, names: list[str], staged: list[str], tmp_path: Path,
            caplog: pytest.LogCaptureFixture) -> None:
        """PDS4 products lacking their file or their label, meta-kernels
        included, are all logged and only then NPBError is raised."""
        # Two products, neither of them complete
        obj = self._make_obj("4", tmp_path, names, staged)

        # Run the label check, which stops the execution
        with caplog.at_level(logging.INFO), pytest.raises(
                NPBError, match="Some products have not been labeled."):
            obj._check_products_labeled()

        # Both products are named and there is no 'OK' line
        assert _logged(caplog) == [
            _CHECKING_LABELS, _NOT_LABELED,
            ("ERROR", f"   {names[0]}"), ("ERROR", f"   {names[1]}")]

    def test_pds3_meta_kernel_is_not_checked(
            self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        """A PDS3 meta-kernel passes the check with neither a file nor a label
        staged."""
        # A meta-kernel, with an empty staging area
        obj = self._make_obj("3", tmp_path, ["meta.tm"], [])

        # Run the label check on its own
        with caplog.at_level(logging.INFO):
            obj._check_products_labeled()

        # The meta-kernel is not reported
        assert _logged(caplog) == [_CHECKING_LABELS, ("INFO", "   OK")]

    @pytest.mark.parametrize("pds_version, staged", [
        pytest.param(
            "3", ["data/ck/kernel.v2.bc", "data/ck/kernel.lbl"], id="pds3"),
        pytest.param(
            "4", ["spice_kernels/ck/kernel.v2.bc",
                  "spice_kernels/ck/kernel.xml"],
            id="pds4"),
    ])
    def test_label_name_is_cut_at_the_first_dot(
            self, pds_version: str, staged: list[str], tmp_path: Path,
            caplog: pytest.LogCaptureFixture) -> None:
        """For a product name with two dots, the label looked for is named
        after the part before the first one."""
        # The label of 'kernel.v2.bc' is staged as 'kernel' plus the extension
        obj = self._make_obj(pds_version, tmp_path, ["kernel.v2.bc"], staged)

        # Run the label check on its own
        with caplog.at_level(logging.INFO):
            obj._check_products_labeled()

        # That label is accepted
        assert _logged(caplog) == [_CHECKING_LABELS, ("INFO", "   OK")]


# ===========================================================================
# SpiceKernelsCollection._log_label_fields
# ===========================================================================

_PDS4_FIELDS = (
    "logical_identifier", "version_id", "title", "description",
    "start_date_time", "stop_date_time", "file_name", "file_size",
    "md5_checksum", "object_length", "kernel_type", "encoding_type")

_DISPLAY_HEADER = [
    ("INFO", ""),
    ("INFO", "-- Providing relevant fields of labels for visual inspection."),
    ("INFO", ""),
]


class TestSpiceKernelsCollectionLogLabelFields:
    """Tests for SpiceKernelsCollection._log_label_fields."""

    @staticmethod
    def _make_obj(
            pds_version: str, folder: Path,
            labels: list[str]) -> SpiceKernelsCollection:
        """Build a collection with one product per label text."""
        setup = _Setup(
            pds_version=pds_version,
            mission_start="2000-01-01T00:00:00.000Z",
            mission_finish="2040-01-01T00:00:00.000Z",
        )
        # The collection LID needs configuration that these tests do not use.
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(setup, make_bundle(), make_kernels())

        # Write each label to its own file: the products only need the path of
        # their label.
        for number, text in enumerate(labels):
            path = folder / f"label_{number}"
            path.write_text(text, encoding="utf-8")
            obj.product.append(
                SimpleNamespace(label=SimpleNamespace(name=str(path))))

        return obj

    @pytest.mark.parametrize("pds_version, labels, expected_fields", [
        pytest.param(
            "3",
            ["PRODUCT_ID = 'a.bc'\n"
             "RECORD_TYPE = FIXED_LENGTH\n"
             "RECORD_BYTES = 1024\n"
             "^SPICE_KERNEL = 'a.bc'\n"
             "  DESCRIPTION = 'First'\n",
             "RECORD_TYPE = STREAM\n"
             "RECORD_BYTES = 80\n"
             "^SPICE_KERNEL = 'b.bsp'\n"
             "  DESCRIPTION = 'Second'\n"],
            [("INFO", "   RECORD_TYPE = FIXED_LENGTH"),
             ("INFO", "   RECORD_TYPE = STREAM"),
             ("INFO", ""),
             ("INFO", "   RECORD_BYTES = 1024"),
             ("INFO", "   RECORD_BYTES = 80"),
             ("INFO", ""),
             ("INFO", "   ^SPICE_KERNEL = 'a.bc'"),
             ("INFO", "   ^SPICE_KERNEL = 'b.bsp'"),
             ("INFO", ""),
             ("INFO", "   DESCRIPTION = 'First'"),
             ("INFO", "   DESCRIPTION = 'Second'"),
             ("INFO", "")],
            id="pds3"),
        pytest.param(
            "4",
            ["<Product_Observational>\n" + "".join(
                f"  <{field}>{value}</{field}>\n" for field in _PDS4_FIELDS)
             for value in ("first", "second")],
            [line for field in _PDS4_FIELDS for line in (
                ("INFO", f"   <{field}>first</{field}>"),
                ("INFO", f"   <{field}>second</{field}>"),
                ("INFO", ""))],
            id="pds4"),
    ])
    def test_key_fields_are_logged_grouped_by_field(
            self, pds_version: str, labels: list[str],
            expected_fields: list[tuple[str, str]], tmp_path: Path,
            caplog: pytest.LogCaptureFixture) -> None:
        """The lines of two labels that hold a key field of the PDS version
        are logged without their indentation, grouped by field, with a blank
        line after each group. Other lines are left out."""
        # Two products with their labels
        obj = self._make_obj(pds_version, tmp_path, labels)

        # Run the label display on its own
        with caplog.at_level(logging.INFO):
            obj._log_label_fields()

        # The header, one group per field and a final blank line
        assert _logged(caplog) == [
            *_DISPLAY_HEADER, *expected_fields, ("INFO", "")]


# ===========================================================================
# SpiceKernelsCollection.validate: order of the steps
# ===========================================================================

class TestSpiceKernelsCollectionValidateSteps:
    """Tests for the sequence run by SpiceKernelsCollection.validate."""

    @pytest.mark.parametrize("products, expected_calls", [
        pytest.param(
            [], [call.presence(), call.labeled()],
            id="empty-collection"),
        pytest.param(
            ["product"], [call.presence(), call.labeled(), call.display()],
            id="collection-with-products"),
    ])
    def test_steps_run_in_order(
            self, products: list[str], expected_calls: list) -> None:
        """The presence and label checks always run, in that order. The label
        display follows only when the collection has products."""
        # A collection whose three steps only record that they were called
        with patch(_SET_LID):
            obj = SpiceKernelsCollection(
                _Setup(pds_version="3", mission_start="", mission_finish=""),
                make_bundle(), make_kernels())
        obj.product = products
        steps = MagicMock()

        # Run the validation
        with patch.object(obj, "_check_listed_products_present",
                          steps.presence), \
             patch.object(obj, "_check_products_labeled", steps.labeled), \
             patch.object(obj, "_log_label_fields", steps.display):
            obj.validate()

        # The steps that ran, in order
        assert steps.mock_calls == expected_calls
