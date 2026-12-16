"""Tests for KernelList class."""
from contextlib import AbstractContextManager
from contextlib import nullcontext
import os.path
import shutil
import sys
from datetime import datetime as real_datetime
import logging
from pathlib import Path
import re
from types import SimpleNamespace

import pytest
from spiceypy.utils.exceptions import SpiceyPyError

from pds.naif_pds4_bundler.classes.exceptions import NPBError
from pds.naif_pds4_bundler.classes.list import KernelList
from pds.naif_pds4_bundler.classes.list import KernelListEntries

# Get the directory where the test kernels are located.
KERNELS = Path(__file__).parent.parent / "naif_pds4_bundler" / "data" / "kernels"

# ---------------------------------------------------------------------------
# Constants shared by TestKernelListCheckProducts
# ---------------------------------------------------------------------------

# Checks that KernelList owns as private methods (named with a leading
# underscore), as opposed to the ones imported from the utils package.
_KERNEL_LIST_CHECKS = ('check_badchar', 'check_kernel_integrity',
                       'check_binary_endianness', 'check_permissions')

# Message logged and raised as RuntimeError when any product has errors.
_CHECK_FATAL_MESSAGE = 'Products listed above require work.'

# Message logged at INFO and printed to stdout when all checks pass.
_CHECK_SUCCESS_MESSAGE = '-- All products checks have succeeded.'

# Records that frame the PDS3 option display and the template check, and a
# mission template that accepts two options.
_PDS3_DISPLAY_HEADER = ('INFO', '-- Display all the MAKLABEL_OPTIONS:')
_PDS3_CHECK_HEADER = ('INFO', '-- Check that all template tags used in the '
                              'list are present in template:')
_PDS3_TEMPLATE = {'maklabel_options': {'OPT_A': 1, 'OPT_B': 2}}

# Release kernel lists with a single kernel each (the parser only needs the
# FILE line), and one that is not valid UTF-8.
_LIST_WITH_A = b'FILE = /ops/a.bsp\n'
_LIST_WITH_B = b'FILE = /ops/b.bsp\n'
_LIST_NOT_UTF8 = b'FILE = \xff\n'

# Records that open the comparison with the previous release list.
_COMPARE_HEADER = [('INFO', '-- Comparing current list with previous list:'),
                   ('INFO', '')]


def release_history_logs(working, names) -> list:
    # The records of a release history check that has read the lists called
    # ``names`` in the ``working`` directory.
    return ([('INFO', '-- Checking for duplicates in complete kernel list:')]
            + [('INFO', f'     Adding {working / name} in check.')
               for name in names])


def make_kernel_list_setup(tmp_path, **overrides) -> SimpleNamespace:
    # Create a minimal setup object to instance KernelList.
    setup = SimpleNamespace()

    setup.observer = 'MAVEN'
    setup.producer_name = 'NAIF'
    setup.pds_version = '4'
    setup.pds3_mission_template = {'DATA_SET_ID': 'MAVEN-SPICE-KERNELS-V1.0'}
    setup.volume_id = 'MAVEN_1001'
    setup.release = '3'
    setup.release_date = '2026-05-04'
    setup.templates_directory = str(tmp_path / 'templates')

    # Attribute to check a real call, instead of a mock.
    setup.kernel_list_config = {}

    # `diff` lives in the pipeline arguments, not in the setup itself.
    setup.args = SimpleNamespace(diff=overrides.pop('diff', None))

    for key, value in overrides.items():
        setattr(setup, key, value)

    # Setup compiles the patterns itself; the fake one has to do the same.
    setup.re_config = [re.compile(pattern)
                       for pattern in setup.kernel_list_config]

    return setup


class TestKernelListInit:

    @pytest.fixture(autouse=True)
    def patch_datetime_and_read_config(self, mocker):
        # Helper that runs automatically before each test to mock the calls to
        # datetime.datetime.now() and KernelList.read_config().

        # Mock datetime.now to set a static date to run the tests.
        mock_dt = mocker.patch('pds.naif_pds4_bundler.classes.list.datetime.datetime')
        mock_dt.now.return_value = real_datetime(2026, 5, 4, 12, 30, 0)

    @pytest.mark.parametrize(['pds_version', 'dataset_i', 'dataset_o', 'volid_i', 'volid_o'], [
        ('4', None, 'N/A', None, 'N/A'),
        ('3', '"maven-spice-kernels-v1.0"', 'MAVEN-SPICE-KERNELS-V1.0', 'maven_1001', 'maven_1001'),
        ('3', 'maven-spice-kernels-v1.0', 'MAVEN-SPICE-KERNELS-V1.0', 'maven_1001', 'maven_1001'),
        ('3', '"MAVEN-SPICE-KERNELS-V1.0"', 'MAVEN-SPICE-KERNELS-V1.0', 'MAVEN_1001', 'maven_1001'),
        ('3', 'MAVEN-SPICE-KERNELS-V1.0', 'MAVEN-SPICE-KERNELS-V1.0', 'MAVEN_1001', 'maven_1001')])
    def test__init__(self, mocker, tmp_path, pds_version, dataset_i,
                     dataset_o, volid_i, volid_o) -> None:
        # Mock KernelList.read_config. It only affects this test, not the whole
        # class.
        read_config_mock = mocker.patch.object(KernelList, 'read_config',
                                               autospec=True)

        # Build a setup with input values.
        setup = make_kernel_list_setup(tmp_path, pds_version=pds_version,
                                       pds3_mission_template={'DATA_SET_ID': dataset_i},
                                       volume_id=volid_i, release='3')

        kernel_list = KernelList(setup)

        # Check that the arguments are correct.
        assert kernel_list.complete_list == ''
        assert kernel_list.files == []
        assert kernel_list.kernel_list == []
        assert kernel_list.list_name == ''
        assert kernel_list.setup is setup

        assert kernel_list.CURRENTDATE == '2026-05-04'
        assert kernel_list.OBS == 'MAVEN'
        assert kernel_list.AUTHOR == 'NAIF'

        assert kernel_list.DATA_SET_ID == dataset_o
        assert kernel_list.VOLID == volid_o

        assert kernel_list.RELID == '0003'
        assert kernel_list.RELDATE == '2026-05-04'
        assert (
                kernel_list.template ==
                f'{setup.templates_directory}/template_kernel_list.txt'
        )

        read_config_mock.assert_called_once_with(kernel_list)

    @pytest.mark.parametrize('kernel', [
        'maven_001.bsp',           # SPK kernel
        'maven_orbnum_00001.orb',  # OrbNum file
        'maven_release_03.tm',     # Meta-kernel
        'name with spaces.bc',     # Unusual but valid filename
        'subdir/maven_001.bsp'])   # Path-like string (forward slash)
    def test_add_appends_single_kernel(self, kernel) -> None:
        # Build a KernelList instance without calling __init__ to isolate 'add'
        # from setup/datetime/read_config dependencies; 'add' only depends on
        # self.files.
        kernel_list = KernelList.__new__(KernelList)
        kernel_list.files = []

        kernel_list.add(kernel)

        assert kernel_list.files == [kernel]

    def test_add_preserves_insertion_order_and_allows_duplicates(self) -> None:
        # 'add' must append, not insert or deduplicate: successive calls keep
        # insertion order and the same name added twice appears. This
        # documents that deduplication is NOT adds responsibility.
        kernel_list = KernelList.__new__(KernelList)
        kernel_list.files = []

        kernels = ['maven_001.bsp', 'maven_002.bsp', 'maven_001.bsp']
        for kernel in kernels:
            kernel_list.add(kernel)

        assert kernel_list.files == kernels

    def test__init__calls_real_read_config(self, mocker, tmp_path) -> None:
        # This test check that  __init__ method calls a real read_config
        # execution.

        # Simulate a kernel_list_config. This is the configuration that
        # read_config will read
        json_config = {
            r'.*\.bsp$': {'description': 'SPK kernels'},  # Take any name ending in .bsp
            r'^maven_.*\.tm$': {'description': 'Meta-kernels',  # Strings that begin with “maven_” and end with “.tm”.
                                'mklabel_options': 'META'}}

        # Literal representation expected from read_config after formatting the
        # json_config above.
        expected_json_formatted_lst = ['{',
                                       '  ".*\\\\.bsp$": {',
                                       '    "description": "SPK kernels"',
                                       '  },',
                                       '  "^maven_.*\\\\.tm$": {',
                                       '    "description": "Meta-kernels",',
                                       '    "mklabel_options": "META"',
                                       '  }',
                                       '}']

        # Build a setup object for a KernelList.
        setup = make_kernel_list_setup(tmp_path, kernel_list_config=json_config)

        # We use a spy to monitor the call, but allow the actual method to run.
        # This way, we generate a 'real' workflow using a real read_config call.
        read_config_spy = mocker.spy(KernelList, 'read_config')

        # Build a real instance of KernelList.
        kernel_list = KernelList(setup)

        read_config_spy.assert_called_once_with(kernel_list)

        # Check that read_config has saved the original configuration.
        assert kernel_list.json_config is json_config

        # Check that read_config has correctly generated the formatted
        # representation of the JSON.
        assert kernel_list.json_formatted_lst == expected_json_formatted_lst


class TestKernelListReadConfig:

    @staticmethod
    def make_kernel_list_without_init(setup) -> KernelList:
        # Build a KernelList instance without calling __init__. In this way, we
        # can create an empty instance to which we will then assign the values
        # from read_config.
        kernel_list = KernelList.__new__(KernelList)

        # The setup attribute is assigned manually.
        kernel_list.setup = setup

        return kernel_list

    @pytest.mark.parametrize('json_config, expected_json_formatted_lst', [
        ({}, ['{}']),
        ({r'.*\.bsp$': {'description': 'SPK kernels'}},
         ['{',
          '  ".*\\\\.bsp$": {',
          '    "description": "SPK kernels"',
          '  }',
          '}']),
        ({r'.*\.bsp$': {'description': 'SPK kernels'},
          r'^maven_.*\.tm$': {'description': 'Meta-kernels', 'mklabel_options': 'META'},
          r'orbnum_[0-9]{5}\.orb$': {'description': 'Orbnum files'}},
         ['{',
          '  ".*\\\\.bsp$": {',
          '    "description": "SPK kernels"',
          '  },',
          '  "^maven_.*\\\\.tm$": {',
          '    "description": "Meta-kernels",',
          '    "mklabel_options": "META"',
          '  },',
          '  "orbnum_[0-9]{5}\\\\.orb$": {',
          '    "description": "Orbnum files"',
          '  }',
          '}'])])
    def test_read_config_reuses_setup_regexes_and_formats_json(
            self, tmp_path, json_config, expected_json_formatted_lst) -> None:
        # Build a setup with the parametrized kernel-list configuration.
        setup = make_kernel_list_setup(tmp_path, kernel_list_config=json_config)

        kernel_list = self.make_kernel_list_without_init(setup)

        kernel_list.read_config()

        # The original JSON config is not copied or transformed.
        assert kernel_list.json_config is json_config

        # The compiled regexes are the ones Setup already built, not a copy.
        assert kernel_list.re_config is setup.re_config

        # The method read_config must create the pretty-printed JSON
        # representation used later when logging or displaying the kernel list
        # configuration.
        assert (kernel_list.json_formatted_lst == expected_json_formatted_lst)

    def test_read_config_raises_attribute_error_when_setup_has_no_config(self) -> None:
        # This test is irrelevant in the NPB environment because, due to its
        # implementation, it will always have a valid kernel_list (even if it is
        # an empty dictionary).
        # We are retaining the test so that we can carry out future checks and
        # thus strictly maintain the purpose of the unit test, for example, in
        # the event that different setups can be provided.

        # Build KernelList without running __init__. This means that
        # read_config is not called automatically
        kernel_list = KernelList.__new__(KernelList)

        # Assign an empty setup.
        kernel_list.setup = SimpleNamespace()

        # An error raises when read_config try to access to the empty setup.
        with pytest.raises(AttributeError):
            kernel_list.read_config()

        # As an error occurs, no partial state should be exposed.
        assert not hasattr(kernel_list, 're_config')
        assert not hasattr(kernel_list, 'json_config')
        assert not hasattr(kernel_list, 'json_formatted_lst')


