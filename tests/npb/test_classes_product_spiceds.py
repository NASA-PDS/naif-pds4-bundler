"""Unit tests for the SpicedsProduct class."""
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch, PropertyMock

import pytest

from pds.naif_pds4_bundler.classes.product.product_pds4 import PDS4Product
from pds.naif_pds4_bundler.classes.product.product_spiceds import SpicedsProduct
from pds.naif_pds4_bundler.classes.exceptions import NPBError
from pds.naif_pds4_bundler.classes.run_state import RunState

# Module path used as the anchor for every patch target.
_MODULE = 'pds.naif_pds4_bundler.classes.product.product_spiceds'
# Where Product is defined, to patch the methods the spiceds inherits.
_BASE = 'pds.naif_pds4_bundler.classes.product.product.Product'
# find_latest_versioned_file globs candidates itself now via Path.glob, so
# that's what's patched here instead of anything in this module.
_GLOB_GLOB = 'pathlib.Path.glob'
# Previous spiceds that the glob finds in the tests that reuse it.
_PREVIOUS_SPICEDS = '/bundle/insight_spice/document/spiceds_v005.html'


# ---------------------------------------------------------------------------
# Factory helpers
# ---------------------------------------------------------------------------

def make_setup(spiceds='/input/spiceds.html', increment=False, diff=False,
               staging_directory='/staging', bundle_directory='/bundle',
               working_directory='/work', root_dir='/root',
               mission_acronym='insight',
               logical_identifier='urn:nasa:pds:insight_spice',
               eol_pds4='\r\n'):
    """Return a minimal mock Setup object for SpicedsProduct tests.
    """
    setup = MagicMock()
    setup.spiceds = spiceds
    setup.increment = increment
    setup.args.diff = diff
    setup.staging_directory = staging_directory
    setup.bundle_directory = bundle_directory
    setup.working_directory = working_directory
    setup.root_dir = root_dir
    setup.mission_acronym = mission_acronym
    setup.logical_identifier = logical_identifier
    setup.eol_pds4 = eol_pds4
    return setup


def make_collection(name='document'):
    """Return a minimal mock collection object"""
    collection = MagicMock()
    collection.name = name
    return collection


def make_spiceds_without_init(**attrs):
    """Build a SpicedsProduct bypassing ``__init__``.

    The single-method test classes (``_check_cr``, ``_check_product``,
    ``_compare``) only need a few attributes on the instance, so constructing
    via ``__new__`` keeps each test focused on the method under test and avoids
    dragging the whole constructor in.
    """
    product = SpicedsProduct.__new__(SpicedsProduct)
    for key, value in attrs.items():
        setattr(product, key, value)
    return product


def base_init_patches(fake_product_init):
    """Return a fresh list of context managers isolating ``__init__``.

    Every constructor test that reaches the 'spiceds provided' tail needs the
    same external collaborators stubbed: the file copy into staging, the CR
    normalisation, the product self-check, the optional comparison and the
    base ``Product.__init__``. Labeling is no longer part of this
    constructor (it now happens in the pipeline), so there's nothing
    label-related left to stub here. A fresh list per call keeps the patch
    objects single-use.
    """
    return [
        patch(f'{_MODULE}.shutil.copy2'),
        patch.object(SpicedsProduct, '_check_cr'),
        patch.object(SpicedsProduct, '_check_product', return_value=True),
        patch.object(SpicedsProduct, '_compare'),
        patch(f'{_BASE}.__init__', autospec=True,
              side_effect=fake_product_init),
        patch(f'{_BASE}.derive_file_attributes')]


# ---------------------------------------------------------------------------
# __init__  (also exercises set_product_lid and set_product_vid)
# ---------------------------------------------------------------------------

class TestSpicedsProductInit:
    """Tests for __init__, set_product_lid and set_product_vid. The latter two
    are trivial setters invoked only from the constructor, so per the brief
    they are verified through the lid/vid attributes __init__ leaves behind
    rather than in isolation."""

    def test_init_no_increment_with_spiceds_provided(self, fake_product_init):
        # Common first-release path: no increment and a 'spiceds' provided.
        # Drives the whole tail of the constructor and pins down the derived
        # name/path/lid/vid plus the ordering side effects (copy, CR check,
        # product check).
        setup = make_setup(increment=False, diff=False)
        collection = make_collection(name='document')

        patches = base_init_patches(fake_product_init)
        with patches[0] as copy2, \
                patches[1] as check_cr, \
                patches[2] as check_product, \
                patches[3] as compare, \
                patches[4] as base_init, \
                patches[5]:
            product = SpicedsProduct(setup, collection)

        # Version 1 because there is no previous increment.
        assert product.version == 1
        assert product.latest_spiceds == ''

        # Name and staging path are derived from version + collection name.
        assert product.name == 'spiceds_v001.html'
        assert product.path == os.path.join('/staging', 'document',
                                            'spiceds_v001.html')

        # set_product_lid / set_product_vid results (lower-cased LID, '<v>.0').
        assert product.lid == 'urn:nasa:pds:insight_spice:document:spiceds'
        assert product.vid == '1.0'

        # self.mission is the whole setup object.
        assert product.mission is setup

        # new_product stays True and the constructor finished the happy path.
        assert product.new_product is True
        assert product.generated is True

        # External collaborators were invoked exactly as expected.
        copy2.assert_called_once_with('/input/spiceds.html', product.path)
        check_cr.assert_called_once_with()
        check_product.assert_called_once_with()
        base_init.assert_called_once()

        # diff is False so _compare must be skipped.
        compare.assert_not_called()

    def test_init_runs_compare_when_diff_enabled(self, fake_product_init):
        # When args.diff is truthy and the product is generated, _compare runs.
        setup = make_setup(increment=False, diff=True)
        collection = make_collection()

        patches = base_init_patches(fake_product_init)
        with patches[0], patches[1], \
                patches[2], patches[3] as compare, \
                patches[4], patches[5]:
            product = SpicedsProduct(setup, collection)

        compare.assert_called_once_with()
        assert product.generated is True

    def test_init_skips_compare_when_not_generated(self, fake_product_init):
        # When _check_product returns False the product is not generated, so
        # the comparison doesn't run either -- self.generated is also what
        # the pipeline reads to decide whether to build the label.
        setup = make_setup(increment=False, diff=True)
        collection = make_collection()

        patches = base_init_patches(fake_product_init)
        with patches[0], patches[1], \
                patch.object(SpicedsProduct, '_check_product', return_value=False), \
                patches[3] as compare, patches[4], patches[5]:
            product = SpicedsProduct(setup, collection)

        assert product.generated is False
        compare.assert_not_called()

    def test_init_increment_with_previous_version_and_new_spiceds(
            self, fake_product_init):
        # Increment + previous 'spiceds' files + a new 'spiceds' provided. glob
        # returns out-of-order versions; the constructor must sort them, pick
        # the highest, store it as latest_spiceds/latest_version and bump
        # version by one. Because a new 'spiceds' is also provided it continues
        # to the staging tail rather than early-returning.
        setup = make_setup(increment=True, spiceds='/input/spiceds.html')
        collection = make_collection(name='document')

        previous = [
            '/bundle/insight_spice/document/spiceds_v001.html',
            '/bundle/insight_spice/document/spiceds_v003.html',
            '/bundle/insight_spice/document/spiceds_v002.html']

        patches = base_init_patches(fake_product_init)
        with patch(_GLOB_GLOB, autospec=True, return_value=list(previous)) as glob_mock, \
                patches[0] as copy2, patches[1], patches[2], \
                patches[3], patches[4], patches[5]:
            product = SpicedsProduct(setup, collection)

        # The search path is bundle/<acronym>_spice/<collection>. Asserted as
        # a Path (via autospec=True, which makes the mock receive the
        # directory as its own argument) rather than a joined string, since
        # Path equality compares parsed components and is therefore correct
        # on both POSIX and Windows regardless of separator style.
        glob_mock.assert_called_once_with(
            Path('/bundle', 'insight_spice', 'document'), 'spiceds_v*.html')

        # Highest version after sorting is v003 -> new version is 4.
        # latest_version is now an int (parsed by find_latest_versioned_file)
        # rather than the raw zero-padded string.
        assert product.latest_version == 3
        assert product.latest_spiceds.name == 'spiceds_v003.html'
        assert product.version == 4
        assert product.name == 'spiceds_v004.html'
        assert product.vid == '4.0'
        copy2.assert_called_once()

    @pytest.mark.parametrize('attribute, expected', [
        pytest.param('generated', False, id='generated'),
        pytest.param('new_product', False, id='new_product'),
        pytest.param('name', 'spiceds_v005.html', id='name'),
        pytest.param('path', str(Path(_PREVIOUS_SPICEDS)), id='path'),
        pytest.param('version', 5, id='version'),
        pytest.param('latest_version', 5, id='latest_version'),
        pytest.param('vid', '5.0', id='vid'),
        pytest.param('lid', 'urn:nasa:pds:insight_spice:document:spiceds',
                     id='lid'),
    ])
    def test_init_reuses_previous_spiceds_as_it_is(self, attribute, expected):
        """With an increment, a previous spiceds and no new one, the product
        describes the existing file: same name, path and version, nothing
        generated and not a new product."""
        # An increment whose configuration provides no new spiceds.
        setup = make_setup(increment=True, spiceds='')
        collection = make_collection()

        # Build the product with the glob finding the previous v005 file.
        with patch(_GLOB_GLOB, return_value=[_PREVIOUS_SPICEDS]):
            product = SpicedsProduct(setup, collection)

        # The attribute describes the previous file, not a new v006 one.
        assert getattr(product, attribute) == expected

    def test_init_reuse_runs_base_init_without_deriving_file_attributes(
            self, fake_product_init):
        """Reusing the previous spiceds still runs the base constructor, but
        never derives file attributes: there is no staged file to hash."""
        # An increment whose configuration provides no new spiceds.
        setup = make_setup(increment=True, spiceds='')
        collection = make_collection()

        # Build the product with the base constructor replaced by a fake and
        # the derivation of file attributes by a mock, so both calls can be
        # inspected.
        with patch(_GLOB_GLOB, return_value=[_PREVIOUS_SPICEDS]), \
                patch(f'{_BASE}.__init__', autospec=True,
                      side_effect=fake_product_init) as base_init, \
                patch(f'{_BASE}.derive_file_attributes') as derive:
            product = SpicedsProduct(setup, collection)

        # The base constructor ran once for this product and nothing was
        # derived from a file.
        base_init.assert_called_once_with(product, setup)
        derive.assert_not_called()

    def test_reused_previous_spiceds_is_not_registered(self):
        """A reused previous spiceds adds nothing to the run records.

        With an increment, a previous spiceds on disk and no new spiceds in
        the configuration, the product is not generated and registering it
        leaves both the File List and the Checksum Registry empty.
        """
        # A previous spiceds exists, the configuration provides no new one,
        # and the run records start empty.
        setup = make_setup(increment=True, spiceds='')
        collection = make_collection()
        run_state = RunState()

        # Build the product (the glob is patched so that it finds the
        # previous file) and hand it over the way the pipeline does.
        with patch(_GLOB_GLOB, return_value=[_PREVIOUS_SPICEDS]):
            product = SpicedsProduct(setup, collection)
        run_state.register_product(product)

        # The previous file is reused as it is, so there is nothing to record.
        assert product.generated is False
        assert run_state.file_list == []
        assert run_state.checksum_registry == []

    def test_init_increment_no_previous_with_spiceds_provided(
            self, fake_product_init):
        # Increment but glob finds nothing, yet a spiceds is provided.
        # find_latest_versioned_file returns None -> the fallback branch sets
        # version 1 and empty latest_spiceds; NPBError must NOT fire because a
        # spiceds was supplied.
        setup = make_setup(increment=True, spiceds='/input/spiceds.html')
        collection = make_collection()

        patches = base_init_patches(fake_product_init)
        with patch(_GLOB_GLOB, return_value=[]), \
                patches[0], patches[1], patches[2], \
                patches[3], patches[4], patches[5]:
            product = SpicedsProduct(setup, collection)

        assert product.version == 1
        assert product.latest_spiceds == ''
        assert product.name == 'spiceds_v001.html'

    def test_init_increment_no_previous_no_spiceds_calls_handle_error(self):
        # Increment, no previous version AND no 'spiceds' -> NPBError raised.
        setup = make_setup(increment=True, spiceds='')
        collection = make_collection()

        with patch(_GLOB_GLOB, return_value=[]):
            with pytest.raises(
                NPBError,
                match='spiceds not provided and not available from previous releases.',
            ):
                SpicedsProduct(setup, collection)

    def test_init_no_increment_no_spiceds_calls_handle_error(self):
        # No increment and no spiceds -> NPBError raised on the else branch.
        setup = make_setup(increment=False, spiceds='')
        collection = make_collection()

        with pytest.raises(
            NPBError,
            match='spiceds not provided and not available from previous releases.',
        ):
            SpicedsProduct(setup, collection)

    def test_init_missing_spiceds_attribute_treated_as_empty(self):
        # If setup.spiceds is missing, the constructor's except AttributeError
        # must swallow it and treat 'spiceds' as empty, behaving exactly like
        # spiceds='' (here on the no-increment else branch). A mock with the
        # attribute deleted makes access raise AttributeError.
        setup = make_setup(increment=False)
        del setup.spiceds
        collection = make_collection()

        with pytest.raises(
            NPBError,
            match='spiceds not provided and not available from previous releases.',
        ):
            SpicedsProduct(setup, collection)

    def test_init_unexpected_spiceds_access_error_propagates(self):
        """A failure reading setup.spiceds that isn't "the attribute is missing"
        (here a RuntimeError, standing in for a real bug) must propagate, not be
        silently treated as spiceds='' - proving except AttributeError no longer
        masks it."""
        setup = make_setup(increment=False)

        # PropertyMock lets a MagicMock attribute raise on access instead of
        # just returning a value, unlike a plain assignment.
        type(setup).spiceds = PropertyMock(side_effect=RuntimeError("boom"))
        collection = make_collection()

        with pytest.raises(RuntimeError, match="boom"):
            SpicedsProduct(setup, collection)