class TestKernelListWriteList:

    @staticmethod
    def patch_write_list_file_and_validation_boundaries(
            mocker, template_content='TEMPLATE HEADER\n') -> SimpleNamespace:
        # Only patch boundaries outside write_list's own logic: template/file
        # creation and the final validation workflow required to be mocked.
        def fake_fill_template(_kernel_list, output_path, _list_dictionary) -> None:
            # Fake fill_template: create the file that write_list will append
            # to. Keep the same signature as the real function.
            with open(output_path, 'w', encoding='utf-8') as out:
                out.write(template_content)

        fill_template_mock = mocker.patch.object(
            KernelList, '_fill_template', autospec=True,
            side_effect=fake_fill_template)

        validate_mock = mocker.patch.object(KernelList, 'validate',
                                            autospec=True)

        return SimpleNamespace(fill_template=fill_template_mock,
                               validate=validate_mock)

    @staticmethod
    def make_kernel_list(tmp_path, kernel_list_config, kernels,
                         **setup_overrides) -> tuple[KernelList, SimpleNamespace, Path]:
        # Build a real KernelList with a minimal temporary setup. This keeps
        # each test focused on write_list while avoiding repeated setup code.
        working_directory = tmp_path / 'working'
        kernels_directory = tmp_path / 'kernels'

        working_directory.mkdir(exist_ok=True)
        kernels_directory.mkdir(exist_ok=True)

        setup = make_kernel_list_setup(tmp_path,
                                       mission_acronym='maven',
                                       run_type='release',
                                       working_directory=str(working_directory),
                                       kernels_directory=[str(kernels_directory)],
                                       kernel_list_config=kernel_list_config,
                                       **setup_overrides)

        kernel_list = KernelList(setup)
        kernel_list.kernel_list = kernels

        output_path = working_directory / 'maven_release_03.kernel_list'

        return kernel_list, setup, output_path

    def test_write_list_accepts_empty_kernel_list_and_only_writes_template(
            self, mocker, tmp_path) -> None:
        # Check the case when kernel_list is empty.

        # Prepare the needed mocks. The fake template is intentionally empty to
        # prove that write_list does not add anything when there are no kernels.
        mocks = self.patch_write_list_file_and_validation_boundaries(
            mocker, template_content='')

        # Build a real KernelList with an empty kernels attribute.
        kernel_list, _, output_path = self.make_kernel_list(tmp_path,
                                                            kernel_list_config={},
                                                            kernels=[])

        kernel_list.write_list()

        # Check the exact contents of the generated file.
        #
        # The file should only contain the header written by the fake
        # fill_template.
        #
        # This proves two things:
        #   - fill_template created the file.
        #   - write_list did not add any entries because there were no kernels.
        assert output_path.exists()
        assert output_path.read_text(encoding='utf-8') == ''

        # Check that write_list updates the list_name attribute correctly.
        assert kernel_list.list_name == 'maven_release_03.kernel_list'

        # Check that fill_template has been called only once and that the call
        # was successful.
        mocks.fill_template.assert_called_once()
        fill_template_args = mocks.fill_template.call_args.args

        # Check the arguments
        assert fill_template_args[0] is kernel_list
        assert fill_template_args[1] == str(output_path)
        assert fill_template_args[2] is kernel_list.__dict__

        # Check the validate call.
        mocks.validate.assert_called_once_with(kernel_list)

    def test_write_list_writes_configured_fallback_and_side_effects(
            self, mocker, tmp_path) -> None:

        # Build the needed mocks (fill_template and validate).
        mocks = self.patch_write_list_file_and_validation_boundaries(mocker)

        # Define the kernel with a correct configuration.
        kernel = 'maven_orbit_v01.bsp'
        kernel_type = 'spk'

        kernel_list_config = {
            r'^maven_orbit_v01\.bsp$': {
                'description': '  MAVEN\n orbit    SPK  ',
                'patterns': {
                    'UNUSED': {'@value': 'unused',
                               '#text': 'SHOULD_NOT_APPEAR'}}}}

        # Create a real instance of KernelList with two kernels:
        #   - One with a corrct configuration.
        #   - Other: a kernel that does not appear in kernel_list_config
        #   (processed via fallback branch).
        kernel_list, _, output_path = self.make_kernel_list(
            tmp_path,
            kernel_list_config=kernel_list_config,
            kernels=['orbn_00001.orb', kernel])

        kernel_list.write_list()

        # Check the file content.
        assert output_path.read_text(encoding='utf-8') == (
            'TEMPLATE HEADER\n'
            'FILE             = miscellaneous/orbnum/orbn_00001.orb\n'
            'MAKLABEL_OPTIONS = N/A\n'
            'DESCRIPTION      = N/A\n'
            f'FILE             = spice_kernels/{kernel_type}/{kernel}\n'
            'MAKLABEL_OPTIONS =\n'
            'DESCRIPTION      = MAVEN orbit SPK\n')

        # Check the side effect; after writing the file, write_list must return:
        #   self.list_name = list_name
        assert kernel_list.list_name == 'maven_release_03.kernel_list'

        # Check teh validate call.
        mocks.validate.assert_called_once_with(kernel_list)

    def test_write_list_uses_pds3_data_directory_when_configured(
            self, mocker, tmp_path) -> None:
        # This test verify that PDS3 output uses data/<type>/<kernel> for
        # configured kernels.

        # Configure the needed mocks.
        mocks = self.patch_write_list_file_and_validation_boundaries(mocker)

        # Define the kernel value to test.
        kernel = 'maven_fk_v01.ti'
        kernel_type = 'ik'

        kernel_list_config = {
            r'^maven_fk_v01\.ti$': {'description': 'Instrument kernel',
                                    'mklabel_options': 'IK'}}

        # Build a real instance of KernelList for PDS3.
        kernel_list, _, output_path = self.make_kernel_list(
            tmp_path,
            kernel_list_config=kernel_list_config,
            kernels=[kernel],
            pds_version='3')

        kernel_list.write_list()

        # Check the file content.
        assert output_path.read_text(encoding='utf-8') == (
            'TEMPLATE HEADER\n'
            f'FILE             = data/{kernel_type}/{kernel}\n'
            'MAKLABEL_OPTIONS = IK\n'
            'DESCRIPTION      = Instrument kernel\n'
        )

        # Check the validate call.
        mocks.validate.assert_called_once_with(kernel_list)

    @pytest.mark.parametrize('phases, expected_options', [
        (None, 'PHASE N/A'),
        ({'phase': {'@name': 'CRUISE'}}, 'PHASE CRUISE'),
        ({False: {}, 'phase': {'@name': 'IGNORED'}}, 'PHASE N/A')])
    def test_write_list_replaces_phase_option(
            self, mocker, tmp_path, phases, expected_options) -> None:
        # This test, verify all $PHASES substitutions in mklabel_options.

        # Configure the needed mocks.
        mocks = self.patch_write_list_file_and_validation_boundaries(mocker)

        # Define the kernel value to test.
        kernel = 'maven_release_03.tm'
        kernel_type = 'mk'

        # Preapre the extra attributes for setup.
        setup_overrides = {}
        if phases is not None:
            setup_overrides['phases'] = phases

        # Define a kernel configuration.Since it has the value of
        # mklabel_options, it is included in the $PHASES substitution logic.
        kernel_list_config = {
            r'^maven_release_03\.tm$': {'description': 'Meta kernel',
                                        'mklabel_options': 'PHASE $PHASES'}}

        # Build a real KernelList.
        kernel_list, _, output_path = self.make_kernel_list(
            tmp_path,
            kernel_list_config=kernel_list_config,
            kernels=[kernel],
            **setup_overrides)

        kernel_list.write_list()

        # Check the file content.
        assert output_path.read_text(encoding='utf-8') == (
            'TEMPLATE HEADER\n'
            f'FILE             = spice_kernels/{kernel_type}/{kernel}\n'
            f'MAKLABEL_OPTIONS = {expected_options}\n'
            'DESCRIPTION      = Meta kernel\n')

        # Check the validate call.
        mocks.validate.assert_called_once_with(kernel_list)

    @pytest.mark.parametrize('pattern_type, kernel, mapping, expected_value, expected_mapping_line', [
        ('kernel', 'maven_v01.bsp', '', 'v01', ''),
        ('KERNEL',
         'maven_ab12.bsp',
         'mapped_$VERSION.bc',
         'AB12',
         'MAPPING          = mapped_AB12.bc\n')])
    def test_write_list_replaces_kernel_pattern_from_filename(
            self, mocker, tmp_path, pattern_type, kernel, mapping,
            expected_value, expected_mapping_line) -> None:
        # This test verify $VERSION extraction from the filename and its
        # replacement in description and optional mapping.

        # Configure the needed mocks.
        mocks = self.patch_write_list_file_and_validation_boundaries(mocker)

        kernel_type = 'spk'
        escaped_kernel = re.escape(kernel)

        config_value = {
            'description': 'Version $VERSION kernel',
            'mklabel_options': 'SPK',
            'patterns': {'VERSION': {'@pattern': pattern_type,
                                     '#text': 'maven_$VERSION.bsp'}}}

        if mapping:
            config_value['mapping'] = mapping

        kernel_list_config = {fr'^{escaped_kernel}$': config_value}

        # Build a real instance of KernelList.
        kernel_list, _, output_path = self.make_kernel_list(
            tmp_path,
            kernel_list_config=kernel_list_config,
            kernels=[kernel])

        kernel_list.write_list()

        # Check the file content.
        assert output_path.read_text(encoding='utf-8') == (
            'TEMPLATE HEADER\n'
            f'FILE             = spice_kernels/{kernel_type}/{kernel}\n'
            'MAKLABEL_OPTIONS = SPK\n'
            f'DESCRIPTION      = Version {expected_value} kernel\n'
            f'{expected_mapping_line}')

        # Check the validate call.
        mocks.validate.assert_called_once_with(kernel_list)

    def test_write_list_replaces_comment_pattern_from_kernel_comment(
            self, mocker, tmp_path) -> None:
        # This test, reads the kernel comment through extract_comment and use
        # the matching line as replacement in description.

        # Build the needed mocks.
        mocks = self.patch_write_list_file_and_validation_boundaries(mocker)

        # Define the kernel to be processed.
        kernel = 'maven_kernel_v01.bc'
        kernel_type = 'ck'

        # Mock the extract_comment call.
        extract_comment_mock = mocker.patch(
            'pds.naif_pds4_bundler.classes.list.extract_comment',
            return_value=['unrelated comment line',
                          '  ORIGINAL_NAME = maven_old_kernel.bc  '])

        # Kernel configuration.
        kernel_list_config = {
            r'^maven_kernel_v01\.bc$': {
                'description': 'Original kernel: $ORIGINAL',
                'patterns': {'ORIGINAL': {'@file': 'comment',
                                          '#text': 'ORIGINAL_NAME'}}}}

        # Build a real KernelList instance.
        kernel_list, setup, output_path = self.make_kernel_list(
            tmp_path,
            kernel_list_config=kernel_list_config,
            kernels=[kernel])

        kernel_list.write_list()

        # Check the extract_comment call.
        extract_comment_mock.assert_called_once_with(
            f'{setup.kernels_directory[0]}/{kernel_type}/{kernel}')

        # Check file content.
        assert output_path.read_text(encoding='utf-8') == (
            'TEMPLATE HEADER\n'
            f'FILE             = spice_kernels/{kernel_type}/{kernel}\n'
            'MAKLABEL_OPTIONS =\n'
            'DESCRIPTION      = Original kernel: ORIGINAL_NAME = maven_old_kernel.bc\n')

        # Check validate call.
        mocks.validate.assert_called_once_with(kernel_list)

    def test_write_list_spiceypy_failure_raises_npberror(
            self, mocker, tmp_path) -> None:
        """A SpiceyPyError from extract_comment is raised as NPBError."""

        self.patch_write_list_file_and_validation_boundaries(mocker)

        kernel = 'maven_kernel_v01.bc'

        mocker.patch(
            'pds.naif_pds4_bundler.classes.list.extract_comment',
            side_effect=SpiceyPyError('spiceypy error'))

        kernel_list_config = {
            r'^maven_kernel_v01\.bc$': {
                'description': 'Original kernel: $ORIGINAL',
                'patterns': {'ORIGINAL': {'@file': 'comment',
                                          '#text': 'ORIGINAL_NAME'}}}}

        kernel_list, _, _ = self.make_kernel_list(
            tmp_path,
            kernel_list_config=kernel_list_config,
            kernels=[kernel])

        with pytest.raises(NPBError):
            kernel_list.write_list()

    @pytest.mark.parametrize('patterns_el, kernel, expected_description', [
        ({'@value': 'edr', '#text': 'EDR'},
         'maven_edr_index.bsp',
         'Level EDR'),
        ([{'@value': 'raw', '#text': 'RAW'},
          {'@value': 'rdr', '#text': 'RDR'}],
         'maven_rdr_index.bsp',
         'Level RDR'),
        # An entry without text is fine while no kernel needs it.
        ([{'@value': 'raw'},
          {'@value': 'rdr', '#text': 'RDR'}],
         'maven_rdr_index.bsp',
         'Level RDR')])
    def test_write_list_replaces_configured_value_pattern(
            self, mocker, tmp_path, patterns_el, kernel,
            expected_description) -> None:
        """The text of the entry whose 'value' is in the kernel name fills
        the placeholder.
        """
        # Prepare the needed mocks.
        mocks = self.patch_write_list_file_and_validation_boundaries(mocker)

        # Define the kernel to be processed.
        kernel_type = 'spk'
        escaped_kernel = re.escape(kernel)

        kernel_list_config = {fr'^{escaped_kernel}$': {'description': 'Level $LEVEL',
                                                       'patterns': {'LEVEL': patterns_el}}}

        # Build a KernelList.
        kernel_list, _, output_path = self.make_kernel_list(
            tmp_path,
            kernel_list_config=kernel_list_config,
            kernels=[kernel])

        kernel_list.write_list()

        # Check file content.
        assert output_path.read_text(encoding='utf-8') == (
            'TEMPLATE HEADER\n'
            f'FILE             = spice_kernels/{kernel_type}/{kernel}\n'
            'MAKLABEL_OPTIONS =\n'
            f'DESCRIPTION      = {expected_description}\n')

        # Check validate call.
        mocks.validate.assert_called_once_with(kernel_list)

    def test_write_list_logs_mapping_separately_from_side_effects(
            self, mocker, caplog, tmp_path) -> None:
        # This test intentionally checks logging only. File content side effects
        # are asserted by the other tests.

        # Build the needed mocks.
        mocks = self.patch_write_list_file_and_validation_boundaries(mocker)

        # Configure a minimum configuration to force the mapping branch.
        kernel_list_config = {r'^maven_kernel_v01\.bc$': {'description': 'CK kernel',
                                                          'mapping': 'mapped_kernel_v01.bc'}}

        # Build a real KernelList instance.
        kernel_list, _, _ = self.make_kernel_list(
            tmp_path,
            kernel_list_config=kernel_list_config,
            kernels=['maven_kernel_v01.bc'])

        # Check the logging level and logging messages.
        with caplog.at_level(logging.INFO):
            kernel_list.write_list()

        expected = [(logging.INFO, '-- Mapping maven_kernel_v01.bc with mapped_kernel_v01.bc')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert expected == results

        # Check validate call.
        mocks.validate.assert_called_once_with(kernel_list)

    @pytest.mark.parametrize('kernel_list_config, kernels, comment_lines, expected_error', [
        ({r'^maven_v01_v02\.bsp$': {
            'description': 'Version $VERSION',
            'patterns': {'VERSION': {'@pattern': 'kernel',
                                     '#text': 'maven_$VERSION_$VERSION.bsp'}}}},
         ['maven_v01_v02.bsp'],
         None,
         'Kernel pattern for maven_v01_v02.bsp not adept to write description.'),
        ({r'^maven_kernel_v01\.bc$': {
            'description': 'Original $ORIGINAL',
            'patterns': {'ORIGINAL': {'@file': 'comment',
                                      '#text': 'ORIGINAL_NAME'}}}},
         ['maven_kernel_v01.bc'],
         ['comment without the required marker'],
         'Kernel pattern not found in comment area of maven_kernel_v01.bc.'),
        ({r'^maven_level\.tab$': {
            'description': 'Level $LEVEL',
            'patterns': {'LEVEL': {'@value': 'not-present-in-kernel-name',
                                   '#text': 'SCI'}}}},
         ['maven_level.tab'],
         None,
         '-- Kernel maven_level.tab description could not be updated with pattern.'),
        ({r'^maven_level\.tab$': {
            'description': 'Level $LEVEL',
            'patterns': {'LEVEL': [{'@value': 'not-present-in-kernel-name',
                                    '#text': 'SCI'}]}}},
         ['maven_level.tab'],
         None,
         '-- Kernel maven_level.tab description could not be updated with pattern.')])
    def test_write_list_reports_invalid_pattern_configurations(
            self, mocker, tmp_path, kernel_list_config, kernels, comment_lines,
            expected_error) -> None:
        """A pattern that cannot give a value for the kernel raises an
        NPBError and the list is not validated.
        """

        # Build the needed mocks.
        mocks = self.patch_write_list_file_and_validation_boundaries(mocker)

        if comment_lines is not None:
            mocker.patch(
                'pds.naif_pds4_bundler.classes.list.extract_comment',
                return_value=comment_lines)

        # Create a real KernelList instance with an invalid configuration.
        kernel_list, _, _ = self.make_kernel_list(
            tmp_path,
            kernel_list_config=kernel_list_config,
            kernels=kernels)

        # This behaviour raises NPBError directly. Also, checks the returned
        # message.
        with pytest.raises(NPBError, match=expected_error):
            kernel_list.write_list()

        # Check the validate call.
        mocks.validate.assert_not_called()
        assert kernel_list.list_name == ''

    @pytest.mark.parametrize('entries, problem, cause', [
        pytest.param({'#text': 'SCI'}, 'is missing its value attribute',
                     KeyError, id='no-value'),
        pytest.param({'@value': 'level'}, 'is missing its text',
                     KeyError, id='no-text'),
        pytest.param('SCI', 'is plain text or empty',
                     TypeError, id='plain-text'),
        pytest.param(None, 'is plain text or empty',
                     TypeError, id='empty'),
        pytest.param([{'@value': 'level', '#text': 'SCI'}, 'SCI'],
                     'is plain text or empty',
                     TypeError, id='good-and-plain-text')])
    def test_write_list_reports_malformed_pattern_entry(
            self, mocker, tmp_path, entries, problem, cause) -> None:
        """A malformed entry raises an NPBError that names the kernel, the
        placeholder and the problem, and keeps the original error as its cause.
        """
        # Configure one kernel whose description needs the entry under test.
        mocks = self.patch_write_list_file_and_validation_boundaries(mocker)

        kernel_list, _, _ = self.make_kernel_list(
            tmp_path,
            kernel_list_config={r'^maven_level\.tab$': {
                'description': 'Level $LEVEL',
                'patterns': {'LEVEL': entries}}},
            kernels=['maven_level.tab'])

        expected = ('Kernel maven_level.tab: an entry for placeholder $LEVEL '
                    f'under <patterns> {problem}.')

        # Write the list, which stops at the malformed entry.
        with pytest.raises(NPBError, match=re.escape(expected)) as excinfo:
            kernel_list.write_list()

        # The original error is chained and the list is never validated.
        assert isinstance(excinfo.value.__cause__, cause)
        mocks.validate.assert_not_called()

    def test_write_list_uses_real_fill_template_to_create_output_file(
            self, mocker, tmp_path) -> None:
        # Verify write_list with real fill_template: template content is written first,
        # then the configured kernel entry is appended.

        # Mock only validate because the test scope requires write_list to
        # trigger validation, not to execute the full validation workflow.
        validate_mock = mocker.patch.object(KernelList, 'validate',
                                            autospec=True)

        # Create the real template file used by KernelList.__init__.
        templates_directory = tmp_path / 'templates'
        templates_directory.mkdir()
        template = templates_directory / 'template_kernel_list.txt'
        template.write_text('REAL TEMPLATE HEADER\n', encoding='utf-8')

        # Define a configured kernel.
        kernel = 'maven_orbit_v01.bsp'
        kernel_type = 'spk'

        kernel_list_config = {r'^maven_orbit_v01\.bsp$': {'description': 'Orbit kernel',
                                                          'mklabel_options': 'SPK'}}

        # Build a real KernelList pointing to the real template directory.
        kernel_list, _, output_path = self.make_kernel_list(
            tmp_path,
            kernel_list_config=kernel_list_config,
            kernels=[kernel],
            templates_directory=str(templates_directory))

        kernel_list.write_list()

        # Check that the real template content is preserved and write_list
        # appends the kernel-list entry after it.
        assert output_path.read_text(encoding='utf-8') == (
            'REAL TEMPLATE HEADER\n'
            f'FILE             = spice_kernels/{kernel_type}/{kernel}\n'
            'MAKLABEL_OPTIONS = SPK\n'
            'DESCRIPTION      = Orbit kernel\n')

        # Check the side effect over the object; write_list should assign
        # self.list_name = list_name
        assert kernel_list.list_name == 'maven_release_03.kernel_list'

        # Check the validate call.
        validate_mock.assert_called_once_with(kernel_list)


class TestKernelListReadList:

    @staticmethod
    def make_kernel_list(tmp_path, **setup_overrides) -> tuple[KernelList, SimpleNamespace, Path]:
        # Build a real KernelList instance with the minimum temporary setup required by
        # read_list. The helper centralizes the working-directory and expected output
        # path creation so each test can focus only on read_list behaviour.

        # Build the temporary directory that will serve as the setup.working_directory.
        working_directory = tmp_path / 'working'
        working_directory.mkdir(exist_ok=True)

        # Build a minimal setup instance.
        setup = make_kernel_list_setup(tmp_path,
                                       mission_acronym='maven',
                                       run_type='release',
                                       working_directory=str(working_directory),
                                       kernel_list_config={},
                                       **setup_overrides)

        # Build a real KernelList instance.
        kernel_list = KernelList(setup)

        # Calculate the file that we expect read_list() to use internally.
        output_path = working_directory / 'maven_release_03.kernel_list'

        return kernel_list, setup, output_path

    def test_read_list_copies_source_file_extracts_kernels_and_validates(
            self, mocker, caplog, tmp_path) -> None:
        # Verify the normal read_list workflow: copy an external kernel list
        # into the canonical working-directory path, extract only kernel names
        # from FILE entries, update public state and trigger validation once.

        # Mock the validate call, as that is not the purpose of this test.
        validate_mock = mocker.patch.object(KernelList, 'validate', autospec=True)

        # Build a real KernelList instance.
        kernel_list, _, output_path = self.make_kernel_list(tmp_path)

        # Create the path to the input file. This will be the external kernel list passed to read_list().
        source_path = tmp_path / 'input.kernel_list'

        # Define the file content.
        content = ('KERNEL LIST HEADER\n'
                   f'FILE             = {os.path.join("spice_kernels", "spk", "maven_orbit_v01.bsp")}\n'
                   'MAKLABEL_OPTIONS = SPK\n'
                   'DESCRIPTION      = Orbit kernel\n'
                   'COMMENT          = This line must be ignored by read_list.\n'
                   f'FILE             = {os.path.join("spice_kernels", "ck", "maven_attitude_v02.bc")}\n'
                   'MAKLABEL_OPTIONS = CK\n'
                   'DESCRIPTION      = Attitude kernel\n')

        # Writes the input file to disk. This means that the test uses actual
        # I/O, which makes sense here because read_list() works directly with
        # files using shutil.copy2() and open().
        source_path.write_text(content, encoding='utf-8')

        with caplog.at_level(logging.INFO):
            kernel_list.read_list(str(source_path))

        # Check the created file.
        assert output_path.exists()
        assert output_path.read_text(encoding='utf-8') == content

        # Check the first side effect: the read_list() function should update
        # self.list_name with the name of the destination file.
        assert kernel_list.list_name == 'maven_release_03.kernel_list'

        # Check the second side effect: read_list() must populate
        # self.kernel_list with the names of the kernels found in the FILE
        # lines.
        assert kernel_list.kernel_list == ['maven_orbit_v01.bsp',
                                           'maven_attitude_v02.bc']

        # validate is mocked, so any captured log would come directly from
        # read_list. The happy path should not emit direct log records.
        assert caplog.record_tuples == []

        # Check that read_list call validate once.
        validate_mock.assert_called_once_with(kernel_list)

    def test_read_list_ignores_same_file_error_and_reads_existing_target(
            self, mocker, tmp_path) -> None:
        # Verify the SameFileError path: when the input list is already the
        # canonical working-directory file, read_list must skip the copy, read
        # the existing file, update state and trigger validation once.

        # Mock the validate call.
        validate_mock = mocker.patch.object(KernelList, 'validate', autospec=True)

        # Build a real KernelList instance.
        kernel_list, _, output_path = self.make_kernel_list(tmp_path)

        # Define the file content.
        content = ('KERNEL LIST HEADER\n'
                   f'FILE             = {os.path.join("miscellaneous/orbnum", "orbn_00001.orb")}\n'
                   'MAKLABEL_OPTIONS = N/A\n'
                   'DESCRIPTION      = N/A\n')

        # Write the file directly to the destination path that read_list() will
        # use.
        output_path.write_text(content, encoding='utf-8')

        kernel_list.read_list(str(output_path))

        # Check the file.
        assert output_path.read_text(encoding='utf-8') == content

        # Check that read_list() has read the existing file and extracted the
        # kernel name from the FILE line.
        assert kernel_list.list_name == 'maven_release_03.kernel_list'
        assert kernel_list.kernel_list == ['orbn_00001.orb']

        # Check that read_list call validate once.
        validate_mock.assert_called_once_with(kernel_list)

    @pytest.mark.parametrize('content, expected_kernels', [
        ('KERNEL LIST HEADER\n'
         'MAKLABEL_OPTIONS = N/A\n'
         'DESCRIPTION      = N/A\n',
         []),
        (f'FILE             = {os.path.join("spice_kernels", "spk", "maven_orbit_v01.bsp")}\n',
         ['maven_orbit_v01.bsp']),
        ('HEADER\n'
         f'FILE             = {os.path.join("spice_kernels", "fk", "maven_frames_v01.tf")}\n'
         'DESCRIPTION      = Frame kernel\n'
         f'FILE             = {os.path.join("spice_kernels", "sclk", "maven_clock_v02.tsc")}\n'
         'MAKLABEL_OPTIONS = SCLK\n',
         ['maven_frames_v01.tf', 'maven_clock_v02.tsc']),
        (f'FILE             = {os.path.join("spice_kernels", "spk", "maven_orbit_v01.bsp")}',
         ['maven_orbit_v01.bsp'])])
    def test_read_list_builds_kernel_list_from_file_entries_only(
            self, mocker, tmp_path, content, expected_kernels) -> None:
        # Verify read_list parsing rules with several inputs: ignore non-FILE
        # lines, build kernel_list only from FILE entries and preserve the
        # original order.

        # Mock the validate call.
        validate_mock = mocker.patch.object(KernelList, 'validate',
                                            autospec=True)

        # Build a real KernelList instance.
        kernel_list, _, _ = self.make_kernel_list(tmp_path)

        # Build a temporal path for the input file, and write the specified data
        # to disk.
        source_path = tmp_path / 'input.kernel_list'
        source_path.write_text(content, encoding='utf-8')

        kernel_list.read_list(str(source_path))

        assert kernel_list.kernel_list == expected_kernels

        # Check that read_list call validate once.
        validate_mock.assert_called_once_with(kernel_list)

    def test_read_list_propagates_copy_errors_without_partial_side_effects(
            self, mocker, tmp_path) -> None:
        # Verify that copy errors other than SameFileError are propagated and do
        # not leave partial state updates: no output file, no list_name, no
        # kernel_list and no validation call.

        # Build a real KernelList instance.
        kernel_list, _, output_path = self.make_kernel_list(tmp_path)

        # Define an input path that not exists.
        missing_path = str(tmp_path / 'missing.kernel_list')

        # Execute the method and capture the exception.
        with pytest.raises(FileNotFoundError):
            kernel_list.read_list(missing_path)

        # Check that the destination file has not been created.
        assert not output_path.exists()
        assert kernel_list.list_name == ''
        assert kernel_list.kernel_list == []


class TestKernelListParseEntries:
    """Tests for KernelList._parse_entries."""

    @pytest.mark.parametrize(
        'lines, files, options, num_file, num_opti, num_desc',
        [
            pytest.param(
                ['FILE             = /data/ck/a.bc\n',
                 'MAKLABEL_OPTIONS = -opt1 -opt2\n',
                 'DESCRIPTION      = A description\n'],
                ['a.bc'], ['-opt1', '-opt2'], 1, 1, 1,
                id='well-formed-block'),
            pytest.param(
                ['FILE             = \n'],
                [], [], 0, 0, 0,
                id='file-without-value-not-counted'),
            pytest.param(
                ['DESCRIPTION      = \n'],
                [], [], 0, 0, 0,
                id='description-without-value-not-counted'),
            pytest.param(
                ['MAKLABEL_OPTIONS = \n'],
                [], [], 0, 1, 0,
                id='options-without-value-counted'),
            pytest.param(
                ['MAKLABEL_OPTIONS = None\n'],
                [], ['None'], 0, 1, 0,
                id='none-option-token-returned'),
            pytest.param(
                ['DESCRIPTION      = Kernel FILE for the lander\n'],
                ['DESCRIPTION      = Kernel FILE for the lander'],
                [], 1, 0, 0,
                id='known-flaw-description-containing-FILE-miscounted'),
            pytest.param(
                ['FILE = /d/a.bsp\n', 'MAKLABEL_OPTIONS = -x\n',
                 'DESCRIPTION = one\n',
                 'FILE = /d/b.bsp\n', 'MAKLABEL_OPTIONS = None\n',
                 'DESCRIPTION = two\n'],
                ['a.bsp', 'b.bsp'], ['-x', 'None'], 2, 2, 2,
                id='several-blocks-keep-order'),
        ])
    def test_parse_entries(self, lines, files, options, num_file, num_opti,
                           num_desc) -> None:
        """Check the basenames, option tokens and counts of a list.

        A FILE or DESCRIPTION line only counts when it has a value, while
        an OPTIONS line always counts and its tokens, 'None' included, are
        returned as they are. A DESCRIPTION line that contains the word
        'FILE' is counted as a FILE entry and not as a DESCRIPTION.
        """
        # A plain list of lines stands in for the open file, as the parser
        # only iterates over them.
        entries = KernelList._parse_entries(lines)

        # The basenames and tokens come back in the order they were read.
        assert entries.files == files
        assert entries.options == options
        assert (entries.num_file, entries.num_opti,
                entries.num_desc) == (num_file, num_opti, num_desc)


class TestKernelListValidate:

    @staticmethod
    def expected_logs(setup, output_path, *, prefix=(), presence=None,
                      final=None, pds3=(), suffix=None):
        """Assemble the expected validate() log sequence from reusable blocks.

        The PDS4 happy flow is: [prefix] + presence + final + [pds3] + duplicates.
        Only the differing pieces are passed by each test.

        - prefix:   extra records before the presence block (e.g. badchar errors).
        - presence: the OPS-presence verdict lines (default: 'All kernels present.').
        - final:    the final-area verdict lines (default: 'No kernels present...').
        - pds3:     optional PDS3 option/template block, inserted before duplicates.
        - suffix:   records appended after the duplicates block (e.g. diff lines).
        """
        if presence is None:
            presence = [(logging.INFO, '     All kernels present.')]
        if final is None:
            final = [(logging.INFO, '     No kernels present in final area.')]
        if suffix is None:
            suffix = []

        return [*prefix,
                (logging.INFO, '-- Checking that kernels are present in: '),
                (logging.INFO, f'   {setup.kernels_directory[0]}'),
                *presence,
                (logging.INFO, ''),
                (logging.INFO, f'-- Checking that kernels are present in {setup.bundle_directory}: '),
                *final,
                (logging.INFO, ''),
                *pds3,
                (logging.INFO, '-- Checking for duplicates in complete kernel list:'),
                (logging.INFO, f'     Adding {output_path} in check.'),
                (logging.INFO, '     List contains no duplicates.'),
                (logging.INFO, ''),
                *suffix]

    @staticmethod
    def make_kernel_list(mocker, tmp_path, list_content, kernels,
                         present_kernels=(), badchar_errors=None,
                         duplicates=False,
                         **setup_overrides) -> tuple[KernelList, SimpleNamespace, Path]:
        # Create a real KernelList configured to run validate().

        # Build the actual paths to the 'working', 'kernels' and 'bundle' files.
        working_directory = tmp_path / 'working'
        kernels_directory = tmp_path / 'kernels'
        bundle_directory = tmp_path / 'bundle'
        working_directory.mkdir(exist_ok=True)
        kernels_directory.mkdir(exist_ok=True)
        bundle_directory.mkdir(exist_ok=True)

        setup_overrides.setdefault('diff', False)
        setup_overrides.setdefault('increment', False)

        # Create a setup with the attributes required to execute the validate
        # method.
        setup = make_kernel_list_setup(tmp_path,
                                       mission_acronym='maven',
                                       mission_name='MAVEN',
                                       run_type='release',
                                       working_directory=str(working_directory),
                                       kernels_directory=[str(kernels_directory)],
                                       bundle_directory=str(bundle_directory),
                                       **setup_overrides)

        # Build the kernels.
        for name in present_kernels:
            (kernels_directory / name).write_text('x', encoding='utf-8')

        # Mock the dependencies.
        mocker.patch.object(KernelList, '_check_badchar',
                            return_value=(badchar_errors or []))
        mocker.patch('pds.naif_pds4_bundler.classes.list.check_list_duplicates',
                     return_value=duplicates)
        mocker.patch('pds.naif_pds4_bundler.classes.list.extension_to_type',
                     return_value='spk')

        # Create a real KernelList.
        kernel_list = KernelList(setup)
        kernel_list.kernel_list = kernels
        kernel_list.list_name = 'maven_release_03.kernel_list'

        # Create the path that will open the validate method.
        output_path = working_directory / 'maven_release_03.kernel_list'
        output_path.write_text(list_content, encoding='utf-8')

        return kernel_list, setup, output_path

    @staticmethod
    def block(file_value, options, description) -> str:

        return (f"FILE             = {file_value}\n"
                f"MAKLABEL_OPTIONS = {options}\n"
                f"DESCRIPTION      = {description}\n")

    def test_validate_happy_path_passes_all_pds4_checks(
            self, mocker, caplog, tmp_path) -> None:
        # Check the clean PDS4 case in one run: a coherent kernel present in the
        # OPS area, absent from the final area, counts matching, no duplicates
        # and no diff. This walks every success branch at once.

        # Build the KernelList.
        kernel_list, setup, output_path = self.make_kernel_list(
            mocker, tmp_path,
            self.block('spice_kernels/spk/maven_orbit_v01.bsp', 'SPK', 'Orbit'),
            kernels=['maven_orbit_v01.bsp'],
            present_kernels=('maven_orbit_v01.bsp',))

        # Capture the logs and check the logging messages and logging level.
        with caplog.at_level(logging.INFO):
            kernel_list.validate()

        expected = self.expected_logs(setup, output_path)

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_validate_logs_each_badchar_error(
            self, mocker, caplog, tmp_path) -> None:
        # Check that when check_badchar reports problems, validate() logs every
        # one of them as an error.

        # Build a KernelList with badchar_errors messages.
        kernel_list, setup, output_path = self.make_kernel_list(
            mocker, tmp_path, self.block('spice_kernels/spk/k.bsp', 'SPK', 'd'),
            kernels=['k.bsp'], present_kernels=('k.bsp',),
            badchar_errors=['check_badchar: msg 1', 'check_badchar: msg 2'])

        # Capture the logs and check the logging messages and logging level.
        with caplog.at_level(logging.INFO):
            kernel_list.validate()

        expected = self.expected_logs(
            setup, output_path,prefix=[(logging.ERROR, '   check_badchar: msg 1'),
                                       (logging.ERROR, '   check_badchar: msg 2')])

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        # Even if check_badchar reports errors, it does not stop the execution.
        assert results == expected

    def test_validate_ignores_file_line_without_value(
            self, mocker, tmp_path) -> None:
        # Check that even if the FILE line contains nothing after the following
        # equal sign, a file is created anyway (no NPBError raised).

        # Build a KernelList with a FILE line that contains nothing after equal
        # sign.
        kernel_list, _, _ = self.make_kernel_list(
            mocker, tmp_path, 'FILE             = \n', kernels=[])

        kernel_list.validate()

    def test_validate_skips_none_option_token(self, mocker, caplog,
                                              tmp_path) -> None:
        # Check that an option literally spelled "None" is filtered out. PDS3 is
        # used because it is the only mode that prints the collected options,
        # which is how the filtering becomes observable.

        # Build a KernelList with PDS3 and a 'None' option.
        kernel_list, setup, output_path = self.make_kernel_list(
            mocker, tmp_path, self.block('data/spk/k.bsp', 'None', 'd'),
            kernels=['k.bsp'], present_kernels=('k.bsp',), pds_version='3',
            pds3_mission_template={'DATA_SET_ID': 'X', 'maklabel_options': {}})

        # Capture the logs and check the logging messages and logging level.
        with caplog.at_level(logging.INFO):
            kernel_list.validate()

        expected = self.expected_logs(
            setup, output_path,
            pds3=[(logging.INFO, '-- Display all the MAKLABEL_OPTIONS:'),
                  (logging.INFO, ''),
                  (logging.INFO, '-- Check that all template tags used in the list are present in template:'),
                  (logging.INFO, '')])

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    @pytest.mark.parametrize('content', [
        ('FILE             = spice_kernels/spk/k.bsp\n'
         'DESCRIPTION      = only a description\n'),
        ('FILE             = spice_kernels/spk/k.bsp\n'
         'MAKLABEL_OPTIONS = SPK\n'
         'DESCRIPTION      = FILE naming kernel\n')])
    def test_validate_raises_on_entry_count_mismatch(self, mocker, tmp_path,
                                                     content) -> None:
        # Check that diverging FILE/OPTIONS/DESCRIPTION counts abort validation.
        # FILE and DESCRIPTION are present but the OPTIONS line is missing, so
        # the three counts diverge and the coherence check raises.

        # TODO: BUG, the second parametrized case is balanced (1 FILE, 1 OPTIONS,
        #       1 DESCRIPTION) and SHOULD pass, but its description contains the
        #       word 'FILE'. validate() counts lines by substring instead of
        #       prefix, so that description is miscounted as a FILE entry, the
        #       counts diverge and validation wrongly raises.

        # Build a KernelList.
        kernel_list, _, _ = self.make_kernel_list(
            mocker, tmp_path, content, kernels=['k.bsp'])

        # Check that an Exception is raised.
        with pytest.raises(Exception, match='List does not have the same number of entries'):
            kernel_list.validate()

    @pytest.mark.parametrize('kernels, duplicates, expected_message', [
        ([], False, '   unplanned.bsp not in list.'),
        (['unplanned.bsp'], True, 'List contains duplicates.')])
    def test_validate_reports_error_condition(self, mocker, tmp_path, kernels,
                                              duplicates, expected_message) -> None:
        # Check the two independent error conditions that share the same
        # assertion shape: a kernel listed but absent from the plan, and a
        # duplicate detected in the list.

        kernel_list, _, _ = self.make_kernel_list(
            mocker, tmp_path,
            self.block('spice_kernels/spk/unplanned.bsp', 'SPK', 'd'),
            kernels=kernels, present_kernels=('unplanned.bsp',),
            duplicates=duplicates)

        # This behaviour raises NPBError directly. Also, checks the returned
        # message.
        with pytest.raises(NPBError, match=expected_message):
            kernel_list.validate()

    @pytest.mark.parametrize('kernel, log_lines', [
        ('maven_v01.tm',
         [(logging.INFO, '     maven_v01.tm not present as expected.'),
          (logging.INFO, '     All kernels present.')]),
        ('absent.bsp',
         [(logging.WARNING, '     absent.bsp not present. Kernel might be mapped.')])])
    def test_validate_absent_kernel_logging(
            self, mocker, caplog, tmp_path, kernel, log_lines) -> None:
        # Check how a kernel missing from the OPS area is handled. A meta-kernel
        # (.tm) is excused with an INFO and the "all present" verdict stands,
        # because meta-kernels are generated later. Any other missing kernel is
        # a WARNING and clears that verdict.

        # The kernel is deliberately NOT placed on disk, so the walk is empty.
        kernel_list, setup, output_path = self.make_kernel_list(
            mocker, tmp_path,
            self.block(f'spice_kernels/spk/{kernel}', 'N/A', 'd'),
            kernels=[kernel])

        # Capture the logs and check the messages.
        with caplog.at_level(logging.INFO):
            kernel_list.validate()

        expected = self.expected_logs(setup, output_path, presence=log_lines)

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_validate_present_flag_not_reset_between_kernels(
            self, mocker, caplog, tmp_path) -> None:
        # TODO: BUG, 'present' flag is initialised once OUTSIDE the 'for ker'
        #       loop and never reset per kernel. As soon as one kernel is found,
        #       every later kernel is treated as present too, so a missing
        #       kernel listed AFTER a present one produces no warning and does
        #       not clear all_present. The output then depends on kernel ORDER.

        # Build the list using two concatenated blocks. The order is
        # deliberate: present.bsp first, then absent.bsp. It is this order
        # that triggers the bug.
        content = (self.block('spice_kernels/spk/present.bsp', 'SPK', 'd')
                   + self.block('spice_kernels/spk/absent.bsp', 'SPK', 'd'))

        # Create a KernelList using the content prepared earlier. Only
        # present.bsp (present_kernels) is loaded. However, absent.bsp does not
        # exist on the disk, so the call to os.walk cannot find it.
        kernel_list, setup, output_path = self.make_kernel_list(
            mocker, tmp_path, content,
            kernels=['present.bsp', 'absent.bsp'],
            present_kernels=('present.bsp',))

        # Capture the logs.
        with caplog.at_level(logging.INFO):
            kernel_list.validate()

        # The kernel absent.bsp is missing and no warning is emitted and 'all
        # kernel present' is logged.
        expected = self.expected_logs(setup, output_path)

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_validate_warns_kernel_in_final_area(
            self, mocker, caplog, tmp_path) -> None:
        # Check that a kernel already present in the bundle area is flagged with
        # a warning.

        # Build the KernelList
        kernel_list, setup, output_path = self.make_kernel_list(
            mocker, tmp_path, self.block('spice_kernels/spk/k.bsp', 'SPK', 'd'),
            kernels=['k.bsp'], present_kernels=('k.bsp',))

        # Build the exact path that is checked and the entire hierarchy. In this
        # way, the check will return TRUE.
        final_dir = (Path(setup.bundle_directory) / 'maven_spice'
                     / 'spice_kernels' / 'spk')
        final_dir.mkdir(parents=True)
        (final_dir / 'k.bsp').write_text('x', encoding='utf-8')

        # Capture the logs.
        with caplog.at_level(logging.INFO):
            kernel_list.validate()

        expected = self.expected_logs(
            setup, output_path,
            final=[(logging.WARNING, '     k.bsp present.')])

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    @pytest.mark.parametrize('option, template_options, log_lines', [
        ('SPK', {'SPK': {}}, [(logging.INFO, '     SPK is present.'),
                              (logging.INFO, ''),]),
        ('N/A', {}, [(logging.INFO, '')])])
    def test_validate_pds3_option_template_check_accepts_valid_option(
            self, mocker, caplog, tmp_path, option, template_options,
            log_lines) -> None:
        # Check that, if PDS3 contains an option in the template (or the N/A
        # placeholder), it passes the template check without generating any errors.

        # Build a KernelList with a PDS3.
        kernel_list, setup, output_path = self.make_kernel_list(
            mocker, tmp_path, self.block('data/spk/k.bsp', option, 'd'),
            kernels=['k.bsp'], present_kernels=('k.bsp',), pds_version='3',
            pds3_mission_template={'DATA_SET_ID': 'X',
                                   'maklabel_options': template_options})

        # Capture the logs and check the log messages.
        with caplog.at_level(logging.INFO):
            kernel_list.validate()

        expected = self.expected_logs(
            setup, output_path,
            pds3=[(logging.INFO, '-- Display all the MAKLABEL_OPTIONS:'),
                  (logging.INFO, f'     {option}'),
                  (logging.INFO, ''),
                  (logging.INFO, '-- Check that all template tags used in the list are present in template:'),
                  *log_lines])

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_validate_pds3_option_template_check_rejects_unknown_option(
            self, mocker, tmp_path) -> None:
        # Check that PDS3 has an option absent from the template (and not "N/A").

        # Build a KernelList with an option that is not in the template.
        kernel_list, _, _ = self.make_kernel_list(
            mocker, tmp_path, self.block('data/spk/k.bsp', 'CK', 'd'),
            kernels=['k.bsp'], present_kernels=('k.bsp',), pds_version='3',
            pds3_mission_template={'DATA_SET_ID': 'X',
                                   'maklabel_options': {'SPK': {}}})

        # This behaviour raises NPBError directly. Also, checks the returned
        # message.
        with pytest.raises(NPBError, match='CK not in configuration.'):
            kernel_list.validate()

    def test_validate_aborts_when_complete_kernel_list_contains_duplicates(
            self, mocker, tmp_path) -> None:
        # Verify the second duplicate check aborts validation when duplicates
        # are detected across the complete release-list.

        # Create a block with a kernel.
        content = self.block('spice_kernels/spk/current.bsp', 'SPK',
                             'description')

        # Build a KernelList.
        kernel_list, setup, _ = self.make_kernel_list(
            mocker, tmp_path, content,
            kernels=['current.bsp'],
            present_kernels=('current.bsp',))

        # The helper mocks check_list_duplicates to False; restore the real logic
        # so the cross-release (second) check detects the duplicate for real. The
        # current list has no internal duplicate (first check passes); the merged
        # release lists do (second check aborts).
        mocker.patch('pds.naif_pds4_bundler.classes.list.check_list_duplicates',
                     side_effect=lambda lst: len(lst) != len(set(lst)))

        # Add a second release list repeating the kernel -> cross-release duplicate.
        (Path(setup.working_directory) / 'maven_release_02.kernel_list'
         ).write_text(
            self.block('spice_kernels/spk/current.bsp', 'SPK', 'description'),
            encoding='utf-8')

        # This behaviour raises NPBError directly. Also, checks the returned
        # message.
        with pytest.raises(NPBError, match='List contains duplicates.'):
            kernel_list.validate()

    def test_validate_diff_compares_with_previous_list(self, mocker,
                                                       tmp_path) -> None:
        # Check that with diff and increment enabled and a previous release list
        # available, compare_files is invoked with the diff argument last.

        compare_files_mock = mocker.patch(
            'pds.naif_pds4_bundler.classes.list.compare_files')

        content = self.block('spice_kernels/spk/k.bsp', 'SPK', 'd')

        # Build a KernelList with the flags diff and increment enabled.
        kernel_list, setup, _ = self.make_kernel_list(
            mocker, tmp_path, content, kernels=['k.bsp'],
            present_kernels=('k.bsp',), diff='diff-arg', increment=True)

        # Create a second list of releases to carry out the comparison.
        (Path(setup.working_directory) / 'maven_release_02.kernel_list').write_text(
            self.block('spice_kernels/spk/old.bsp', 'SPK', 'd'),
            encoding='utf-8')

        kernel_list.validate()

        # Check that the compare_files function has been called.
        compare_files_mock.assert_called_once()
        assert compare_files_mock.call_args.args[-1] == 'diff-arg'

    def test_validate_diff_previous_list_unavailable(self, mocker, caplog,
                                                     tmp_path) -> None:
        # Check the missing-previous path: with diff and increment enabled but
        # only one release list present, kernel_lists[-2] raises IndexError,
        # which the except clause turns into an error log instead of crashing.

        # Build a KernleList.
        kernel_list, setup, output_path = self.make_kernel_list(
            mocker, tmp_path, self.block('spice_kernels/spk/k.bsp', 'SPK', 'd'),
            kernels=['k.bsp'], present_kernels=('k.bsp',),
            diff='diff-arg', increment=True)

        # Capture the logs and check the log messages and log level.
        with caplog.at_level(logging.INFO):
            kernel_list.validate()

        expected = self.expected_logs(
            setup, output_path,
            suffix=[(logging.INFO, '-- Comparing current list with previous list:'),
                    (logging.INFO, ''),
                    (logging.ERROR, '-- Previous list not available.')])

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_validate_diff_current_list_unavailable(self, mocker, caplog,
                                                    tmp_path) -> None:
        """With diff and increment enabled but no release list found at all,
        validate() must log that the current list is missing instead of
        raising an IndexError, and must not report it as a missing previous
        list (that message is for the single-list case)."""
        # Build a KernelList.
        kernel_list, _, _ = self.make_kernel_list(
            mocker, tmp_path, self.block('spice_kernels/spk/k.bsp', 'SPK', 'd'),
            kernels=['k.bsp'], present_kernels=('k.bsp',),
            diff='diff-arg', increment=True)

        # Make the release-list glob come back empty.
        mocker.patch('pds.naif_pds4_bundler.classes.list.glob.glob',
                     return_value=[])

        # Capture the logs and check the log messages and log level.
        with caplog.at_level(logging.INFO):
            kernel_list.validate()

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert (logging.ERROR, '-- Current list not available.') in results
        assert (logging.ERROR, '-- Previous list not available.') not in results

    @pytest.mark.parametrize("side_effect", [
        pytest.param(OSError("boom"), id="oserror-bad-file"),
        pytest.param(
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
            id="unicodedecodeerror-non-utf8"),
    ])
    def test_validate_diff_previous_list_compare_files_error(
            self, mocker, caplog, tmp_path, side_effect) -> None:
        """compare_files() opens both lists with encoding='utf-8' and can fail
        with either an OSError (e.g. the file becomes unreadable between the
        glob and the open) or UnicodeDecodeError (a legacy previous list that
        isn't valid UTF-8) - except (IndexError, OSError, UnicodeDecodeError)
        must catch both, falling back to the same "not available" error as a
        missing file."""
        compare_files_mock = mocker.patch(
            'pds.naif_pds4_bundler.classes.list.compare_files')
        compare_files_mock.side_effect = side_effect

        content = self.block('spice_kernels/spk/k.bsp', 'SPK', 'd')

        # Unlike test_validate_diff_previous_list_unavailable above, a SECOND
        # release list must exist on disk: this test is about compare_files()
        # itself failing, which only runs once kernel_lists[-2] has already
        # succeeded (a single-file glob would raise IndexError before
        # compare_files() is ever called, testing the wrong code path).
        kernel_list, setup, _ = self.make_kernel_list(
            mocker, tmp_path, content, kernels=['k.bsp'],
            present_kernels=('k.bsp',), diff='diff-arg', increment=True)

        (Path(setup.working_directory) / 'maven_release_02.kernel_list').write_text(
            self.block('spice_kernels/spk/old.bsp', 'SPK', 'd'),
            encoding='utf-8')

        with caplog.at_level(logging.INFO):
            kernel_list.validate()

        results = [(r[1], r[2]) for r in caplog.record_tuples]
        assert (logging.ERROR, '-- Previous list not available.') in results

    def test_validate_diff_previous_list_propagates_unrelated_exception(
            self, mocker, tmp_path) -> None:
        """A bug in compare_files() that isn't a missing-file or bad-encoding
        case (here a stand-in TypeError) must propagate and crash validate(),
        not be misreported as "previous list not available" - proving
        except (IndexError, OSError, UnicodeDecodeError) is still a narrow
        catch, not a route back to swallowing everything."""
        compare_files_mock = mocker.patch(
            'pds.naif_pds4_bundler.classes.list.compare_files')
        compare_files_mock.side_effect = TypeError("boom")

        content = self.block('spice_kernels/spk/k.bsp', 'SPK', 'd')

        kernel_list, setup, _ = self.make_kernel_list(
            mocker, tmp_path, content, kernels=['k.bsp'],
            present_kernels=('k.bsp',), diff='diff-arg', increment=True)

        (Path(setup.working_directory) / 'maven_release_02.kernel_list').write_text(
            self.block('spice_kernels/spk/old.bsp', 'SPK', 'd'),
            encoding='utf-8')

        with pytest.raises(TypeError, match="boom"):
            kernel_list.validate()


class TestKernelListValidateChecks:

    @pytest.fixture
    def kernel_list(self, caplog, tmp_path) -> KernelList:
        # A real KernelList with a plan of two kernels; the checks only need
        # the plan, the mission, the formatted list configuration and the
        # directories (two for the kernels, one for the bundle and the
        # working one).
        caplog.set_level(logging.INFO)

        setup = make_kernel_list_setup(
            tmp_path, mission_name='MAVEN', mission_acronym='maven',
            kernels_directory=[str(tmp_path / 'kernels_1'),
                               str(tmp_path / 'kernels_2')],
            bundle_directory=str(tmp_path / 'bundle'),
            working_directory=str(tmp_path / 'working'))
        (tmp_path / 'working').mkdir()

        kernel_list = KernelList(setup)
        kernel_list.kernel_list = ['a.bsp', 'b.bsp']
        kernel_list.json_formatted_lst = ['{', '}']

        return kernel_list

    @pytest.mark.parametrize(
        ['counts', 'expectation', 'expected'],
        [((2, 2, 2), nullcontext(), []),
         *[(counts, pytest.raises(Exception, match='same number of entries'),
            [('ERROR', 'List does not have the same number of entries for:'),
             ('ERROR', f'   FILE             ({counts[0]})'),
             ('ERROR', f'   MAKLABEL_OPTIONS ({counts[1]})'),
             ('ERROR', f'   DESCRIPTION      ({counts[2]})'),
             ('ERROR', ''),
             ('ERROR', '-- Display MAVEN kernel list configuration file to'
                       ' double-check.'),
             ('INFO', '{'),
             ('INFO', '}'),
             ('ERROR', '')])
           for counts in [(3, 2, 2), (2, 3, 2), (2, 2, 3), (1, 2, 3)]]])
    def test_check_entry_counts(self, caplog, kernel_list, counts,
                                expectation, expected) -> None:
        entries = KernelListEntries([], [], *counts)

        with expectation:
            kernel_list._check_entry_counts(entries)

        assert [(r.levelname, r.getMessage())
                for r in caplog.records] == expected

    def test_check_entry_counts_raises_bare_exception(
            self, kernel_list) -> None:
        # pytest.raises(Exception) also accepts NPBError, so the exact type
        # is pinned in its own test.
        with pytest.raises(Exception) as exc_info:
            kernel_list._check_entry_counts(KernelListEntries([], [], 1, 2, 3))

        assert exc_info.type is Exception

    @pytest.mark.parametrize(['kernels', 'expectation'], [
        (['a.bsp', 'b.bsp'], nullcontext()),
        ([], nullcontext()),
        (['c.bsp', 'a.bsp'],
         pytest.raises(NPBError, match='^   c.bsp not in list.$')),
        (['a.bsp', 'c.bsp'],
         pytest.raises(NPBError, match='^   c.bsp not in list.$'))])
    def test_check_kernels_in_plan(self, kernel_list, kernels,
                                   expectation) -> None:
        with expectation:
            kernel_list._check_kernels_in_plan(kernels)

    @pytest.mark.parametrize(['kernels', 'expectation'], [
        (['a.bsp', 'b.bsp'], nullcontext()),
        ([], nullcontext()),
        (['a.bsp', 'a.bsp'],
         pytest.raises(NPBError, match='^List contains duplicates.$')),
        (['a.bsp', 'b.bsp', 'a.bsp'],
         pytest.raises(NPBError, match='^List contains duplicates.$'))])
    def test_check_list_duplicates(self, kernel_list, kernels,
                                   expectation) -> None:
        with expectation:
            kernel_list._check_list_duplicates(kernels)

    @pytest.mark.parametrize(['kernels', 'files', 'expected'], [
        # Present in a sub-directory of the first kernels directory.
        (['a.bsp'], ['kernels_1/sub/a.bsp'],
         [('INFO', '     All kernels present.'), ('INFO', '')]),
        # Present only in the second kernels directory.
        (['a.bsp'], ['kernels_2/a.bsp'],
         [('INFO', '     All kernels present.'), ('INFO', '')]),
        (['a.bsp'], [],
         [('WARNING', '     a.bsp not present. Kernel might be mapped.'),
          ('INFO', '')]),
        # A missing meta-kernel is expected and does not count as missing.
        (['m.tm'], [],
         [('INFO', '     m.tm not present as expected.'),
          ('INFO', '     All kernels present.'),
          ('INFO', '')]),
        # Known defect: the 'present' flag is never reset, so the outcome
        # depends on the order of the kernels. Absent kernel first: warns.
        (['b.bsp', 'a.bsp'], ['kernels_1/a.bsp'],
         [('WARNING', '     b.bsp not present. Kernel might be mapped.'),
          ('INFO', '')]),
        # Known defect: present kernel first, so the absent one is silent and
        # the log claims that all kernels are present.
        (['a.bsp', 'b.bsp'], ['kernels_1/a.bsp'],
         [('INFO', '     All kernels present.'), ('INFO', '')]),
        ([], [],
         [('INFO', '     All kernels present.'), ('INFO', '')])])
    def test_check_kernels_present(self, caplog, tmp_path, kernel_list,
                                   kernels, files, expected) -> None:
        for file in files:
            (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / file).write_text('x', encoding='utf-8')
        header = [('INFO', '-- Checking that kernels are present in: '),
                  ('INFO', f'   {tmp_path / "kernels_1"}'),
                  ('INFO', f'   {tmp_path / "kernels_2"}')]

        kernel_list._check_kernels_present(kernels)

        assert [(r.levelname, r.getMessage())
                for r in caplog.records] == header + expected

    @pytest.mark.parametrize(['kernels', 'files', 'expected'], [
        (['a.bsp'], [],
         [('INFO', '     No kernels present in final area.'), ('INFO', '')]),
        (['a.bsp', 'b.bsp'], ['bundle/maven_spice/spice_kernels/spk/a.bsp'],
         [('WARNING', '     a.bsp present.'), ('INFO', '')]),
        (['a.bsp', 'b.bsp'],
         ['bundle/maven_spice/spice_kernels/spk/a.bsp',
          'bundle/maven_spice/spice_kernels/spk/b.bsp'],
         [('WARNING', '     a.bsp present.'),
          ('WARNING', '     b.bsp present.'),
          ('INFO', '')]),
        # A kernel under the directory of another kernel type is not a match.
        (['a.bsp'], ['bundle/maven_spice/spice_kernels/ck/a.bsp'],
         [('INFO', '     No kernels present in final area.'), ('INFO', '')]),
        ([], [],
         [('INFO', '     No kernels present in final area.'),
          ('INFO', '')])])
    def test_check_kernels_not_in_bundle(self, caplog, tmp_path, kernel_list,
                                         kernels, files, expected) -> None:
        for file in files:
            (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / file).write_text('x', encoding='utf-8')
        header = [('INFO', f'-- Checking that kernels are present in '
                           f'{tmp_path / "bundle"}: ')]

        kernel_list._check_kernels_not_in_bundle(kernels)

        assert [(r.levelname, r.getMessage())
                for r in caplog.records] == header + expected

    @pytest.mark.parametrize(
        ['pds_version', 'options', 'template', 'expectation', 'expected'], [
            # PDS4 does no check: the template is not even read.
            ('4', ['OPT_A'], {}, nullcontext(), []),
            ('3', ['OPT_B', 'OPT_A', 'OPT_B'], _PDS3_TEMPLATE, nullcontext(),
             [_PDS3_DISPLAY_HEADER,
              ('INFO', '     OPT_A'),
              ('INFO', '     OPT_B'),
              ('INFO', ''),
              _PDS3_CHECK_HEADER,
              ('INFO', '     OPT_A is present.'),
              ('INFO', '     OPT_B is present.'),
              ('INFO', '')]),
            # The 'None' tokens are not options.
            ('3', ['None', 'OPT_A'], _PDS3_TEMPLATE, nullcontext(),
             [_PDS3_DISPLAY_HEADER,
              ('INFO', '     OPT_A'),
              ('INFO', ''),
              _PDS3_CHECK_HEADER,
              ('INFO', '     OPT_A is present.'),
              ('INFO', '')]),
            ('3', [], _PDS3_TEMPLATE, nullcontext(),
             [_PDS3_DISPLAY_HEADER, ('INFO', ''),
              _PDS3_CHECK_HEADER, ('INFO', '')]),
            # 'N/A' is displayed but is neither checked nor reported.
            ('3', ['N/A'], _PDS3_TEMPLATE, nullcontext(),
             [_PDS3_DISPLAY_HEADER,
              ('INFO', '     N/A'),
              ('INFO', ''),
              _PDS3_CHECK_HEADER,
              ('INFO', '')]),
            # The options are sorted, so the order of the input does not
            # change which options are reported before the failure.
            *[('3', options, _PDS3_TEMPLATE,
               pytest.raises(NPBError, match='^OPT_Z not in configuration.$'),
               [_PDS3_DISPLAY_HEADER,
                ('INFO', '     OPT_A'),
                ('INFO', '     OPT_Z'),
                ('INFO', ''),
                _PDS3_CHECK_HEADER,
                ('INFO', '     OPT_A is present.')])
              for options in (['OPT_A', 'OPT_Z'], ['OPT_Z', 'OPT_A'])],
            # A template without the options table fails after the headers.
            ('3', ['OPT_A'], {},
             pytest.raises(KeyError, match='maklabel_options'),
             [_PDS3_DISPLAY_HEADER,
              ('INFO', '     OPT_A'),
              ('INFO', ''),
              _PDS3_CHECK_HEADER])])
    def test_check_pds3_options(self, caplog, kernel_list, pds_version,
                                options, template, expectation,
                                expected) -> None:
        kernel_list.setup.pds_version = pds_version
        kernel_list.setup.pds3_mission_template = template

        with expectation:
            kernel_list._check_pds3_options(options)

        assert [(r.levelname, r.getMessage())
                for r in caplog.records] == expected

    @pytest.mark.parametrize(['files', 'names'], [
        ({}, []),
        ({'maven_release_03.kernel_list': _LIST_WITH_A},
         ['maven_release_03.kernel_list']),
        # Created in reverse order: the lists are checked and returned
        # sorted.
        ({'maven_release_03.kernel_list': _LIST_WITH_B,
          'maven_release_02.kernel_list': _LIST_WITH_A},
         ['maven_release_02.kernel_list', 'maven_release_03.kernel_list']),
        # Known defect: the name pattern does not match every list name, so
        # this list is neither checked nor returned.
        ({'maven_labels_03.kernel_list': _LIST_WITH_A}, [])])
    def test_check_release_history(self, caplog, tmp_path, kernel_list, files,
                                   names) -> None:
        working = tmp_path / 'working'
        for name, content in files.items():
            (working / name).write_bytes(content)

        result = kernel_list._check_release_history()

        assert result == [str(working / name) for name in names]
        assert [(r.levelname, r.getMessage()) for r in caplog.records] == (
            release_history_logs(working, names)
            + [('INFO', '     List contains no duplicates.'), ('INFO', '')])

    @pytest.mark.parametrize(['files', 'expectation', 'names'], [
        ({'maven_release_02.kernel_list': _LIST_WITH_A,
          'maven_release_03.kernel_list': _LIST_WITH_A},
         pytest.raises(NPBError, match='^List contains duplicates.$'),
         ['maven_release_02.kernel_list', 'maven_release_03.kernel_list']),
        ({'maven_release_03.kernel_list': _LIST_NOT_UTF8},
         pytest.raises(UnicodeDecodeError), ['maven_release_03.kernel_list'])])
    def test_check_release_history_raises(self, caplog, tmp_path, kernel_list,
                                          files, expectation, names) -> None:
        working = tmp_path / 'working'
        for name, content in files.items():
            (working / name).write_bytes(content)

        with expectation:
            kernel_list._check_release_history()

        assert [(r.levelname, r.getMessage()) for r in caplog.records] == (
            release_history_logs(working, names))

    def test_check_release_history_sorts_the_lists(
            self, mocker, caplog, tmp_path, kernel_list) -> None:
        # The order glob returns depends on the file system, so it is fixed
        # here to be the opposite of the sorted one.
        working = tmp_path / 'working'
        later = working / 'maven_release_03.kernel_list'
        earlier = working / 'maven_release_02.kernel_list'
        later.write_bytes(_LIST_WITH_B)
        earlier.write_bytes(_LIST_WITH_A)
        mocker.patch('pds.naif_pds4_bundler.classes.list.glob.glob',
                     return_value=[str(later), str(earlier)])

        result = kernel_list._check_release_history()

        assert result == [str(earlier), str(later)]
        assert [r.getMessage() for r in caplog.records
                if 'Adding' in r.getMessage()] == [
            f'     Adding {earlier} in check.', f'     Adding {later} in check.']

    @pytest.mark.parametrize(
        ['diff', 'increment', 'lists', 'effect', 'expectation', 'expected',
         'calls'], [
            # Both the argument and an increment are needed to compare.
            (None, True, ['r02', 'r03'], None, nullcontext(), [], []),
            ('log', False, ['r02', 'r03'], None, nullcontext(), [], []),
            ('log', True, [], None, nullcontext(),
             _COMPARE_HEADER + [('ERROR', '-- Current list not available.')],
             []),
            ('log', True, ['r03'], None, nullcontext(),
             _COMPARE_HEADER + [('ERROR', '-- Previous list not available.')],
             []),
            ('log', True, ['r02', 'r03'], None, nullcontext(),
             _COMPARE_HEADER, [('r03', 'r02', 'log')]),
            # The last two lists are compared, whatever came before.
            ('files', True, ['r01', 'r02', 'r03'], None, nullcontext(),
             _COMPARE_HEADER, [('r03', 'r02', 'files')]),
            # A read error and an index error are reported the same way.
            ('log', True, ['r02', 'r03'], OSError('unreadable'),
             nullcontext(),
             _COMPARE_HEADER + [('ERROR', '-- Previous list not available.')],
             [('r03', 'r02', 'log')]),
            ('log', True, ['r02', 'r03'],
             UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid start byte'),
             nullcontext(),
             _COMPARE_HEADER + [('ERROR', '-- Previous list not available.')],
             [('r03', 'r02', 'log')]),
            ('log', True, ['r02', 'r03'], RuntimeError('unrelated'),
             pytest.raises(RuntimeError, match='^unrelated$'),
             _COMPARE_HEADER, [('r03', 'r02', 'log')])])
    def test_compare_with_previous_list(self, mocker, caplog, kernel_list,
                                        diff, increment, lists, effect,
                                        expectation, expected,
                                        calls) -> None:
        compare_files = mocker.patch(
            'pds.naif_pds4_bundler.classes.list.compare_files',
            side_effect=effect)
        kernel_list.setup.args.diff = diff
        kernel_list.setup.increment = increment

        with expectation:
            kernel_list._compare_with_previous_list(lists)

        assert [(r.levelname, r.getMessage())
                for r in caplog.records] == expected
        assert [call.args for call in compare_files.call_args_list] == [
            (fromfile, tofile, kernel_list.setup.working_directory, display)
            for fromfile, tofile, display in calls]


class TestKernelListWriteCompleteList:

    @staticmethod
    def make_kernel_list(
            tmp_path, **setup_overrides) -> tuple[KernelList, SimpleNamespace, Path]:
        # Build an isolated working directory for the files created and consumed by
        # write_complete_list
        working_directory = tmp_path / 'working'
        working_directory.mkdir(exist_ok=True)

        # Build the minimum setup required to instantiate KernelList and execute
        # write_complete_list. Any test-specific setup value can be overridden.
        setup = make_kernel_list_setup(tmp_path,
                                       mission_acronym='maven',
                                       working_directory=str(working_directory),
                                       kernel_list_config={},
                                       **setup_overrides)

        # Real KernelList instance.
        kernel_list = KernelList(setup)

        # Expected output path produced by write_complete_list.
        output_path = working_directory / 'maven_complete.kernel_list'

        return kernel_list, setup, output_path

    def test_write_complete_list_merges_release_lists_in_reverse_order_and_validates(
            self, mocker, tmp_path) -> None:
        # Check the happy path: release lists are merged in reverse order, the complete
        # list is regenerated, state is updated and validation is requested.

        # Mock validate_complete call.
        validate_complete_mock = mocker.patch.object(KernelList, 'validate_complete',
                                                     autospec=True)

        # Build a real KernelList with a minimal setup and the expected file
        # path.
        kernel_list, _, output_path = self.make_kernel_list(tmp_path)
        working_directory = Path(kernel_list.setup.working_directory)

        # Create tree valid release files.
        release_01 = working_directory / 'maven_release_01.kernel_list'
        release_02 = working_directory / 'maven_release_02.kernel_list'
        release_03 = working_directory / 'maven_release_03.kernel_list'

        release_01.write_text('RELEASE 01\n', encoding='utf-8')
        release_02.write_text('RELEASE 02\n', encoding='utf-8')
        release_03.write_text('RELEASE 03\n', encoding='utf-8')

        # Create unrelated files that must be ignored because they do not match the
        # exact release-list glob used by write_complete_list.
        (working_directory / 'maven_label_99.kernel_list').write_text(
            'LABEL\n', encoding='utf-8')
        (working_directory / 'other_release_04.kernel_list').write_text(
            'OTHER\n', encoding='utf-8')

        # Build an old complete_list.
        output_path.write_text('OLD COMPLETE LIST\n', encoding='utf-8')

        kernel_list.write_complete_list()

        # Check the complete list is created and contains the merged release
        # lists in reverse order.
        assert output_path.read_text(encoding='utf-8') == (
            'RELEASE 03\n'
            'RELEASE 02\n'
            'RELEASE 01\n')

        # Check that the method updates the complete_list attribute.
        assert kernel_list.complete_list == 'maven_complete.kernel_list'

        # Check that write_complete_list ultimately requests validation of the
        # complete list, but without executing the actual implementation.
        validate_complete_mock.assert_called_once_with(kernel_list)

    def test_write_complete_list_raises_on_no_release_lists(
            self, mocker, tmp_path) -> None:
        """With no release lists, an NPBError caused by a ValueError is
        raised and the complete list is left empty.
        """
        # Mock the validate_complete call so this test isolates the
        # empty-release-list path.
        validate_complete_mock = mocker.patch.object(KernelList, 'validate_complete',
                                                     autospec=True)

        # An empty working directory makes max() fail on an empty list.
        kernel_list, _, output_path = self.make_kernel_list(tmp_path)

        with pytest.raises(
                NPBError,
                match='No release kernel lists available.') as excinfo:
            kernel_list.write_complete_list()

        assert isinstance(excinfo.value.__cause__, ValueError)

        # Check that the file exists and is empty.
        assert output_path.exists()
        assert output_path.read_text(encoding='utf-8') == ''

        # The error is raised before the complete-list filename is published,
        # so complete_list keeps its initial empty value.
        assert kernel_list.complete_list == ''

        # validate_complete is never reached: the error is raised before it.
        validate_complete_mock.assert_not_called()

    def test_write_complete_list_logs_added_release_lists(
            self, mocker, caplog, tmp_path) -> None:
        # Verify that write_complete_list logs every release list it adds,
        # using the same reverse order in which the files are processed.

        # Mock validate_complete and check_consecutive calls.
        validate_complete_mock = mocker.patch.object(KernelList, 'validate_complete',
                                                     autospec=True)

        # In this case, the check_consecutive mock uses return_value=True to
        # avoid a warning.
        mocker.patch.object(KernelList, '_check_consecutive',
                            return_value=True)

        # Build a real KernelList with a minimal setup and the expected file
        # path.
        kernel_list, _, _ = self.make_kernel_list(tmp_path)

        # Build the files.
        working_directory = Path(kernel_list.setup.working_directory)

        release_01 = working_directory / 'maven_release_01.kernel_list'
        release_02 = working_directory / 'maven_release_02.kernel_list'

        release_01.write_text('RELEASE 01\n', encoding='utf-8')
        release_02.write_text('RELEASE 02\n', encoding='utf-8')

        # Capture the logs.
        with caplog.at_level(logging.INFO):
            kernel_list.write_complete_list()

        expected = [
            (logging.INFO, f'-- Adding {release_02}'),
            (logging.INFO, f'-- Adding {release_01}')]

        results = [(record[1], record[2]) for record in caplog.record_tuples]

        # Check the expected logs.
        assert results == expected

        # Check the validate_complete called once.
        validate_complete_mock.assert_called_once_with(kernel_list)

    def test_write_complete_list_logs_warning_when_releases_are_not_consecutive(
            self, mocker, caplog, tmp_path) -> None:
        # Verify the incomplete-release branch: non-consecutive release lists
        # are still merged, but write_complete_list logs a warning before
        # validation.

        # Mock the validate_complete and check_consecutive calls.
        validate_complete_mock = mocker.patch.object(KernelList, 'validate_complete',
                                                     autospec=True)

        # Build a real KernelList with a minimal setup and the expected file
        # path.
        kernel_list, _, _ = self.make_kernel_list(tmp_path)

        # Build the files.
        working_directory = Path(kernel_list.setup.working_directory)
        release_01 = working_directory / 'maven_release_01.kernel_list'
        release_03 = working_directory / 'maven_release_03.kernel_list'

        release_01.write_text('RELEASE 01\n', encoding='utf-8')
        release_03.write_text('RELEASE 03\n', encoding='utf-8')

        # Capture the logs
        with caplog.at_level(logging.INFO):
            kernel_list.write_complete_list()

        expected = [
            (logging.INFO, f'-- Adding {release_03}'),
            (logging.INFO, f'-- Adding {release_01}'),
            (logging.WARNING, '-- Incomplete Kernel lists available: [3, 1]')]

        results = [(record[1], record[2]) for record in caplog.record_tuples]

        # Check the logs.
        assert results == expected

        # Even if a warning has been issued, the method does not terminate. It
        # continues and requests full validation.
        validate_complete_mock.assert_called_once_with(kernel_list)

    @pytest.mark.skip(
        reason='To be updated after tests for validate_complete are available.')
    def test_write_complete_list_propagates_validate_complete_errors_after_side_effects(
            self, mocker, tmp_path) -> None:
        # validate_complete is a boundary here, but write_complete_list must have
        # produced the complete file and updated complete_list before it raises.
        validate_complete_mock = mocker.patch.object(
            KernelList, 'validate_complete', autospec=True,
            side_effect=Exception('complete validation failed'))

        # Build a real KernelList instance and the expected complete-list path.
        kernel_list, _, output_path = self.make_kernel_list(tmp_path)

        # Build a valid release list.
        release_01 = (
                Path(kernel_list.setup.working_directory) /
                'maven_release_01.kernel_list')
        release_01.write_text('RELEASE 01\n', encoding='utf-8')

        # Capture the exception.
        with pytest.raises(Exception, match='complete validation failed'):
            kernel_list.write_complete_list()

        # Although the method threw an exception, the file has been created.
        assert output_path.read_text(encoding='utf-8') == 'RELEASE 01\n'
        assert kernel_list.complete_list == 'maven_complete.kernel_list'

        # The validate_complete must be called once and its exception
        # propagated.
        validate_complete_mock.assert_called_once_with(kernel_list)

    def test_write_complete_list_raises_on_non_numeric_release_token(
            self, tmp_path) -> None:
        """A release token that is not a number raises an NPBError that
        names the token and the file, caused by a ValueError.
        """
        kernel_list, _, _ = self.make_kernel_list(tmp_path)
        working_directory = Path(kernel_list.setup.working_directory)

        # 'abc' is the token at position [-3] after replacing '_' with '.'
        # in 'maven_release_abc.kernel_list'.
        bad_release = working_directory / 'maven_release_abc.kernel_list'
        bad_release.write_text('RELEASE BAD\n', encoding='utf-8')

        with pytest.raises(
                NPBError,
                match="Non-numeric release token 'abc'") as excinfo:
            kernel_list.write_complete_list()

        assert isinstance(excinfo.value.__cause__, ValueError)


class TestKernelListValidateComplete:
    """Tests for KernelList.validate_complete.

    validate_complete parses the *complete* kernel list (the merge of every
    release list) and performs three checks:

      1. FILE / MAKLABEL_OPTIONS / DESCRIPTION entry counts must match.
      2. The collected kernels must contain no duplicates.
      3. For PDS3 only: every MAKLABEL_OPTION used must appear in the mission
         template file as ``--<option>``.

    The method is heavily side effect driven (it logs almost everything and only
    raises via ``NPBError`` -- for checks 2 and 3 -- or a bare ``Exception``
    for check 1), so the tests below isolate the *logging* from the
    *control-flow* boundaries exactly as the sibling ``TestKernelListValidate``
    class does.
    """

    @staticmethod
    def block(file_value: str, options: str, description: str) -> str:
        # Reuse the same three-line entry shape produced by write_list, so the
        # fixtures read like a real complete kernel list. Kept identical to
        # TestKernelListValidate.block to avoid diverging test vocabularies.
        return (f"FILE             = {file_value}\n"
                f"MAKLABEL_OPTIONS = {options}\n"
                f"DESCRIPTION      = {description}\n")

    @staticmethod
    def make_kernel_list(mocker, tmp_path, complete_content,
                         duplicates=False, template_content=None,
                         **setup_overrides) -> tuple[KernelList, SimpleNamespace, Path]:
        # Build a real KernelList wired up to run validate_complete.
        #
        # validate_complete only reads:
        #   * setup.working_directory + os.sep + self.complete_list  (the list)
        #   * setup.pds_version                                      (PDS3 branch)
        #   * setup.mission_name                                     (error log)
        #   * setup.root_dir / setup.mission_acronym                 (PDS3 template)
        #   * self.json_formatted_lst                                (error log)
        #
        # Everything else is a boundary and is mocked.

        # Real directories so the open() calls hit a genuine filesystem. Using
        # os.sep-free pathlib joins keeps this valid on Windows too.
        working_directory = tmp_path / 'working'
        config_directory = tmp_path / 'config'
        working_directory.mkdir(exist_ok=True)
        config_directory.mkdir(exist_ok=True)

        # check_list_duplicates is the only mocked collaborator inside the
        # method -- there is no longer a function call to intercept on the
        # error path, since it raises NPBError directly. Default: no
        # duplicates.
        mocker.patch('pds.naif_pds4_bundler.classes.list.check_list_duplicates',
                     return_value=duplicates)

        # Build a minimal setup. root_dir points at tmp_path so the PDS3 template
        # is resolved under tmp_path/config/<acronym>_mission_template.pds, which
        # is the layout validate_complete expects.
        setup = make_kernel_list_setup(tmp_path,
                                       mission_acronym='maven',
                                       mission_name='MAVEN',
                                       working_directory=str(working_directory),
                                       root_dir=str(tmp_path),
                                       **setup_overrides)

        kernel_list = KernelList(setup)

        # complete_list is the filename validate_complete opens inside
        # working_directory.
        kernel_list.complete_list = 'maven_complete.kernel_list'
        complete_path = working_directory / kernel_list.complete_list
        complete_path.write_text(complete_content, encoding='utf-8')

        # The mission template is only opened on the PDS3 path. Create it on
        # demand so PDS4 tests do not need it on disk.
        if template_content is not None:
            (config_directory / 'maven_mission_template.pds').write_text(
                template_content, encoding='utf-8')

        return kernel_list, setup, complete_path

    # ------------------------------------------------------------------
    # Happy paths: counts coherent, no duplicates.
    # ------------------------------------------------------------------

    @pytest.mark.parametrize('complete_content, num_entries', [
        (None, 1), (None, 2)])
    def test_validate_complete_pds4_happy_path_logs_pass_and_no_duplicates(
            self, mocker, caplog, tmp_path, complete_content, num_entries) -> None:
        # PDS4 success flow: coherent FILE/OPTIONS/DESCRIPTION counts and no
        # duplicates. The PDS3-only option/template blocks must be skipped, so
        # the log ends right after the duplicates section.

        # Build N coherent entries with distinct filenames (so no duplicates).
        content = ''.join(
            self.block(f'spice_kernels/spk/maven_{i:02d}.bsp', 'SPK', 'Orbit')
            for i in range(num_entries))

        kernel_list, _, _ = self.make_kernel_list(
            mocker, tmp_path, content)

        # Capture the logs and check the exact message/level sequence.
        with caplog.at_level(logging.INFO):
            kernel_list.validate_complete()

        expected = [
            (logging.INFO, '-- Checking list number of entries coherence:'),
            (logging.INFO, f'     PASS with total of {num_entries} entries.'),
            (logging.INFO, ''),
            (logging.INFO, '-- Checking for duplicates in kernel list:'),
            (logging.INFO, '     List contains no duplicates.'),
            (logging.INFO, '')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_validate_complete_ignores_file_and_description_lines_without_value(
            self, mocker, caplog, tmp_path) -> None:
        # Lines whose value after '=' is empty must not be counted. A FILE line
        # and a DESCRIPTION line with no value are present but, because both are
        # skipped, the three counters stay at zero and remain coherent.

        # OPTIONS has no emptiness guard in the code (it is counted regardless),
        # so we must NOT include an OPTIONS line here or the counts would
        # diverge. This isolates the empty-value guards on FILE and DESCRIPTION.
        content = ('FILE             = \n'
                   'DESCRIPTION      = \n')

        kernel_list, _, _ = self.make_kernel_list(mocker, tmp_path, content)

        with caplog.at_level(logging.INFO):
            kernel_list.validate_complete()

        # Zero coherent entries -> still a PASS with 0 entries, no duplicates.
        expected = [
            (logging.INFO, '-- Checking list number of entries coherence:'),
            (logging.INFO, '     PASS with total of 0 entries.'),
            (logging.INFO, ''),
            (logging.INFO, '-- Checking for duplicates in kernel list:'),
            (logging.INFO, '     List contains no duplicates.'),
            (logging.INFO, '')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_validate_complete_extracts_kernel_basename_from_path(
            self, mocker, tmp_path) -> None:
        # The kernel basename fed into the duplicate check is taken as the text
        # after the last '/'. Verify the exact list passed to
        # check_list_duplicates rather than only its boolean result, because the
        # basename extraction is its own logical branch.

        content = (self.block('spice_kernels/spk/a.bsp', 'SPK', 'd')
                   + self.block('spice_kernels/ck/b.bc', 'CK', 'd'))

        kernel_list, _, _ = self.make_kernel_list(mocker, tmp_path, content)

        # The helper already patches check_list_duplicates; re-patch it AFTER the
        # helper so this mock is the active one (last patch wins) and capture the
        # reference to assert the exact argument it receives.
        duplicates_mock = mocker.patch(
            'pds.naif_pds4_bundler.classes.list.check_list_duplicates',
            return_value=False)

        kernel_list.validate_complete()

        # The basename (text after the last '/') are what gets deduplicated.
        duplicates_mock.assert_called_once_with(['a.bsp', 'b.bc'])

    # ------------------------------------------------------------------
    # Entry-count mismatch: raises a bare Exception and logs the diagnostics.
    # ------------------------------------------------------------------

    @pytest.mark.parametrize('content', [
        ('FILE             = spice_kernels/spk/k.bsp\n'
         'DESCRIPTION      = only a description\n'),
        ('FILE             = spice_kernels/spk/k.bsp\n'
         'MAKLABEL_OPTIONS = SPK\n')])
    def test_validate_complete_raises_on_entry_count_mismatch(
            self, mocker, tmp_path, content) -> None:
        # Diverging FILE/OPTIONS/DESCRIPTION counts must abort validation with a
        # bare Exception, not NPBError -- this is the only failure path in
        # validate_complete that does not go through the domain exception.

        kernel_list, _, _ = self.make_kernel_list(mocker, tmp_path, content)

        with pytest.raises(Exception,
                           match='List does not have the same number of entries'):
            kernel_list.validate_complete()

    def test_validate_complete_logs_entry_count_diagnostics_before_raising(
            self, mocker, caplog, tmp_path) -> None:
        # When the counts diverge, the method must emit the full diagnostic
        # block (the three counters, the mission-name hint and the formatted JSON
        # config) and only then raise. Side-effects and the raise are asserted
        # together because the logging happens strictly before the exception.

        content = ('FILE             = spice_kernels/spk/k.bsp\n'
                   'DESCRIPTION      = d\n')

        kernel_list, setup, _ = self.make_kernel_list(mocker, tmp_path, content)

        # Pin a known formatted JSON config so the trailing INFO lines are
        # deterministic. This attribute is normally produced by read_config.
        kernel_list.json_formatted_lst = ['{', '  "k": "v"', '}']

        with caplog.at_level(logging.INFO):
            with pytest.raises(Exception,
                               match='List does not have the same number of entries'):
                kernel_list.validate_complete()

        expected = [
            (logging.INFO, '-- Checking list number of entries coherence:'),
            (logging.ERROR, 'List does not have the same number of entries for:'),
            (logging.ERROR, '   FILE             (1)'),
            (logging.ERROR, '   MAKLABEL_OPTIONS (0)'),
            (logging.ERROR, '   DESCRIPTION      (1)'),
            (logging.ERROR, ''),
            (logging.ERROR,
             f'-- Display {setup.mission_name} kernel list configuration file to'
             ' double-check.'),
            (logging.INFO, '{'),
            (logging.INFO, '  "k": "v"'),
            (logging.INFO, '}'),
            (logging.ERROR, '')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_validate_complete_miscounts_description_containing_file_word(
            self, mocker, tmp_path) -> None:
        # TODO: BUG; validate_complete counts entry types with substring 'in'
        #       tests instead of prefix checks (mirrors the known validate()
        #       bug). A balanced 1 FILE / 1 OPTIONS / 1 DESCRIPTION list whose
        #       DESCRIPTION text contains the word 'FILE' is miscounted as 2
        #       FILE entries, so the coherent list wrongly fails the count check.
        content = ('FILE             = spice_kernels/spk/k.bsp\n'
                   'MAKLABEL_OPTIONS = SPK\n'
                   'DESCRIPTION      = FILE naming kernel\n')

        kernel_list, _, _ = self.make_kernel_list(mocker, tmp_path, content)

        # Documents the buggy behaviour: this *should* pass but currently raises.
        with pytest.raises(Exception,
                           match='List does not have the same number of entries'):
            kernel_list.validate_complete()

    # ------------------------------------------------------------------
    # Duplicate detection: raises NPBError.
    # ------------------------------------------------------------------

    def test_validate_complete_reports_duplicates_via_npberror(
            self, mocker, tmp_path) -> None:
        # When check_list_duplicates returns True, validate_complete raises
        # NPBError("List contains duplicates.") directly.

        content = self.block('spice_kernels/spk/dup.bsp', 'SPK', 'd')

        kernel_list, _, _ = self.make_kernel_list(
            mocker, tmp_path, content, duplicates=True)

        with pytest.raises(NPBError, match='List contains duplicates.'):
            kernel_list.validate_complete()

    # ------------------------------------------------------------------
    # PDS3 branch: option display + template presence check.
    # ------------------------------------------------------------------

    def test_validate_complete_pds3_displays_sorted_unique_options(
            self, mocker, caplog, tmp_path) -> None:
        # On PDS3 the method deduplicates and sorts every MAKLABEL_OPTION token
        # and logs them, then checks each against the mission template. Use
        # duplicated, unsorted, multi-token option lines to exercise the
        # dedup + sort + multi-token split at once.

        # TODO: BUG; the mission-template path is built with a hardcoded
        #       forward slash (root_dir + '/config/...') instead of os.sep /
        #       os.path.join, inconsistent with the os.sep usage elsewhere in
        #       the method. It still works on Windows (which accepts '/'), but
        #       it should be normalised.

        content = (
                self.block('spice_kernels/spk/a.bsp', 'SPK LSK', 'd')
                + self.block('spice_kernels/ck/b.bc', 'CK SPK', 'd'))

        # Template must contain every distinct option as --<option> to avoid
        # the NPBError raised for a missing option; this isolates the
        # display/order logic.
        template = '--SPK\n--LSK\n--CK\n'

        kernel_list, _, _ = self.make_kernel_list(
            mocker, tmp_path, content, pds_version='3',
            template_content=template)

        with caplog.at_level(logging.INFO):
            kernel_list.validate_complete()

        # Tokens collected: SPK, LSK, CK, SPK -> unique+sorted = CK, LSK, SPK.
        expected = [
            (logging.INFO, '-- Checking list number of entries coherence:'),
            (logging.INFO, '     PASS with total of 2 entries.'),
            (logging.INFO, ''),
            (logging.INFO, '-- Checking for duplicates in kernel list:'),
            (logging.INFO, '     List contains no duplicates.'),
            (logging.INFO, ''),
            (logging.INFO, '-- Display all the MAKLABEL_OPTIONS:'),
            (logging.INFO, '     CK'),
            (logging.INFO, '     LSK'),
            (logging.INFO, '     SPK'),
            (logging.INFO, ''),
            (logging.INFO, '-- Check that all template tags used in the '
                           'list are present in template:'),
            (logging.INFO, '     CK is present.'),
            (logging.INFO, '     LSK is present.'),
            (logging.INFO, '     SPK is present.'),
            (logging.INFO, '')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_validate_complete_pds3_rejects_option_absent_from_template(
            self, mocker, tmp_path) -> None:
        # On PDS3, an option missing from the mission template must raise
        # NPBError with the "<option> not in template." message.

        content = self.block('spice_kernels/ck/b.bc', 'CK', 'd')

        # Template lacks --CK, so the presence check fails.
        template = '--SPK\n--LSK\n'

        kernel_list, _, _ = self.make_kernel_list(
            mocker, tmp_path, content, pds_version='3',
            template_content=template)

        with pytest.raises(NPBError, match='CK not in template.'):
            kernel_list.validate_complete()

    def test_validate_complete_pds3_collects_literal_none_option(
            self, mocker, caplog, tmp_path) -> None:
        # Unlike validate(), validate_complete does NOT filter a literal 'None'
        # option token: it is displayed and checked against the template like any
        # other. This documents the behavioural divergence between the two
        # methods and covers the multistep path with a single option.

        content = self.block('spice_kernels/spk/a.bsp', 'None', 'd')

        # Template must contain --None for the presence check to pass, otherwise
        # the run would escalate. This proves 'None' is treated as a real token.
        template = '--None\n'

        kernel_list, _, _ = self.make_kernel_list(
            mocker, tmp_path, content, pds_version='3',
            template_content=template)

        with caplog.at_level(logging.INFO):
            kernel_list.validate_complete()

        expected = [
            (logging.INFO, '-- Checking list number of entries coherence:'),
            (logging.INFO, '     PASS with total of 1 entries.'),
            (logging.INFO, ''),
            (logging.INFO, '-- Checking for duplicates in kernel list:'),
            (logging.INFO, '     List contains no duplicates.'),
            (logging.INFO, ''),
            (logging.INFO, '-- Display all the MAKLABEL_OPTIONS:'),
            (logging.INFO, '     None'),
            (logging.INFO, ''),
            (logging.INFO, '-- Check that all template tags used in the '
                           'list are present in template:'),
            (logging.INFO, '     None is present.'),
            (logging.INFO, '')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_validate_complete_pds3_empty_options_skips_template_loop(
            self, mocker, caplog, tmp_path) -> None:
        # PDS3 path where no option tokens were collected: an OPTIONS line with
        # no value contributes to the OPTIONS count but yields no tokens, so the
        # display and template-presence loops both run zero iterations. The
        # template file is still opened (its readlines() result is simply
        # unused), so it must exist.

        # 1 FILE / 1 OPTIONS / 1 DESCRIPTION keeps the counts coherent while the
        # OPTIONS value is empty -> opt_in_list stays empty.
        content = ('FILE             = spice_kernels/spk/k.bsp\n'
                   'MAKLABEL_OPTIONS = \n'
                   'DESCRIPTION      = d\n')

        kernel_list, _, _ = self.make_kernel_list(
            mocker, tmp_path, content, pds_version='3',
            template_content='--SPK\n')

        with caplog.at_level(logging.INFO):
            kernel_list.validate_complete()

        expected = [
            (logging.INFO, '-- Checking list number of entries coherence:'),
            (logging.INFO, '     PASS with total of 1 entries.'),
            (logging.INFO, ''),
            (logging.INFO, '-- Checking for duplicates in kernel list:'),
            (logging.INFO, '     List contains no duplicates.'),
            (logging.INFO, ''),
            (logging.INFO, '-- Display all the MAKLABEL_OPTIONS:'),
            (logging.INFO, ''),
            (logging.INFO, '-- Check that all template tags used in the '
                           'list are present in template:'),
            (logging.INFO, '')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_validate_complete_pds3_raises_when_template_file_missing(
            self, mocker, tmp_path) -> None:
        # On PDS3 with at least one option, the mission template file is opened
        # for reading. If it does not exist, open() raises FileNotFoundError and
        # the method propagates it (there is no guard). template_content is left
        # as None so the file is never created.

        content = self.block('spice_kernels/spk/a.bsp', 'SPK', 'd')

        kernel_list, _, _ = self.make_kernel_list(
            mocker, tmp_path, content, pds_version='3')

        with pytest.raises(FileNotFoundError):
            kernel_list.validate_complete()

    # ------------------------------------------------------------------
    # I/O boundary: the complete list itself must exist.
    # ------------------------------------------------------------------

    def test_validate_complete_raises_when_complete_list_missing(
            self, mocker, tmp_path) -> None:
        # The very first action is opening the complete list. If complete_list
        # points at a non-existent file, open() raises FileNotFoundError before
        # any check runs.
        kernel_list, _, complete_path = self.make_kernel_list(
            mocker, tmp_path, 'placeholder\n')

        # Remove the file created by the helper to force the missing-file path.
        complete_path.unlink()

        with pytest.raises(FileNotFoundError):
            kernel_list.validate_complete()


class TestKernelListValidateCompleteChecks:
    """Tests for the PDS3 option methods of ``validate_complete``."""

    @pytest.fixture
    def kernel_list(self, caplog: pytest.LogCaptureFixture,
                    tmp_path: Path) -> KernelList:
        """Provide a KernelList that finds its mission template in tmp_path."""
        caplog.set_level(logging.INFO)

        # The template is looked up in the 'config' directory of 'root_dir'.
        setup = make_kernel_list_setup(
            tmp_path, mission_acronym='maven', root_dir=str(tmp_path))
        (tmp_path / 'config').mkdir()

        return KernelList(setup)

    @pytest.mark.parametrize(
        ['pds_version', 'options', 'returned', 'expected'],
        [pytest.param('4', ['SPK'], [], [], id='pds4'),
         pytest.param(
             '3', ['SPK', 'LSK', 'CK', 'SPK'], ['CK', 'LSK', 'SPK'],
             [_PDS3_DISPLAY_HEADER,
              ('INFO', '     CK'),
              ('INFO', '     LSK'),
              ('INFO', '     SPK'),
              ('INFO', '')],
             id='repeated-unsorted'),
         pytest.param(
             '3', ['SPK', 'None', 'N/A'], ['N/A', 'None', 'SPK'],
             [_PDS3_DISPLAY_HEADER,
              ('INFO', '     N/A'),
              ('INFO', '     None'),
              ('INFO', '     SPK'),
              ('INFO', '')],
             id='none-and-na-kept'),
         pytest.param('3', [], [], [_PDS3_DISPLAY_HEADER, ('INFO', '')],
                      id='no-options')])
    def test_display_complete_list_options(
            self, caplog: pytest.LogCaptureFixture, kernel_list: KernelList,
            pds_version: str, options: list[str], returned: list[str],
            expected: list[tuple[str, str]]) -> None:
        """Options are logged and returned sorted and without repetitions.

        'None' and 'N/A' are kept like any other option. For PDS4 nothing is
        logged and an empty list is returned.
        """
        # Select the archive version of the case.
        kernel_list.setup.pds_version = pds_version

        # Display the options.
        result = kernel_list._display_complete_list_options(options)

        # Both the returned options and the log must match.
        assert result == returned
        assert [(r.levelname, r.getMessage())
                for r in caplog.records] == expected

    @pytest.mark.parametrize(
        ['pds_version', 'templates', 'options', 'expectation', 'expected'],
        [pytest.param('4', {}, ['SPK'], nullcontext(), [], id='pds4'),
         pytest.param(
             '3', {'maven_mission_template.pds': '--CK\n--SPK\n'},
             ['CK', 'SPK'], nullcontext(),
             [_PDS3_CHECK_HEADER,
              ('INFO', '     CK is present.'),
              ('INFO', '     SPK is present.'),
              ('INFO', '')],
             id='all-present'),
         pytest.param(
             '3', {'maven_mission_template.pds': '--CK\n'}, ['CK', 'SPK'],
             pytest.raises(NPBError, match='^SPK not in template.$'),
             [_PDS3_CHECK_HEADER, ('INFO', '     CK is present.')],
             id='option-missing'),
         pytest.param(
             '3', {'maven_mission_template.pds': '--SPK\n'}, ['None'],
             pytest.raises(NPBError, match='^None not in template.$'),
             [_PDS3_CHECK_HEADER],
             id='none-missing'),
         # TODO: BUG; 'N/A' means there are no options, but it is looked up
         #       in the template like any other one.
         pytest.param(
             '3', {'maven_mission_template.pds': '--SPK\n'}, ['N/A'],
             pytest.raises(NPBError, match='^N/A not in template.$'),
             [_PDS3_CHECK_HEADER],
             id='na-missing'),
         # TODO: BUG; the option is searched as a substring, so a longer
         #       tag of the template satisfies it.
         pytest.param(
             '3', {'maven_mission_template.pds': '--SPKX\n'}, ['SPK'],
             nullcontext(),
             [_PDS3_CHECK_HEADER,
              ('INFO', '     SPK is present.'),
              ('INFO', '')],
             id='longer-tag'),
         pytest.param(
             '3', {'maven_mission_template.pds': '--SPK\n'}, [],
             nullcontext(), [_PDS3_CHECK_HEADER, ('INFO', '')],
             id='no-options'),
         # The template is opened even if there is nothing to look for.
         pytest.param(
             '3', {}, ['SPK'], pytest.raises(FileNotFoundError),
             [_PDS3_CHECK_HEADER], id='no-template'),
         pytest.param(
             '3', {}, [], pytest.raises(FileNotFoundError),
             [_PDS3_CHECK_HEADER], id='no-template-no-options')])
    def test_check_options_in_template(
            self, caplog: pytest.LogCaptureFixture, tmp_path: Path,
            kernel_list: KernelList, pds_version: str,
            templates: dict[str, str], options: list[str],
            expectation: AbstractContextManager,
            expected: list[tuple[str, str]]) -> None:
        """Each option must appear in the mission template as '--<option>'.

        The first missing option raises NPBError, after the earlier ones have
        been logged. A missing template raises FileNotFoundError, and for
        PDS4 nothing is checked.
        """
        # Select the archive version and write the templates of the case.
        kernel_list.setup.pds_version = pds_version
        for name, content in templates.items():
            (tmp_path / 'config' / name).write_text(content, encoding='utf-8')

        # Check the options, expecting an error in the failing cases.
        with expectation:
            kernel_list._check_options_in_template(options)

        # The log shows how far the check went.
        assert [(r.levelname, r.getMessage())
                for r in caplog.records] == expected


class TestKernelListCheckProducts:
    """Tests for the ``check_products`` method.
    """

    @pytest.fixture()
    def _text_kernel(self, tmp_path) -> tuple:
        # Create maven_test.tsc on disk and return a silent KernelList
        # already pointing at it. Tests that need mocks call patch_checks
        # independently; this fixture only removes the repeated file-creation
        # and instance-construction boilerplate.
        expected_path = self.write_kernel(tmp_path, 'maven_test.tsc')
        kernel_list = self.make_kernel_list(tmp_path,
                                            kernels=['maven_test.tsc'],
                                            silent=True, verbose=False)
        return kernel_list, expected_path

    # ------------------------------------------------------------------ #
    # Static helpers
    # ------------------------------------------------------------------ #
    @staticmethod
    def make_kernel_list(tmp_path, kernels, pds_version='4', eol='\r\n',
                         silent=True, verbose=False) -> KernelList:
        # Build a real KernelList without running the heavy __init__.
        # check_products only consumes kernel_list and a handful of
        # setup attributes, so a SimpleNamespace setup is enough.
        kernels_directory = tmp_path / 'kernels'
        orbnum_directory = tmp_path / 'orbnum'
        kernels_directory.mkdir(exist_ok=True)
        orbnum_directory.mkdir(exist_ok=True)

        setup = SimpleNamespace(
            kernels_directory=[str(kernels_directory)],
            orbnum_directory=str(orbnum_directory),
            pds_version=pds_version,
            eol=eol,
            args=SimpleNamespace(silent=silent, verbose=verbose))

        kernel_list = KernelList.__new__(KernelList)
        kernel_list.kernel_list = kernels
        kernel_list.setup = setup

        return kernel_list

    @staticmethod
    def write_kernel(tmp_path, name, subdir='kernels') -> str:
        # Create a real product file so the os.walk discovery finds it.
        # Returns the absolute path that check_products is expected to
        # resolve as origin_path.
        target = tmp_path / subdir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('CONTENT\n', encoding='utf-8')
        return str(target)

    @staticmethod
    def patch_checks(mocker, **return_values) -> SimpleNamespace:
        # Resolve the module where check_products looks up its globals.
        # KernelList.__module__ names that module and sys.modules holds
        # the already-imported object, so no second import statement is needed.
        list_module = sys.modules[KernelList.__module__]

        # Patch every 'check_*' boundary: the helpers KernelList owns are
        # private methods on the class, the rest live on the list module.
        defaults = {
            'check_eol': None,
            'check_badchar': [],
            'check_line_length': [],
            'check_kernel_integrity': None,
            'check_binary_endianness': None,
            'check_permissions': None,
        }
        defaults.update(return_values)

        mocks = SimpleNamespace()
        for name, value in defaults.items():
            if name in _KERNEL_LIST_CHECKS:
                mock = mocker.patch.object(KernelList, f'_{name}',
                                           return_value=value)
            else:
                mock = mocker.patch.object(list_module, name,
                                           return_value=value)
            setattr(mocks, name, mock)

        # 'product_mapping' is only reached on the fallback path; by default
        # it returns a sentinel that never matches a real filename.
        mocks.product_mapping = mocker.patch.object(
            list_module, 'product_mapping', return_value='__no_match__')

        return mocks

    # ------------------------------------------------------------------ #
    # Path discovery
    # ------------------------------------------------------------------ #
    @pytest.mark.parametrize('product', [
        'm01_rec.orb', 'm01_rec.nrb', 'M01_REC.ORB', 'M01_REC.NRB'])
    def test_check_products_orbnum_uses_orbnum_directory(
            self, mocker, tmp_path, product) -> None:
        # ORBNUM products (.orb/.nrb, case-insensitive) are resolved against
        # the configured orbnum_directory instead of being searched in the
        # kernel directories. The path is built unconditionally, even if the
        # file does not physically exist, so no file is created here.
        mocks = self.patch_checks(mocker)
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product])

        kernel_list.check_products()

        expected_path = kernel_list.setup.orbnum_directory + os.sep + product

        # check_eol is the first boundary to receive the path, proving the
        # ORBNUM branch resolved the product.
        mocks.check_eol.assert_called_once_with(expected_path, mocker.ANY)
        mocks.check_permissions.assert_called_with(expected_path)

        # ORBNUM files skip the kernel-architecture and endianness checks.
        mocks.check_kernel_integrity.assert_not_called()
        mocks.check_binary_endianness.assert_not_called()

    def test_check_products_resolves_kernel_by_exact_name(
            self, mocker, tmp_path) -> None:
        # A regular kernel is located by walking each kernel directory and
        # matching the filename exactly. The mapping fallback must not be
        # reached, and the discovered path must reach every file check.
        mocks = self.patch_checks(mocker)
        product = 'maven_test.tsc'
        expected_path = self.write_kernel(tmp_path, product)
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product])

        kernel_list.check_products()

        mocks.product_mapping.assert_not_called()
        mocks.check_eol.assert_called_once_with(expected_path, '\n')
        mocks.check_kernel_integrity.assert_called_once_with(expected_path)

    def test_check_products_resolves_kernel_via_mapping_fallback(
            self, mocker, tmp_path) -> None:
        # When no file matches the product name directly, discovery falls back
        # to product_mapping and matches the mapped name instead. The file
        # on disk is named after the mapped value, not the product, forcing the
        # exact-match list comprehension to come back empty.
        mapped_name = 'maven_mapped.bc'
        expected_path = self.write_kernel(tmp_path, mapped_name)
        product = 'maven_logical.bc'

        mocks = self.patch_checks(mocker)
        mocks.product_mapping.return_value = mapped_name

        kernel_list = self.make_kernel_list(tmp_path, kernels=[product])
        kernel_list.check_products()

        mocks.product_mapping.assert_called_once_with(
            product, kernel_list.setup, cleanup=False)
        # '.bc' is binary: skips text checks, runs architecture + endianness.
        mocks.check_eol.assert_not_called()
        mocks.check_kernel_integrity.assert_called_once_with(expected_path)
        mocks.check_binary_endianness.assert_called_once_with(
            expected_path, endianness='little')

    def test_check_products_mapping_fallback_bug_propagates(self, mocker,
                                                            tmp_path) -> None:
        """A bug inside product_mapping (TypeError) is not a "file not
        found" case, so it must propagate instead of being misreported
        as a missing product. This proves the fallback except clause was
        narrowed from Exception to IndexError: before the fix, any
        exception here - including this one - was silently swallowed."""
        # A file must exist in the kernels directory so os.walk yields a
        # candidate filename for check_products to compare against; otherwise
        # the fallback list comprehension has nothing to iterate over and never
        # calls product_mapping at all.
        self.write_kernel(tmp_path, 'maven_mapped.bc')

        mocks = self.patch_checks(mocker)

        # Force the mapping call to fail with a bug-like exception instead of
        # returning a name, standing in for a real defect in product_mapping.
        mocks.product_mapping.side_effect = TypeError("boom")

        # This name deliberately doesn't match any file on disk, so the
        # exact-match lookup fails first (IndexError, correctly swallowed) and
        # check_products falls through to the product_mapping path.
        product = 'maven_logical.bc'
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product])

        # The TypeError from product_mapping must reach the caller unchanged,
        # not be turned into a "product not present" NPBError.
        with pytest.raises(TypeError, match="boom"):
            kernel_list.check_products()

    @pytest.mark.parametrize("side_effect", [
        pytest.param(
            FileNotFoundError("maven_release_01.kernel_list"),
            id="missing-kernel-list-file"),
        pytest.param(
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
            id="non-utf8-kernel-list-file"),
        pytest.param(
            ValueError("invalid literal for int() with base 10: 'bad'"),
            id="non-numeric-setup-release"),
    ])
    def test_check_products_mapping_fallback_reports_absent(
            self, mocker, caplog, tmp_path, side_effect) -> None:
        """product_mapping() unconditionally opens the current release's
        .kernel_list file with encoding='utf-8' (raising FileNotFoundError if
        check_products() runs before that file exists, e.g. a checks-only
        run, or UnicodeDecodeError if it isn't valid UTF-8) and computes
        int(setup.release) first (raising ValueError if setup.release is
        misconfigured). Either way, this must be treated as a real "no
        mapping" result - "product not present" - not crash, proving the
        fallback except clause covers FILE_READ_ERRORS and ValueError, not
        just IndexError."""
        # A file must exist so os.walk yields a candidate for check_products
        # to compare against and fall through to product_mapping (see the
        # bug_propagates test above for the same reasoning).
        self.write_kernel(tmp_path, 'maven_mapped.bc')

        mocks = self.patch_checks(mocker)
        mocks.product_mapping.side_effect = side_effect

        product = 'maven_logical.bc'
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product])

        with caplog.at_level(logging.INFO):
            with pytest.raises(NPBError, match=_CHECK_FATAL_MESSAGE):
                kernel_list.check_products()

        results = [(r[1], r[2]) for r in caplog.record_tuples]
        assert (logging.ERROR,
                '     Product not present in any kernel directory(ies)'
                ) in results

    def test_check_products_missing_non_mk_records_error_and_skips_checks(
            self, mocker, caplog, tmp_path) -> None:
        # A non meta-kernel product that cannot be found anywhere records a
        # fatal error, skips all file checks for that product via continue,
        # and raises NPBError.
        mocks = self.patch_checks(mocker)
        product = 'maven_absent.tsc'
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product])

        with caplog.at_level(logging.INFO):
            with pytest.raises(NPBError, match=_CHECK_FATAL_MESSAGE):
                kernel_list.check_products()

        expected = [
            (logging.WARNING, f'-- {product}'),
            (logging.ERROR, '     Product not present in any kernel directory(ies)'),
            (logging.ERROR, '')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

        # No file check ran: the product was skipped via continue.
        mocks.check_permissions.assert_not_called()
        mocks.check_kernel_integrity.assert_not_called()

    def test_check_products_missing_meta_kernel_records_warning_only(
            self, mocker, caplog, tmp_path) -> None:
        # A missing meta-kernel (.tm) is benign: it will be generated later in
        # the run, so it only raises a warning, skips file checks and does not
        # raise RuntimeError.
        mocks = self.patch_checks(mocker)
        product = 'maven_release.tm'
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product])

        with caplog.at_level(logging.INFO):
            kernel_list.check_products()  # must not raise

        expected = [
            (logging.WARNING, f'-- {product}'),
            (logging.WARNING, '     Meta-kernel will be generated during this run.')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

        mocks.check_permissions.assert_not_called()

    def test_check_products_present_in_multiple_directories_warns(
            self, mocker, caplog, tmp_path) -> None:
        # When the same kernel name exists in more than one configured kernel
        # directory the method warns, lists every location, proceeds with the
        # first directory and does not raise.
        product = 'maven_dup.tsc'

        # 'make_kernel_list' creates the 'kernels' directory; the second
        # directory is created separately. Build the instance first so both
        # directories exist before the duplicate files are written.
        mocks = self.patch_checks(mocker)
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product])

        first_dir = tmp_path / 'kernels'
        second_dir = tmp_path / 'kernels2'
        second_dir.mkdir(exist_ok=True)
        first_path = first_dir / product
        second_path = second_dir / product
        first_path.write_text('A\n', encoding='utf-8')
        second_path.write_text('B\n', encoding='utf-8')
        kernel_list.setup.kernels_directory = [str(first_dir), str(second_dir)]

        with caplog.at_level(logging.INFO):
            kernel_list.check_products()

        expected = [
            (logging.WARNING, f'-- {product}'),
            (logging.WARNING, '     Product present in multiple directories:'),
            (logging.WARNING, f'       {first_path}'),
            (logging.WARNING, f'       {second_path}'),
            (logging.WARNING, '     The product in the first directory will be used.')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected
        # The first directory wins: every file check uses the first path.
        mocks.check_kernel_integrity.assert_called_once_with(str(first_path))

    # ------------------------------------------------------------------ #
    # EOL selection and text checks
    # ------------------------------------------------------------------ #
    @pytest.mark.parametrize('pds_version', ['3', '4'])
    def test_check_products_text_kernel_always_uses_lf_eol(
            self, mocker, tmp_path, pds_version) -> None:
        # Text kernels always receive LF regardless of the configured EOL and
        # regardless of the PDS version. 'setup.eol' is set to CRLF to prove
        # the override rather than echoing the input.
        mocks = self.patch_checks(mocker)
        product = 'maven_test.tsc'
        expected_path = self.write_kernel(tmp_path, product)
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product],
                                            pds_version=pds_version, eol='\r\n')

        kernel_list.check_products()

        mocks.check_eol.assert_called_once_with(expected_path, '\n')

    @pytest.mark.parametrize('pds_version, expected_eol', [
        ('3', '\n'), ('4', '\r\n')])
    def test_check_products_orbnum_eol_follows_pds_version(
            self, mocker, tmp_path, pds_version, expected_eol) -> None:
        # ORBNUM files use LF under PDS3 and the configured EOL under PDS4.
        # 'setup.eol' is set to CRLF so the PDS3 case proves the override.
        mocks = self.patch_checks(mocker)
        product = 'm01_rec.orb'
        expected_path = str(tmp_path / 'orbnum' / product)
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product],
                                            pds_version=pds_version, eol='\r\n')

        kernel_list.check_products()

        mocks.check_eol.assert_called_once_with(expected_path, expected_eol)

    def test_check_products_orbnum_eol_error_is_warning(
            self, mocker, caplog, tmp_path) -> None:
        # A bad EOL on an ORBNUM file is recorded as a warning, so no
        # RuntimeError is raised.
        self.patch_checks(mocker, check_eol='Wrong EOL')
        product = 'm01_rec.orb'
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product])

        with caplog.at_level(logging.INFO):
            kernel_list.check_products()

        expected = [
            (logging.WARNING, f'-- {product}'),
            (logging.WARNING, '     Wrong EOL')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_check_products_badchar_and_line_length_warn(
            self, mocker, caplog, _text_kernel) -> None:
        # Bad characters and over-long lines are warnings; neither raises
        # RuntimeError. Both checks receive the kernel path, and line length
        # applies because it is a text kernel.
        kernel_list, expected_path = _text_kernel
        mocks = self.patch_checks(mocker,
                                  check_badchar=['bad char on line 1'],
                                  check_line_length=['line 2 too long'])

        with caplog.at_level(logging.INFO):
            kernel_list.check_products()

        mocks.check_badchar.assert_called_once_with(expected_path)
        mocks.check_line_length.assert_called_once_with(expected_path)

        expected = [
            (logging.WARNING, '-- maven_test.tsc'),
            (logging.WARNING, '     bad char on line 1'),
            (logging.WARNING, '     line 2 too long')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_check_products_orbnum_skips_line_length(
            self, mocker, tmp_path) -> None:
        # ORBNUM files are checked for bad characters but not for line length.
        mocks = self.patch_checks(mocker)
        product = 'm01_rec.orb'
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product])

        kernel_list.check_products()

        mocks.check_badchar.assert_called_once()
        mocks.check_line_length.assert_not_called()

    # ------------------------------------------------------------------ #
    # Architecture, endianness and permissions
    # ------------------------------------------------------------------ #
    def test_check_products_binary_kernel_runs_endianness_not_text_checks(
            self, mocker, tmp_path) -> None:
        # A binary kernel (extension starting with 'b', e.g. '.bsp') skips
        # the text checks entirely, but still runs architecture and endianness.
        mocks = self.patch_checks(mocker)
        product = 'maven_orbit.bsp'
        expected_path = self.write_kernel(tmp_path, product)
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product])

        kernel_list.check_products()

        mocks.check_eol.assert_not_called()
        mocks.check_badchar.assert_not_called()
        mocks.check_line_length.assert_not_called()
        mocks.check_kernel_integrity.assert_called_once_with(expected_path)
        mocks.check_binary_endianness.assert_called_once_with(
            expected_path, endianness='little')

    @pytest.mark.parametrize('product, failing_check, error_text, log_line', [
        ('maven_test.tsc', 'check_eol', 'Wrong EOL', '     Wrong EOL'),
        ('maven_test.tsc', 'check_kernel_integrity', 'Bad architecture',
         '     Bad architecture'),
        ('maven_orbit.bsp', 'check_binary_endianness', 'Wrong endianness',
         '     Wrong endianness')])
    def test_check_products_error_findings_are_fatal(
            self, mocker, caplog, tmp_path, product, failing_check,
            error_text, log_line) -> None:
        # Any check that returns an error string for a regular kernel must be
        # logged at ERROR level and cause NPBError to be raised. The three
        # error-producing checks are parametrized to prove they share the
        # same fatal path without duplicating the test body.
        self.patch_checks(mocker, **{failing_check: error_text})
        self.write_kernel(tmp_path, product)
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product])

        with caplog.at_level(logging.INFO):
            with pytest.raises(NPBError, match=_CHECK_FATAL_MESSAGE):
                kernel_list.check_products()

        expected = [
            (logging.WARNING, f'-- {product}'),
            (logging.ERROR, f'{log_line}'),
            (logging.ERROR, '')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_check_products_unreadable_file_raises_once(
            self, mocker, _text_kernel) -> None:
        # The real check raises NPBError instead of returning a message, so
        # an unreadable file stops check_products at the first call.
        kernel_list, expected_path = _text_kernel
        mocks = self.patch_checks(mocker)
        mocks.check_permissions.side_effect = NPBError('not readable')

        with pytest.raises(NPBError, match='not readable'):
            kernel_list.check_products()

        mocks.check_permissions.assert_called_once_with(expected_path)

    # ------------------------------------------------------------------ #
    # Reporting: logging
    # ------------------------------------------------------------------ #
    def test_check_products_logs_header_then_warnings_then_errors_in_order(
            self, mocker, caplog, _text_kernel) -> None:
        # Verify the logging side of reporting end to end for a single product:
        # header at WARNING, then each warning at WARNING, then each error at
        # ERROR, then the empty ERROR line preceding the NPBError raise.
        kernel_list, _ = _text_kernel
        self.patch_checks(mocker, check_eol='Wrong EOL',
                          check_badchar=['bad char'])

        with caplog.at_level(logging.INFO):
            with pytest.raises(NPBError):
                kernel_list.check_products()

        expected = [
            (logging.WARNING, '-- maven_test.tsc'),
            (logging.WARNING, '     bad char'),
            (logging.ERROR, '     Wrong EOL'),
            (logging.ERROR, '')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_check_products_logs_success_when_clean(
            self, mocker, caplog, _text_kernel) -> None:
        # A clean product produces neither warnings nor errors, so the success
        # branch logs the message at INFO followed by an empty INFO line, and
        # no per-product header is emitted.
        kernel_list, _ = _text_kernel
        self.patch_checks(mocker)

        with caplog.at_level(logging.INFO):
            kernel_list.check_products()

        expected = [(logging.INFO, _CHECK_SUCCESS_MESSAGE),
                    (logging.INFO, '')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_check_products_multiple_products_report_independently(
            self, mocker, caplog, tmp_path) -> None:
        # With several products, the per-product accumulation must stay
        # isolated: a clean kernel emits nothing, a warning-only kernel emits
        # a header plus its warning, and an error kernel raises RuntimeError.
        # This guards against state leaking between products in the loop.
        clean = 'maven_clean.tsc'
        warned = 'maven_warned.tsc'
        failed = 'maven_failed.tsc'
        for name in (clean, warned, failed):
            self.write_kernel(tmp_path, name)

        warned_path = str(tmp_path / 'kernels' / warned)
        failed_path = str(tmp_path / 'kernels' / failed)

        mocks = self.patch_checks(mocker)
        # 'side_effect' discriminates by path so state cannot bleed between
        # products: only the warned path gets a badchar result, only the failed
        # path gets an EOL error.
        mocks.check_badchar.side_effect = (
            lambda path: ['bad char'] if path == warned_path else [])
        mocks.check_eol.side_effect = (
            lambda path, eol: 'Wrong EOL' if path == failed_path else None)

        kernel_list = self.make_kernel_list(
            tmp_path, kernels=[clean, warned, failed])

        with caplog.at_level(logging.INFO):
            with pytest.raises(NPBError, match=_CHECK_FATAL_MESSAGE):
                kernel_list.check_products()

        expected = [
            (logging.WARNING, f'-- {warned}'),
            (logging.WARNING, '     bad char'),
            (logging.WARNING, f'-- {failed}'),
            (logging.ERROR, '     Wrong EOL'),
            (logging.ERROR, '')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    # ------------------------------------------------------------------ #
    # Reporting: standard output
    # ------------------------------------------------------------------ #
    def test_check_products_stdout_prints_warnings_when_interactive(
            self, mocker, capsys, tmp_path) -> None:
        # When neither 'silent' nor 'verbose' is set, the standard-output
        # block is produced. A warning-only product is used so no RuntimeError
        # is raised.
        self.patch_checks(mocker, check_badchar=['bad char'])
        product = 'maven_test.tsc'
        self.write_kernel(tmp_path, product)
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product],
                                            silent=False, verbose=False)

        kernel_list.check_products()

        captured = capsys.readouterr().out
        assert f'   * {product}' in captured
        assert '     bad char' in captured

    @pytest.mark.parametrize('silent, verbose', [
        (True, False), (False, True)])
    def test_check_products_stdout_suppressed_when_not_interactive(
            self, mocker, capsys, tmp_path, silent, verbose) -> None:
        # When either 'silent' or 'verbose' is set, nothing is printed to
        # standard output. A warning-only product is used so no RuntimeError
        # is raised. Absence is asserted on the concrete lines to avoid
        # accidental matches on the product name.
        self.patch_checks(mocker, check_badchar=['bad char'])
        product = 'maven_test.tsc'
        self.write_kernel(tmp_path, product)
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product],
                                            silent=silent, verbose=verbose)

        kernel_list.check_products()

        captured = capsys.readouterr().out
        assert f'   * {product}' not in captured
        assert '     bad char' not in captured

    def test_check_products_stdout_reports_errors_and_failure_line(
            self, mocker, caplog, tmp_path) -> None:
        # On an interactive run with errors, the method prints the product,
        # its error lines and the "require work" line, then raises RuntimeError.
        self.patch_checks(mocker, check_kernel_integrity='Bad arch')
        product = 'maven_test.tsc'
        self.write_kernel(tmp_path, product)
        kernel_list = self.make_kernel_list(tmp_path, kernels=[product],
                                            silent=False, verbose=False)
        with caplog.at_level(logging.INFO):
            with pytest.raises(NPBError, match=_CHECK_FATAL_MESSAGE):
                kernel_list.check_products()

        expected = [
            (logging.WARNING, f'-- {product}'),
            (logging.ERROR, '     Bad arch'),
            (logging.ERROR, '')]

        results = [(r[1], r[2]) for r in caplog.record_tuples]

        assert results == expected

    def test_check_products_success_stdout_printed_when_interactive(
            self, mocker, capsys, _text_kernel) -> None:
        # On an interactive (non-silent, non-verbose) run the success message
        # is printed to standard output.
        kernel_list, _ = _text_kernel
        kernel_list.setup.args.silent = False
        self.patch_checks(mocker)

        kernel_list.check_products()

        assert capsys.readouterr().out == _CHECK_SUCCESS_MESSAGE + '\n'

    def test_check_products_success_stdout_suppressed_when_silent(
            self, mocker, capsys, _text_kernel) -> None:
        # In silent mode the success message is only logged; stdout is empty.
        kernel_list, _ = _text_kernel
        # The fixture already builds the instance with silent=True.
        self.patch_checks(mocker)

        kernel_list.check_products()

        assert capsys.readouterr().out == ''