# ---------------------------------------------------------------------------
# _check_cr
# ---------------------------------------------------------------------------

class TestSpicedsProductCheckCr:
    """ Tests for _check_cr, which normalises line endings via a temporary
    file."""

    # TODO: BUG, the temporary filename is built from date.today() formatted
    #       with '%H:%M:%S.%f'. A date object has no time component, so the
    #       suffix is always '00:00:00.000000' and the temp name is NOT unique
    #       across runs on the same day.

    def _make_product(self, tmp_path, content, eol_pds4='\r\n'):
        # Helper: create a product whose path points to a real file on disk.
        spiceds_path = tmp_path / 'spiceds_v001.html'
        spiceds_path.write_text(content, encoding='utf-8', newline='')
        setup = make_setup(eol_pds4=eol_pds4)
        return make_spiceds_without_init(path=str(spiceds_path), setup=setup), \
            spiceds_path

    def test_check_cr_no_change_removes_temporary_file(self, tmp_path):
        # When add_carriage_return is a no-op, filecmp reports temp == original,
        # so the temporary copy is removed and the original is preserved.
        # TODO: BUG; date.today() uses strftime with time directives
        #       (%H:%M:%S.%f) but date has no time component, so the suffix is
        #       always '00:00:00.000000'. Colons are illegal in filenames on
        #       Windows, so date is patched here to return a colon-free suffix
        #       until the bug is fixed.
        product, spiceds_path = self._make_product(tmp_path, 'line1\nline2\n')

        # add_carriage_return returns each line verbatim. Because the class
        # opens the file in text mode, only LF content round-trips byte-for-byte
        # (CRLF would be normalised to LF on read), so filecmp reports equality.
        mock_date = MagicMock()
        mock_date.strftime.return_value = '2026-06-29T000000.000000'

        with patch(f'{_MODULE}.date') as date_mock, \
                patch(f'{_MODULE}.add_carriage_return',
                      side_effect=lambda line, eol: line):
            date_mock.today.return_value = mock_date
            product._check_cr()

        leftovers = [p for p in tmp_path.iterdir() if p.name != spiceds_path.name]
        assert leftovers == []

    def test_check_cr_adds_cr_and_moves_temporary_over_original(self, tmp_path, caplog):
        # When CRs are added, the temp file differs from the original, so it is
        # moved over the original and the addition is logged. add_carriage_return
        # is simulated via a lambda that turns every LF into CRLF.
        product, spiceds_path = self._make_product(tmp_path, 'line1\nline2\n')

        mock_date = MagicMock()
        mock_date.strftime.return_value = '2026-06-29T000000.000000'
        with patch(f'{_MODULE}.date') as date_mock, \
                patch(f'{_MODULE}.add_carriage_return',
                      side_effect=lambda line, eol: line.replace('\n', '\r\n')):
            date_mock.today.return_value = mock_date
            with caplog.at_level(logging.INFO):
                product._check_cr()

        leftovers = [p for p in tmp_path.iterdir() if p.name != spiceds_path.name]
        assert leftovers == []

        expected = [
            (logging.INFO, '-- Carriage Return has been added to lines in the spiceds file.')]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected

    def test_check_cr_passes_eol_to_helper(self, tmp_path):
        # Each line is forwarded to add_carriage_return with the configured
        # eol_pds4.
        product, _ = self._make_product(tmp_path, 'a\nb\n', eol_pds4='\r\n')

        mock_date = MagicMock()
        mock_date.strftime.return_value = '2026-06-29T000000.000000'
        with patch(f'{_MODULE}.date') as date_mock, \
                patch(f'{_MODULE}.add_carriage_return',
                      side_effect=lambda line, eol: line) as helper:
            date_mock.today.return_value = mock_date
            product._check_cr()

        # Two lines -> two calls, each with the configured eol.
        assert helper.call_count == 2
        for call_args in helper.call_args_list:
            assert call_args.args[1] == '\r\n'