# ---------------------------------------------------------------------------
# Tests of the helpers moved from utils/files.py into KernelList
# ---------------------------------------------------------------------------

class TestKernelListCheckBadchar:
    """Tests for the ``_check_badchar`` method.
    """

    @pytest.mark.parametrize("contents, expected", [
        ("the OSIRIS-REx spacecraft", []),
        ("where\nVersion", []),
        ("Mission © Bennu", ["NON-ASCII character(s) in line 1:", "Mission © Bennu", "        ^      "]),
        ("INS-155101_FOV_REF_ANGLE”=", ["NON-ASCII character(s) in line 1:", "INS-155101_FOV_REF_ANGLE”=",
         "                        ^ "]),
        ("π = 3.14 & Σ = sum", ["NON-ASCII character(s) in line 1:", "π = 3.14 & Σ = sum",
         "^          ^      "]),
        ("Line 1: Mission\nLine 2: Ma”rs\nLine 3: and bye”nd", ["NON-ASCII character(s) in line 2:", "Line 2: Ma”rs",
         "          ^  ", "NON-ASCII character(s) in line 3:", "Line 3: and bye”nd", "               ^  "]),
        ("", []),
    ])
    def test_check_badchar(self, tmp_path, contents, expected):
        """"Test _check_badchar method using pytest."""
        test_file = tmp_path / "test_chars.txt"
        test_file.write_text(contents, encoding="utf-8")

        errors = KernelList._check_badchar(str(test_file))

        assert errors == expected