# ---------------------------------------------------------------------------
# _check_product
# ---------------------------------------------------------------------------

class TestSpicedsProductCheckProduct:
    """Tests for _check_product, which returns whether the product must be built."""

    def test_check_product_returns_true_when_no_latest(self):
        # With no previous spiceds, the product always needs generating.
        product = make_spiceds_without_init(latest_spiceds='', path='/ignored')
        assert product._check_product() is True

    def test_check_product_true_on_substantive_difference(self, tmp_path):
        # A real content difference (not just a 'Last update' line) forces
        # regeneration and must not delete the current product.
        current = tmp_path / 'spiceds_v002.html'
        latest = tmp_path / 'spiceds_v001.html'
        current.write_text('Intro\nBrand new paragraph\n', encoding='utf-8')
        latest.write_text('Intro\nOld paragraph\n', encoding='utf-8')

        product = make_spiceds_without_init(
            latest_spiceds=str(latest), path=str(current))

        assert product._check_product() is True

        # A substantive change must NOT delete the current product.
        assert current.exists()

    @pytest.mark.parametrize('current_text, latest_text', [
        ('Intro\nBody\n', 'Intro\nBody\n'),
        ('Intro\nLast update 2024\nBody\n', 'Intro\nLast update 2023\nBody\n')])
    def test_check_product_false_when_only_trivial_changes(
            self, tmp_path, current_text, latest_text, caplog):
        # Identical content, or only a 'Last update' line differing, means no
        # regeneration: the method returns False, removes the staged current
        # product and logs a warning.
        current = tmp_path / 'spiceds_v002.html'
        latest = tmp_path / 'spiceds_v001.html'
        current.write_text(current_text, encoding='utf-8')
        latest.write_text(latest_text, encoding='utf-8')

        product = make_spiceds_without_init(
            latest_spiceds=str(latest), path=str(current))

        with caplog.at_level(logging.INFO):
            result = product._check_product()

        assert result is False

        # The staged product is deleted when it does not need updating.
        assert not current.exists()

        expected = [
            (logging.WARNING, '-- spiceds document does not need to be updated.'),
            (logging.WARNING, ''),
        ]
        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected


# ---------------------------------------------------------------------------
# _compare
# ---------------------------------------------------------------------------

class TestSpicedsProductCompare:
    """Tests for _compare, which diffs the product against a reference
    'spiceds'."""

    def test_compare_uses_latest_previous_increment(self):
        # When previous-increment spiceds exist, the highest sorted one is used
        # as the fromfile and the product path as the tofile.
        setup = make_setup(diff=True)
        product = make_spiceds_without_init(
            setup=setup, name='spiceds_v004.html', path='/staging/spiceds_v004.html')

        found = [
            '/bundle/insight_spice/document/spiceds_v001.html',
            '/bundle/insight_spice/document/spiceds_v003.html',
            '/bundle/insight_spice/document/spiceds_v002.html']

        with patch(_GLOB_GLOB, autospec=True, return_value=list(found)) as glob_mock, \
                patch(f'{_MODULE}.compare_files') as compare_files:
            product._compare()

        # The glob targets the bundle document directory. Asserted as a Path
        # (via autospec=True, which makes the mock receive the directory as
        # its own argument) rather than a joined string, since Path equality
        # compares parsed components and is therefore correct on both POSIX
        # and Windows regardless of separator style.
        glob_mock.assert_called_once_with(
            Path('/bundle', 'insight_spice', 'document'), 'spiceds_v*.html')

        # fromfile is the highest sorted match (now a Path); tofile is the
        # product path (unchanged, a plain string).
        compare_files.assert_called_once_with(
            Path('/bundle/insight_spice/document/spiceds_v003.html'),
            '/staging/spiceds_v004.html', '/work', True)

    def test_compare_falls_back_to_insight_example(self, caplog):
        # With no previous increment (empty glob -> find_latest_versioned_file
        # returns None), _compare falls back to the bundled InSight sample and
        # logs the fallback.

        # TODO: BUG, _compare builds val_spd_path and the InSight fallback path
        #       with hardcoded '/' separators via f-strings, unlike __init__
        #       which uses os.sep. On Windows these forward-slash paths still
        #       work with the glob/open APIs but are inconsistent with the rest
        #       of the class.
        setup = make_setup(diff=True)
        product = make_spiceds_without_init(
            setup=setup, name='spiceds_v001.html', path='/staging/spiceds_v001.html')

        # Empty glob -> find_latest_versioned_file returns None -> fallback branch.
        with patch(_GLOB_GLOB, return_value=[]), \
                patch(f'{_MODULE}.compare_files') as compare_files:
            with caplog.at_level(logging.INFO):
                product._compare()

        # The InSight fallback path is also wrapped in Path() by _compare now.
        expected_from = Path('/root/data/insight_spice/document/spiceds_v002.html')
        compare_files.assert_called_once_with(
            expected_from, '/staging/spiceds_v001.html', '/work', True)

        expected = [
            (logging.WARNING, '-- No other version of spiceds_v001.html has been found.'),
            (logging.WARNING, '-- Comparing with default InSight example.'),
            (logging.INFO, '')]

        messages = [(r[1], r[2]) for r in caplog.record_tuples]
        assert messages == expected


# ===========================================================================
# SpicedsProduct hierarchy
# ===========================================================================

def test_archive_path_comes_from_the_pds4_base(tmp_path) -> None:
    """The archive path of a spiceds inside the '<acronym>_spice' directory
    starts below that directory, even if 'pds_version' says '3'. The spiceds
    is a PDS4 product.
    """
    # A spiceds built without running its constructor, inside a PDS4 bundle
    # directory. The setup claims PDS3, which would send the fallback of
    # Product to look for the volume id instead.
    setup = SimpleNamespace(pds_version='3', volume_id='maven_1001',
                            mission_acronym='maven')
    product = make_spiceds_without_init(
        setup=setup,
        _registered_path=str(
            tmp_path / 'maven_spice' / 'document' / 'spiceds_v001.html'))

    # Ask for the archive path.
    archive_path = product.archive_path

    # The path was cut at 'maven_spice', so the PDS4 base class answered and
    # the setup was not consulted.
    assert archive_path == Path('document', 'spiceds_v001.html')
    assert issubclass(SpicedsProduct, PDS4Product)