class TestKernelListCheckBinaryEndianness:
    """Tests for the ``_check_binary_endianness`` method."""

    @pytest.mark.parametrize("kernel, endianness, expected_error", [
        # Tests for "required little endian kernels."
        (Path('ck', 'insight_ida_enc_200829_201220_v1.bc'), 'little', None),
        (Path('ck', 'mro_sc_psp_210706_210712.big.bc'), 'little',
         "The kernel cannot be loaded because of its endianness. Use NAIF's utility BINGO to convert the file."),
        (Path('dsk', 'DEIMOS_K005_THO_V01.BDS'), 'little', None),
        (Path('dsk', 'deimos_k005_tho_v01.big.bds'), 'little',
         "The kernel cannot be loaded because of its endianness. Use NAIF's utility BINGO to convert the file."),
        (Path('pck', 'lunar_de403s_pa_v0.bpc'), 'little', None),
        (Path('pck', 'lunar_de403s_pa_v0.big.bpc'), 'little',
         "The kernel cannot be loaded because of its endianness. Use NAIF's utility BINGO to convert the file."),
        (Path('spk', 'm2020_cruise_od138_v1.bsp'), 'little', None),
        (Path('spk', 'mro_psp60.big.bsp'), 'little',
         "The kernel cannot be loaded because of its endianness. Use NAIF's utility BINGO to convert the file."),
        (Path('ek', 'lroevnt_2010193_2010200_v01.bes'), 'little',
         "The kernel cannot be loaded because of its endianness. Use NAIF's utility BINGO to convert the file."),
        (Path('ek', 'eros_n2000129x_v01_ltl.bpe'), 'little', None),
        (Path('ek', 'eros_n2000129x_v01.bpe'), 'little',
         "The kernel cannot be loaded because of its endianness. Use NAIF's utility BINGO to convert the file."),
        (Path('ek', 'S99_CIMSSSUPa.bep'), 'little',
         "The kernel cannot be loaded because of its endianness. Use NAIF's utility BINGO to convert the file."),
        (Path('ek', '11A.bdb'), 'little',
         "The kernel cannot be loaded because of its endianness. Use NAIF's utility BINGO to convert the file."),
        # Tests for "required big endian kernels."
        (Path('ck', 'insight_ida_enc_200829_201220_v1.bc'), 'big',
         "The kernel cannot be loaded because of its endianness. Use NAIF's utility BINGO to convert the file."),
        (Path('ck', 'mro_sc_psp_210706_210712.big.bc'), 'big', None),
        (Path('dsk', 'DEIMOS_K005_THO_V01.BDS'), 'big',
         "The kernel cannot be loaded because of its endianness. Use NAIF's utility BINGO to convert the file."),
        (Path('dsk', 'deimos_k005_tho_v01.big.bds'), 'big', None),
        (Path('pck', 'lunar_de403s_pa_v0.bpc'), 'big',
         "The kernel cannot be loaded because of its endianness. Use NAIF's utility BINGO to convert the file."),
        (Path('pck', 'lunar_de403s_pa_v0.big.bpc'), 'big', None),
        (Path('spk', 'm2020_cruise_od138_v1.bsp'), 'big',
         "The kernel cannot be loaded because of its endianness. Use NAIF's utility BINGO to convert the file."),
        (Path('spk', 'mro_psp60.big.bsp'), 'big', None),
        (Path('ek', 'lroevnt_2010193_2010200_v01.bes'), 'big', None),
        (Path('ek', 'eros_n2000129x_v01_ltl.bpe'), 'big',
         "The kernel cannot be loaded because of its endianness. Use NAIF's utility BINGO to convert the file."),
        (Path('ek', 'eros_n2000129x_v01.bpe'), 'big', None),
        (Path('ek', 'S99_CIMSSSUPa.bep'), 'big', None),
        (Path('ek', '11A.bdb'), 'big', None),
        # Tests for "invalid SPICE kernel architecture."
        (Path('ck', 'insight_ida_enc_200829_201220_v1.xc'), 'little',
         'The binary kernel does not have a DAF or DAS architecture.'),
        (Path('pck', 'pck00010.tpc'), 'little',
         'The binary kernel does not have a DAF or DAS architecture.'),
        (Path('ek', 'm01_mmdmt_ext10.ten'), 'little',
         'The binary kernel does not have a DAF or DAS architecture.'),
        (Path('ck', 'insight_ida_enc_200829_201220_v1.xc'), 'big',
         'The binary kernel does not have a DAF or DAS architecture.'),
        (Path('pck', 'pck00010.tpc'), 'big',
         'The binary kernel does not have a DAF or DAS architecture.'),
        (Path('ek', 'm01_mmdmt_ext10.ten'), 'big',
         'The binary kernel does not have a DAF or DAS architecture.')
    ])
    def test_check_binary_endianness(self, kernel, endianness, expected_error) -> None:
        """Test checking binary file format."""
        error = KernelList._check_binary_endianness(str(KERNELS / kernel), endianness=endianness)
        assert error == expected_error


class TestKernelListCheckConsecutive:
    """Tests for the ``_check_consecutive`` method."""

    @pytest.mark.parametrize("lst, cc_bool", [
        ([1, 2, 3, 4, 5], True),
        ([1, 2, 3, 4, 5, 5, 5], False),
        ([1, 2, 3, 4, 7, 5], False),
        ([19], False),
        ([1, 19], False),
        ([1, 2], True),
    ])
    def test_check_consecutive(self, lst, cc_bool):
        """Test _check_consecutive method with pytest."""
        # Note - the function does not work if the list is empty, contains
        # no integer values or if the numbers within the list are negative.
        assert KernelList._check_consecutive(list(lst)) is cc_bool


class TestKernelListCheckKernelIntegrity:
    """Tests for the ``_check_kernel_integrity`` method."""

    def test_check_kernel_integrity_binary_kernel(self, tmp_path):
        """Test binary kernel integrity."""

        src_kernel = str(KERNELS / "ck" / "insight_ida_enc_200829_201220_v1.bc")

        # Subcase 1: Correct binary kernel architecture
        error = KernelList._check_kernel_integrity(src_kernel)
        assert not error

        # Subcase 2: Incorrect kernel type (wrong extension)
        wrong_ext = tmp_path / "insight_ida_enc_200829_201220_v1.bsp"
        shutil.copy(src_kernel, wrong_ext)
        error = KernelList._check_kernel_integrity(str(wrong_ext))
        assert error

        # Subcase 3: Incorrect file name → should raise ValueError
        bad_name = str(KERNELS / "ck" / "insight_ida_enc_200829_201220_v1.xc")

        expected_message = (
            "Unsupported kernel extension 'XC' for kernel "
            "insight_ida_enc_200829_201220_v1.xc: not present in the SPICE "
            "kernel type map.")

        with pytest.raises(ValueError, match=expected_message):
            KernelList._check_kernel_integrity(bad_name)

        # Subcase 4: Incorrect architecture (copy bad file into .bc)
        bad_arch_copy = tmp_path / "insight_ida_enc_200829_201220_v1.bc"
        shutil.copy(bad_name, bad_arch_copy)
        error = KernelList._check_kernel_integrity(str(bad_arch_copy))
        assert error

    def test_check_kernel_integrity_text_kernel(self, tmp_path):
        """Test text kernel integrity."""

        kernel_path = tmp_path / "test.tf"

        # Subcase 1: Correct text kernel architecture
        kernel_path.write_text("KPL/FK\n")
        error = KernelList._check_kernel_integrity(str(kernel_path))
        assert not error

        # Subcase 2: Non-existing kernel architecture
        kernel_path.write_text("KPLO/FK\n")
        error = KernelList._check_kernel_integrity(str(kernel_path))
        assert error

        # Subcase 3: Incorrect text kernel architecture
        kernel_path.write_text("DAF/FK\n")
        error = KernelList._check_kernel_integrity(str(kernel_path))
        assert error

        # Subcase 4: Mismatch text kernel type (extension vs content)
        ti_path = tmp_path / "test.ti"
        ti_path.write_text("KPL/FK\n")
        error = KernelList._check_kernel_integrity(str(kernel_path))
        assert error

        # Subcase 5: Non-existing text kernel type
        kernel_path.write_text("KPL/SLC\n")
        error = KernelList._check_kernel_integrity(str(kernel_path))
        assert error

        # subcase 6: Text event kernel missing both markers should fail.
        ten_file = tmp_path / "missing_markers.ten"
        ten_file.write_text("This is just plain text with no event kernel markers\n")

        error = KernelList._check_kernel_integrity(str(ten_file))
        assert error != ""
        assert "does not contain required" in error
        assert "\\header" in error
        assert "\\text" in error

        # subcase 6a: Text event kernel missing \\header marker should fail.
        ten_file = tmp_path / "missing_header.ten"
        ten_file.write_text("\\text\nSome event data\n")

        error = KernelList._check_kernel_integrity(str(ten_file))
        assert error != ""
        assert "does not contain required" in error

        # subcase 6b: Text event kernel missing \\text marker should fail.
        ten_file = tmp_path / "missing_text.ten"
        ten_file.write_text("\\header\nSome header data\n")

        error = KernelList._check_kernel_integrity(str(ten_file))
        assert error != ""
        assert "does not contain required" in error

    def test_check_kernel_integrity_text_event_kernel(self, tmp_path, monkeypatch):
        """Comprehensive test ensuring all exceptions are exercised for text EKs (.ten)."""
        ten_file = tmp_path / "coverage.ten"

        # Test 1: Normal operation (no exception)
        ten_file.write_text("\\header\n\\text\n")
        error = KernelList._check_kernel_integrity(str(ten_file))
        assert error == ""  # Success path

        # Test 2: UnicodeDecodeError path
        with open(ten_file, 'wb') as f:
            f.write(b"\xff\xfe")
        error = KernelList._check_kernel_integrity(str(ten_file))
        assert "encoding error" in error  # UnicodeDecodeError path


class TestKernelListCheckPermissions:
    """Tests for the ``_check_permissions`` method.
    """

    @pytest.mark.parametrize("path", [
        (Path(KERNELS/'ck'/'insight_ida_enc_200829_201220_v1.bc')),
        (Path(KERNELS/'dsk'/'DEIMOS_K005_THO_V01.BDS')),
    ])
    def test_check_permissions(self, path):
        """Test _check_permissions method using pytest."""
        KernelList._check_permissions(str(path))

    def test_check_permissions_unreadable_raises(self, monkeypatch, tmp_path):
        """A file the account cannot read raises an NPBError with the path,
        caused by the PermissionError.
        """
        def raise_permission_error(*_, **__):
            raise PermissionError()

        fake_file = tmp_path / "file.txt"
        fake_file.write_text("Secret")

        monkeypatch.setattr(Path, "open", raise_permission_error)

        expected = (
            f"File {fake_file} is not readable by the account that runs NPB. "
            "Update permissions."
        )

        with pytest.raises(NPBError, match=re.escape(expected)) as excinfo:
            KernelList._check_permissions(str(fake_file))

        assert isinstance(excinfo.value.__cause__, PermissionError)


class TestKernelListFillTemplate:
    """Tests for the ``_fill_template`` method.
    """

    @pytest.mark.parametrize("contents, dct, expected", [
        ("$MISSION_NAME is a mission to $TARGET!",
         {"MISSION_NAME": "Mars2020", "TARGET": "Mars"},
         "Mars2020 is a mission to Mars!\n"),
        ("<Time_Coordinates>\n"
         "<start_date_time>$START_TIME</start_date_time>\n"
         "<stop_date_time>$STOP_TIME</stop_date_time>\n"
         "</Time_Coordinates>",
         {"START_TIME": "2021-10-16T10:32:00Z", "STOP_TIME": "2025-05-05T00:29:39Z"},
         "<Time_Coordinates>\n"
         "<start_date_time>2021-10-16T10:32:00Z</start_date_time>\n"
         "<stop_date_time>2025-05-05T00:29:39Z</stop_date_time>\n"
         "</Time_Coordinates>\n"),
        ("My cats like to $WHAT",
         {"WHAT": "purrrr"},
         "My cats like to purrrr\n"),
        ("<title>$PDS4_MISSION_NAME SPICE Kernel Collection</title>",
         {"PDS4_MISSION_NAME": "Lucy"},
         "<title>Lucy SPICE Kernel Collection</title>\n")
    ])
    def test_fill_template(self, tmp_path, contents, dct, expected):
        """Test _fill_template method using pytest."""
        template_file = tmp_path / "template.txt"
        template_file.write_text(contents)
        product_file = tmp_path / "output.txt"

        kernel_list = KernelList.__new__(KernelList)
        kernel_list.template = str(template_file)

        kernel_list._fill_template(str(product_file), dct)

        result = product_file.read_text()
        assert result == expected
