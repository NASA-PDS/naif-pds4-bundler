"""Tests for pds.naif_pds4_bundler.pipeline.npb.run_pipeline.

Strategy
--------
``run_pipeline`` is a pure orchestrator: it constructs objects, calls methods on
them, and branches on a handful of flags.  Every external collaborator is
therefore replaced by a ``MagicMock`` so that tests focus exclusively on the
orchestration logic — not on the internals of Setup, Bundle, etc.

All patches target the names as imported *inside* the ``npb`` module
(``pds.naif_pds4_bundler.pipeline.npb.<Name>``).

Phase → Test class mapping
--------------------------
  1  Initialization                      TestPhase1Initialization
  2  Clear mode                          TestPhase2ClearMode
  3  Release Plan                        TestPhase3ReleasePlan
  4  Kernel List                         TestPhase4KernelList
  5  Product checks                      TestPhase5ProductChecks
  6  Staging: Bundle + Collections       TestPhase6StagingBundleAndCollections
  7  Labels-only mode                    TestPhase7LabelsOnlyMode
  8  Collection metadata (PDS4)          TestPhase8CollectionMetadata
  9  PDS4 document + misc + checksum     TestPhase9PDS4DocumentMiscChecksum
 10  PDS3 path                           TestPhase10PDS3Path
 11  Staging recap + copy                TestPhase11StagingRecapAndCopy
 12  Final validation                    TestPhase12FinalValidation
 13  NPBError -> handle_npb_error routing TestNPBErrorHandling
"""
from contextlib import ExitStack
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Callable
from unittest.mock import ANY, DEFAULT, MagicMock, call, patch

import pytest

from pds.naif_pds4_bundler.pipeline.npb import _write_label, run_pipeline
from pds.naif_pds4_bundler.classes.exceptions import NPBError, NPBInternalError
from pds.naif_pds4_bundler.classes.run_state import RunState
from pds.naif_pds4_bundler.utils import files
from pds.naif_pds4_bundler.utils.types.datatypes import PipelineArgs

# Imported to create specified mocks that pass isinstance checks in Phase 12.
from pds.naif_pds4_bundler.classes.product.product_metakernel import MetaKernelProduct
from pds.naif_pds4_bundler.classes.product.product_spiceds import SpicedsProduct

class _StubChecksum:
    # Standalone test double for ChecksumProduct (lines 443-444 coverage).
    # No inheritance is needed: when the module-level name ``ChecksumProduct``
    # is patched to this class, the isinstance check in npb.py evaluates
    # against _StubChecksum directly, so any instance created via the patched
    # name passes automatically.
    def __init__(self, _setup=None, _run_state=None, _collection=None, **_kw):
        self.new_product = True

        # This stub's own generate() below is a no-op, so it never needed a
        # .name before. Now npb.py logs and reads release_checksum.name /
        # checksum.name itself, right after calling generate() -- without this
        # attribute, tests that swap in this stub would crash the pipeline with
        # an AttributeError.
        self.name = "checksum.tab"

    def set_coverage(self): pass  # no-op: test only observes new_product flag
    def generate(self, history=None): pass  # no-op: output generation not under test
    def read_current_product(self, **_kw): pass  # no-op: reading existing products not under test

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_MODULE = 'pds.naif_pds4_bundler.pipeline.npb'

_PATCH_TARGETS = [
    'Setup',
    'Log',
    'RunState',
    'Bundle',
    'SpiceKernelsCollection',
    'MiscellaneousCollection',
    'KernelList',
    'ReleasePlan',
    'MetaKernelProduct',
    'SpiceKernelProduct',
    'OrbnumFileProduct',
    'InventoryPDS3Product',
    'InventoryPDS4Product',
    'ChecksumProduct',
    'SpicedsProduct',
    'DocumentCollection',
    'ReadmeProduct',
    'BundlePDS4Label',
    'ChecksumPDS3Label',
    'ChecksumPDS4Label',
    'DocumentPDS4Label',
    'InventoryPDS3Label',
    'InventoryPDS4Label',
    'MetaKernelPDS4Label',
    'OrbnumFilePDS4Label',
    'SpiceKernelPDS3Label',
    'SpiceKernelPDS4Label',
    'clear_run',
    'finish_execution',
    'log_step',
    'isdir',
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _args(**overrides) -> PipelineArgs:
    """Build a minimal valid PipelineArgs, applying any overrides."""
    defaults = {
        'config': 'dummy.xml',
        'silent': True,
        'verbose': False,
        'debug': True,
        'log': False,
        'plan': None,
        'kerlist': None,
        'faucet': '',
        'clear': None,
        'checksum': False,
        'diff': None,
    }
    defaults.update(overrides)
    return PipelineArgs(**defaults)


# Where the mocked release plan says it writes the plan.
PLAN_PATH = Path('/work/maven_release_01.plan')


def _configure_pds4_defaults(m: SimpleNamespace) -> None:
    """Set mock defaults that let a full PDS4 run complete without errors."""
    setup = m.Setup.return_value
    setup.pds_version = '4'
    setup.increment = False
    setup.mission_acronym = 'maven'
    setup.bundle_directory = '/fake/bundle'

    release_plan = m.ReleasePlan.return_value
    release_plan.kernel_list = []
    release_plan.write_plan.return_value = True
    release_plan.plan_path = PLAN_PATH

    k_list = m.KernelList.return_value
    k_list.kernel_list = []

    skc = m.SpiceKernelsCollection.return_value
    skc.updated = False
    skc.product = []
    skc.name = 'spice_kernels'
    skc.determine_meta_kernels.return_value = {}

    misc = m.MiscellaneousCollection.return_value
    misc.product = []
    misc.kind = 'miscellaneous'
    misc.name = 'miscellaneous'

    m.SpicedsProduct.return_value.generated = False

    bundle = m.Bundle.return_value
    bundle.history = {}

    m.isdir.return_value = True


def _forward(source: MagicMock, target: MagicMock,
             products: list | None = None) -> None:
    """Make ``source`` report each of its calls to ``target`` as well.

    With ``products``, only the calls whose first argument is one of them are
    reported. The mock still returns its own ``return_value``.
    """
    def report(*args, **kwargs):
        if products is None or args[0] in products:
            target(*args, **kwargs)
        return DEFAULT

    source.side_effect = report


def _record_checksum_sequence(mocks: SimpleNamespace, checksums: dict,
                              collections: dict, label: MagicMock) -> MagicMock:
    """Record the calls that build and add the checksums in one ordered list.

    Returns a parent mock whose ``mock_calls`` keeps the order of the
    'generate' and 'set_coverage' calls of the checksums, of the 'add' and
    'set_collection_vid' calls of the collections, and of 'register_product'
    and the label class. Only the calls made with a checksum are kept, so the
    inventories and the readme do not show up.

    :param mocks: Pipeline mocks.
    :param checksums: Checksum mocks, by the name they are recorded under.
    :param collections: Collection mocks, by the name they are recorded under.
    :param label: Label class mock that labels the checksums.
    """
    parent = MagicMock()
    products = list(checksums.values())

    for name, checksum in checksums.items():
        _forward(checksum.generate, getattr(parent, name).generate)
        _forward(checksum.set_coverage, getattr(parent, name).set_coverage)

    for name, collection in collections.items():
        _forward(collection.add, getattr(parent, name).add, products)
        _forward(collection.set_collection_vid,
                 getattr(parent, name).set_collection_vid)

    _forward(mocks.RunState.return_value.register_product,
             parent.register_product, products)
    _forward(label, parent.label, products)

    return parent


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def mocks():
    """Patch every external collaborator of run_pipeline.

    Yields a SimpleNamespace whose attributes are the patch mock objects,
    pre-configured for a complete PDS4 run with an empty kernel list.
    """
    with ExitStack() as stack:
        m = SimpleNamespace(**{
            name: stack.enter_context(patch(f'{_MODULE}.{name}'))
            for name in _PATCH_TARGETS
        })
        _configure_pds4_defaults(m)
        yield m


@pytest.fixture()
def mocks_no_mk():
    """Like ``mocks`` but leaves ``MetaKernelProduct`` unpatched.

    ``isinstance(x, MetaKernelProduct)`` in the final validation loop requires
    ``MetaKernelProduct`` to be the real class, not a MagicMock.  When the real
    class is in place, ``MagicMock(spec=MetaKernelProduct)`` instances pass
    the isinstance check via their ``__class__`` property.  With an empty
    kernel list the meta-kernel construction loop never runs, so the real
    constructor is never called.
    """
    targets = [t for t in _PATCH_TARGETS if t != 'MetaKernelProduct']
    with ExitStack() as stack:
        m = SimpleNamespace(**{
            name: stack.enter_context(patch(f'{_MODULE}.{name}'))
            for name in targets
        })
        # MetaKernelProduct attribute is the real class so tests can use it.
        m.MetaKernelProduct = MetaKernelProduct
        _configure_pds4_defaults(m)
        yield m


class TestWriteLabel:
    """Tests for the _write_label helper."""

    @pytest.fixture
    def written(self):
        product = MagicMock()
        run_state = MagicMock()
        label_cls = MagicMock()
        _write_label(run_state, product, label_cls)
        return SimpleNamespace(product=product, run_state=run_state,
                               label_cls=label_cls)

    def test_label_is_built_from_the_product(self, written):
        written.label_cls.assert_called_once_with(written.product)

    def test_label_is_assigned_to_the_product(self, written):
        assert written.product.label is written.label_cls.return_value

    def test_label_is_written_once(self, written):
        written.label_cls.return_value.write_label.assert_called_once_with()

    def test_returned_path_is_registered(self, written):
        written.run_state.register_label_file.assert_called_once_with(
            written.label_cls.return_value.write_label.return_value)

    @pytest.fixture
    def write(self) -> Callable[..., MagicMock]:
        """Provide a function that runs _write_label with a mock label.

        The function takes the run options, and any other keyword argument
        is passed on to _write_label. It returns the label so tests can look
        at what was done with it.
        """
        def _write(diff: str | None = None, silent: bool = False,
                   verbose: bool = False, **kwargs: bool) -> MagicMock:
            label = MagicMock()
            label.setup.args = SimpleNamespace(diff=diff, silent=silent,
                                               verbose=verbose)
            label.write_label.return_value = "spice_kernels/lsk/naif0012.xml"
            _write_label(MagicMock(), MagicMock(), MagicMock(return_value=label),
                         **kwargs)
            return label

        return _write

    @pytest.mark.parametrize(
        ["silent", "verbose", "expected_out"],
        [
            pytest.param(False, False,
                         "   * Created spice_kernels/lsk/naif0012.xml.\n",
                         id="neither"),
            pytest.param(True, False, "", id="silent"),
            pytest.param(False, True, "", id="verbose"),
            pytest.param(True, True, "", id="silent-and-verbose"),
        ])
    def test_created_label_is_logged_and_printed(
            self, write: Callable[..., MagicMock],
            caplog: pytest.LogCaptureFixture,
            capsys: pytest.CaptureFixture[str], silent: bool, verbose: bool,
            expected_out: str) -> None:
        """The label is always logged as created, and printed as created only
        when the run is neither silent nor verbose."""
        # Write a label on a run with the console options of the case
        with caplog.at_level(logging.INFO):
            write(silent=silent, verbose=verbose)

        # The 'Created' record is there in every case, the printed line isn't
        assert "-- Created spice_kernels/lsk/naif0012.xml" in caplog.messages
        assert capsys.readouterr().out == expected_out

    @pytest.mark.parametrize(
        ["diff", "compared"],
        [
            pytest.param(None, False, id="without-diff"),
            pytest.param("log", True, id="with-diff"),
        ])
    def test_label_is_compared_only_with_diff(
            self, write: Callable[..., MagicMock], diff: str | None,
            compared: bool) -> None:
        """The label is compared with another label only when the run asks
        for diffs."""
        # Write a label with or without '--diff'
        label = write(diff=diff)

        # compare() ran only on the run with '--diff'
        assert label.compare.called is compared

    @pytest.mark.parametrize(
        ["kwargs", "expected_log"],
        [
            pytest.param({},
                         ["-- Created spice_kernels/lsk/naif0012.xml", ""],
                         id="default"),
            pytest.param({"trailing_blank_line": False},
                         ["-- Created spice_kernels/lsk/naif0012.xml"],
                         id="turned-off"),
        ])
    def test_blank_line_is_logged_unless_turned_off(
            self, write: Callable[..., MagicMock],
            caplog: pytest.LogCaptureFixture, kwargs: dict[str, bool],
            expected_log: list[str]) -> None:
        """A blank line is logged after the 'Created' record, unless the
        caller passes 'trailing_blank_line=False'."""
        # Write a label with the default or with the blank line turned off
        with caplog.at_level(logging.INFO):
            write(**kwargs)

        # The blank line, when there is one, comes right after 'Created'
        assert caplog.messages == expected_log

    def test_steps_run_in_order(self) -> None:
        """The label is written, logged as created, compared, followed by the
        blank line and registered, in that order."""
        # Hang the label, the run state and the log of the pipeline module
        # on one mock, so its call list keeps the order across all three
        steps = MagicMock()
        label = steps.label
        label.setup.args = SimpleNamespace(diff="log", silent=True,
                                           verbose=False)
        label.write_label.return_value = "spice_kernels/lsk/naif0012.xml"

        # Write the label of a run that asks for diffs
        with patch("pds.naif_pds4_bundler.pipeline.npb.logging",
                   steps.logging):
            _write_label(steps.run_state, MagicMock(),
                         MagicMock(return_value=label))

        # Every step happened once, in this order
        assert steps.mock_calls == [
            call.label.write_label(),
            call.logging.info("-- Created %s",
                              "spice_kernels/lsk/naif0012.xml"),
            call.label.compare(),
            call.logging.info(""),
            call.run_state.register_label_file(
                "spice_kernels/lsk/naif0012.xml"),
        ]


# ---------------------------------------------------------------------------
# Phase 1 – Initialization
# ---------------------------------------------------------------------------

class TestPhase1Initialization:
    # Phase 1 – Initialization
    # Setup is constructed from the raw PipelineArgs; it validates configuration,
    # locates the config file, and derives all path and metadata attributes used
    # throughout the pipeline. Log is constructed next and started. The pipeline
    # then calls setup.check_configuration() to assert the archive is self-onsistent,
    # and setup.set_release() to determine the current release number.

    def test_setup_constructed_with_args_and_version(self, mocks):
        # Setup receives the raw args object and the package version string.
        from pds.naif_pds4_bundler import __version__
        args = _args()
        run_pipeline(args)
        mocks.Setup.assert_called_once_with(args, __version__)

    def test_log_constructed_with_setup_instance_and_args(self, mocks):
        # Log receives the Setup instance (not the class) and the raw args.
        args = _args()
        run_pipeline(args)
        setup_instance = mocks.Setup.return_value
        mocks.Log.assert_called_once_with(setup_instance, args)

    def test_log_start_called(self, mocks):
        # Logging begins immediately after the Log object is created.
        run_pipeline(_args())
        mocks.Log.return_value.start.assert_called_once()

    def test_check_configuration_called(self, mocks):
        # The configuration is validated before any work starts.
        run_pipeline(_args())
        mocks.Setup.return_value.check_configuration.assert_called_once()

    def test_set_release_called(self, mocks):
        # The archive version is resolved before the release plan is built.
        run_pipeline(_args())
        mocks.Setup.return_value.set_release.assert_called_once()


# ---------------------------------------------------------------------------
# Phase 2 – Clear mode
# ---------------------------------------------------------------------------

class TestPhase2ClearMode:
    # Phase 2 – Clear mode
    # If PipelineArgs.clear is set, the pipeline calls clear_run(setup) to wipe
    # any previous staging output before the current run begins. This is
    # independent of the faucet: clear_run fires even when faucet='clear', so
    # cleanup always precedes the exit check. The 'clear' faucet then calls
    # finish_execution and returns immediately, making clear-only runs a two-step
    # sequence of cleanup → graceful shutdown.

    def test_clear_run_called_when_args_clear_is_set(self, mocks):
        # When args.clear names a file list, clear_run is delegated to runtime.
        args = _args(clear='/some/path.file_list', faucet='checks')
        run_pipeline(args)
        mocks.clear_run.assert_called_once_with(mocks.Setup.return_value)

    def test_clear_run_not_called_when_args_clear_is_none(self, mocks):
        # Without a clear argument the cleanup step is skipped entirely.
        run_pipeline(_args())
        mocks.clear_run.assert_not_called()

    def test_finish_execution_called_when_faucet_is_clear(self, mocks):
        # faucet='clear' stops the pipeline with a clean shutdown.
        run_pipeline(_args(faucet='clear'))
        mocks.finish_execution.assert_called_once_with(
            mocks.Setup.return_value, mocks.RunState.return_value,
            mocks.Log.return_value
        )

    def test_pipeline_stops_after_clear_faucet(self, mocks):
        # No further steps run once the clear faucet fires.
        run_pipeline(_args(faucet='clear'))
        mocks.ReleasePlan.assert_not_called()

    def test_clear_run_and_faucet_exit_are_independent(self, mocks):
        # args.clear triggers cleanup regardless of which faucet stops the pipeline later.
        args = _args(clear='/some/path.file_list', faucet='checks')
        run_pipeline(args)
        mocks.clear_run.assert_called_once()
        # execution continues past the 'clear' faucet gate
        mocks.ReleasePlan.assert_called_once()


# ---------------------------------------------------------------------------
# Phase 3 – Release Plan
# ---------------------------------------------------------------------------

class TestPhase3ReleasePlan:
    # Phase 3 – Release plan
    # ReleasePlan is constructed with setup and immediately asked to compute the
    # set of kernels that belong to this release. When PipelineArgs.kerlist is
    # absent the pipeline calls release_plan.write_plan() to derive and persist
    # the plan from scratch; when kerlist is provided it calls
    # release_plan.read_plan(kerlist) to load a pre-computed plan instead.
    # The 'plan' faucet causes an early finish_execution and return after this
    # step, allowing the pipeline to be stopped after plan generation for review.

    def test_release_plan_constructed_with_setup(self, mocks):
        # ReleasePlan is always created with the shared setup object.
        run_pipeline(_args())
        mocks.ReleasePlan.assert_called_once_with(mocks.Setup.return_value)

    def test_write_plan_called_when_no_kerlist_and_no_plan_file(self, mocks):
        # With no plan or kerlist input, a plan is generated from the kernels' directory.
        run_pipeline(_args(plan=None, kerlist=None))
        mocks.ReleasePlan.return_value.write_plan.assert_called_once()

    def test_read_plan_called_when_plan_file_provided(self, mocks):
        # A .plan path in args is read rather than generated.
        plan_path = 'mission_release_01.plan'
        run_pipeline(_args(plan=plan_path))
        mocks.ReleasePlan.return_value.read_plan.assert_called_once_with(
            Path(plan_path)
        )

    def test_write_plan_not_called_when_plan_file_provided(self, mocks):
        # A .plan path suppresses auto-generation.
        run_pipeline(_args(plan='mission_release_01.plan'))
        mocks.ReleasePlan.return_value.write_plan.assert_not_called()

    def test_write_plan_not_called_when_kerlist_provided(self, mocks):
        # A kerlist bypasses the release plan step entirely.
        run_pipeline(_args(kerlist='mission_release_01.kernel_list'))
        mocks.ReleasePlan.return_value.write_plan.assert_not_called()

    def test_early_return_when_labels_faucet_and_write_plan_returns_falsy(self, mocks):
        # In labels mode with no products found, the pipeline returns before building a kernel list.
        mocks.ReleasePlan.return_value.write_plan.return_value = False
        run_pipeline(_args(faucet='labels'))
        # No KernelList should be constructed if we returned early
        mocks.KernelList.assert_not_called()

    @pytest.mark.parametrize(
        'written, arg_overrides, expected_files', [
            pytest.param(
                True, {}, [PLAN_PATH], id='plan_generated'),
            pytest.param(
                False, {}, [], id='empty_plan_run_continues'),
            pytest.param(
                False, {'faucet': 'labels'}, [],
                id='empty_plan_labels_faucet_returns'),
            pytest.param(
                True, {'plan': 'maven_release_01.plan'}, [],
                id='plan_provided'),
            pytest.param(
                True, {'kerlist': 'maven_release_01.kernel_list'}, [],
                id='kernel_list_provided'),
        ])
    def test_plan_registered_only_when_generated_with_kernels(
            self, mocks, written, arg_overrides, expected_files):
        """The plan file is added to the list of generated files, as the
        string of its path, only when 'write_plan' generates a plan with
        kernels. An empty plan, a plan read from a file or a kernel list
        add nothing.
        """
        # The plan path is always set, so only what 'write_plan' reports
        # decides whether the plan is registered.
        mocks.ReleasePlan.return_value.write_plan.return_value = written

        run_pipeline(_args(**arg_overrides))

        # The mocked products and labels never call 'add_file', so any call
        # to it comes from the plan. The path is registered as a string, in
        # the separator style of the platform.
        assert mocks.RunState.return_value.add_file.call_args_list == [
            call(str(path)) for path in expected_files]

    def test_plan_registered_before_the_products(self, mocks):
        """The plan file is the first entry of the list of generated files,
        ahead of the first product registered.
        """
        # One kernel, so a product gets registered after the plan.
        release_plan = mocks.ReleasePlan.return_value
        release_plan.kernel_list = ['maven_2024.bsp']

        run_pipeline(_args())

        # Keep only the calls that add entries to the list, in the order
        # the run state received them.
        added = [name for name, _, _ in
                 mocks.RunState.return_value.mock_calls
                 if name in ('add_file', 'register_product')]
        assert added[:2] == ['add_file', 'register_product']

    def test_finish_execution_called_when_faucet_is_plan(self, mocks):
        # faucet='plan' stops the pipeline with a clean shutdown after the plan step.
        run_pipeline(_args(faucet='plan'))
        mocks.finish_execution.assert_called_once_with(
            mocks.Setup.return_value, mocks.RunState.return_value,
            mocks.Log.return_value
        )

    def test_pipeline_stops_after_plan_faucet(self, mocks):
        # No further steps run once the plan faucet fires.
        run_pipeline(_args(faucet='plan'))
        mocks.KernelList.assert_not_called()


# ---------------------------------------------------------------------------
# Phase 4 – Kernel List
# ---------------------------------------------------------------------------

class TestPhase4KernelList:
    # Phase 4 – Kernel list
    # KernelList is constructed with setup, then its kernel_list attribute is
    # populated from release_plan.kernel_list (the pipeline assigns the reference
    # directly, so anything set on the KernelList mock before this point is
    # overwritten). When PipelineArgs.kerlist is absent the pipeline calls
    # k_list.write_list(); when kerlist is provided it calls k_list.read_list().
    # The 'list' faucet triggers finish_execution and an early return, enabling
    # the pipeline to stop after the kernel list is produced for inspection.

    def test_kernel_list_constructed_with_setup(self, mocks):
        # KernelList is always created with the shared setup object.
        run_pipeline(_args())
        mocks.KernelList.assert_called_once_with(mocks.Setup.return_value)

    def test_kernel_list_loaded_from_release_plan(self, mocks):
        # The kernel list is taken directly from the release plan output.
        sentinel = ['maven_2024.bc']
        mocks.ReleasePlan.return_value.kernel_list = sentinel
        run_pipeline(_args())
        assert mocks.KernelList.return_value.kernel_list is sentinel

    def test_write_list_called_when_no_kerlist(self, mocks):
        # Without a kerlist argument, the list is written from the release plan.
        run_pipeline(_args(kerlist=None))
        mocks.KernelList.return_value.write_list.assert_called_once()

    def test_read_list_called_when_kerlist_provided(self, mocks):
        # A kerlist path is read rather than generated.
        kerlist_path = 'mission_release_01.kernel_list'
        run_pipeline(_args(kerlist=kerlist_path))
        mocks.KernelList.return_value.read_list.assert_called_once_with(kerlist_path)

    def test_write_list_not_called_when_kerlist_provided(self, mocks):
        # A kerlist suppresses the write step.
        run_pipeline(_args(kerlist='mission_release_01.kernel_list'))
        mocks.KernelList.return_value.write_list.assert_not_called()

    def test_finish_execution_called_when_faucet_is_list(self, mocks):
        # faucet='list' stops the pipeline with a clean shutdown after the list step.
        run_pipeline(_args(faucet='list'))
        mocks.finish_execution.assert_called_once_with(
            mocks.Setup.return_value, mocks.RunState.return_value,
            mocks.Log.return_value
        )

    def test_pipeline_stops_after_list_faucet(self, mocks):
        # No further steps run once the list faucet fires.
        run_pipeline(_args(faucet='list'))
        mocks.Bundle.assert_not_called()


# ---------------------------------------------------------------------------
# Phase 5 – Product checks
# ---------------------------------------------------------------------------

class TestPhase5ProductChecks:
    # Phase 5 – Product checks
    # k_list.check_products() is called to validate that every kernel referenced
    # in the kernel list is physically present on disk and passes format checks.
    # This is the last gate before any archive products are written, so a failure
    # here aborts the run before any staging output is produced. The 'checks'
    # faucet stops the pipeline cleanly after this validation, allowing the check
    # to be run without generating any output products.

    def test_check_products_called(self, mocks):
        # All products in the kernel list are validated before staging begins.
        run_pipeline(_args())
        mocks.KernelList.return_value.check_products.assert_called_once()

    def test_finish_execution_called_when_faucet_is_checks(self, mocks):
        # faucet='checks' stops the pipeline with a clean shutdown after product validation.
        run_pipeline(_args(faucet='checks'))
        mocks.finish_execution.assert_called_once_with(
            mocks.Setup.return_value, mocks.RunState.return_value,
            mocks.Log.return_value
        )

    def test_pipeline_stops_after_checks_faucet(self, mocks):
        # No further steps run once the checks faucet fires.
        run_pipeline(_args(faucet='checks'))
        mocks.Bundle.assert_not_called()


# ---------------------------------------------------------------------------
# Phase 6 – Staging: Bundle + Collections
# ---------------------------------------------------------------------------

class TestPhase6StagingBundleAndCollections:
    # Phase 6 – Staging, bundle, and collection initialization
    # Bundle is constructed with setup, then load_kernels() furnishes the SPICE
    # toolkit with the archive's kernels. SpiceKernelsCollection and
    # MiscellaneousCollection are both constructed with setup and the bundle.
    # The pipeline then iterates over k_list.kernel_list and dispatches each
    # entry to the correct product class: .bc/.bsp extensions → SpiceKernelProduct,
    # .orb/.nrb extensions → OrbnumFileProduct, .tm (meta-kernel) entries are
    # skipped here because they are handled separately. After the loop,
    # release_plan.determine_meta_kernels() is called and each resulting MK is
    # wrapped in a MetaKernelProduct, which is added to SpiceKernelsCollection
    # for PDS4 or to MiscellaneousCollection for PDS3.

    def test_bundle_constructed_with_setup(self, mocks):
        # Bundle is always created with the shared setup object.
        run_pipeline(_args())
        mocks.Bundle.assert_called_once_with(mocks.Setup.return_value)

    def test_load_kernels_called(self, mocks):
        # LSK, PCK, FK and SCLK kernels are loaded before any product is processed.
        run_pipeline(_args())
        mocks.Setup.return_value.load_kernels.assert_called_once()

    def test_setup_frozen_right_after_loading_kernels(self, mocks):
        # The Setup is frozen once the kernels are loaded, and not before,
        # since load_kernels still writes to it.
        run_pipeline(_args())

        setup = mocks.Setup.return_value
        setup.freeze.assert_called_once()

        # Of everything called on setup, keep only these two, in call order.
        calls = [call[0] for call in setup.mock_calls
                 if call[0] in ('load_kernels', 'freeze')]
        assert calls == ['load_kernels', 'freeze']

    def test_spice_kernels_collection_constructed(self, mocks):
        # SpiceKernelsCollection receives setup, bundle, and the kernel list.
        run_pipeline(_args())
        setup = mocks.Setup.return_value
        bundle = mocks.Bundle.return_value
        k_list = mocks.KernelList.return_value
        mocks.SpiceKernelsCollection.assert_called_once_with(setup, bundle, k_list)

    def test_miscellaneous_collection_constructed(self, mocks):
        # MiscellaneousCollection receives setup, bundle, and the kernel list.
        run_pipeline(_args())
        setup = mocks.Setup.return_value
        bundle = mocks.Bundle.return_value
        k_list = mocks.KernelList.return_value
        mocks.MiscellaneousCollection.assert_called_once_with(setup, bundle, k_list)

    def test_spice_kernel_product_dispatched_for_bc_kernel(self, mocks):
        # .bc files are dispatched to SpiceKernelProduct and added to the SPICE collection.
        # The pipeline assigns k_list.kernel_list = release_plan.kernel_list,
        # so the kernel list must be set on the ReleasePlan mock.
        mocks.ReleasePlan.return_value.kernel_list = ['maven_2024.bc']
        run_pipeline(_args())
        mocks.SpiceKernelProduct.assert_called_once()
        mocks.SpiceKernelsCollection.return_value.add.assert_called()

    def test_spice_kernel_product_dispatched_for_bsp_kernel(self, mocks):
        # .bsp files are dispatched to SpiceKernelProduct.
        mocks.ReleasePlan.return_value.kernel_list = ['maven_2024.bsp']
        run_pipeline(_args())
        mocks.SpiceKernelProduct.assert_called_once()

    def test_kernel_product_labeled_with_pds4_label(self, mocks):
        """A PDS4 kernel gets a PDS4 label, written with the default blank
        line after it."""
        # One kernel in the list, so exactly one product is dispatched and
        # exactly one label call to check for. The spy lets the real helper
        # run while it records how it was called.
        mocks.ReleasePlan.return_value.kernel_list = ['maven_2024.bsp']
        with patch('pds.naif_pds4_bundler.pipeline.npb._write_label',
                   wraps=_write_label) as write_label_spy:
            run_pipeline(_args())
        kernel_product = mocks.SpiceKernelProduct.return_value

        # Unlike InventoryPDS4Label, this label class is only ever used here, so
        # assert_called_once_with is safe (no other site shares it).
        mocks.SpiceKernelPDS4Label.assert_called_once_with(kernel_product)

        # The label built above is what ends up assigned back onto the product.
        assert kernel_product.label is mocks.SpiceKernelPDS4Label.return_value

        # npb.py writes the label itself, right after building it.
        mocks.SpiceKernelPDS4Label.return_value.write_label.assert_called_once()

        # No keyword argument, so the blank line follows the label
        write_label_spy.assert_any_call(ANY, kernel_product,
                                        mocks.SpiceKernelPDS4Label)

    def test_kernel_product_labeled_with_pds3_label(self, mocks):
        """A PDS3 kernel gets a PDS3 label, written without a blank line
        after it, and the label is then inserted in the kernel, with the
        blank line logged after the insertion."""
        # Same setup as above, but switched to PDS3.
        mocks.Setup.return_value.pds_version = '3'
        mocks.ReleasePlan.return_value.kernel_list = ['maven_2024.bsp']

        # The label write, the label insertion and the messages the pipeline
        # module logs all append to one list, so their relative order is
        # checked, not just that each happened.
        calls = []
        mocks.SpiceKernelPDS3Label.return_value.write_label.side_effect = (
            lambda: calls.append('write_label')
        )
        mocks.SpiceKernelProduct.return_value.insert_label.side_effect = (
            lambda: calls.append('insert_label')
        )

        with patch('pds.naif_pds4_bundler.pipeline.npb._write_label',
                   wraps=_write_label) as write_label_spy, \
             patch('pds.naif_pds4_bundler.pipeline.npb.logging') as npb_logging:
            npb_logging.info.side_effect = (
                lambda message, *args: calls.append(message))
            run_pipeline(_args())
        kernel_product = mocks.SpiceKernelProduct.return_value

        # PDS3 picks the PDS3 label class instead.
        mocks.SpiceKernelPDS3Label.assert_called_once_with(kernel_product)

        assert kernel_product.label is mocks.SpiceKernelPDS3Label.return_value

        # npb.py writes the label, then embeds it in the kernel, and only then
        # logs the blank line. The label has to be written first because
        # insert_label() reads the file write_label() creates.
        first = calls.index('write_label')
        assert calls[first:first + 4] == [
            'write_label', '-- Created %s', 'insert_label', '']

        # The blank line after the label is turned off
        write_label_spy.assert_any_call(ANY, kernel_product,
                                        mocks.SpiceKernelPDS3Label,
                                        trailing_blank_line=False)

    def test_orbnum_product_dispatched_for_nrb_kernel(self, mocks):
        # .nrb files are dispatched to OrbnumFileProduct and added to the miscellaneous collection.
        mocks.ReleasePlan.return_value.kernel_list = ['maven_2024.nrb']
        run_pipeline(_args())
        mocks.OrbnumFileProduct.assert_called_once()
        mocks.MiscellaneousCollection.return_value.add.assert_called()

    def test_orbnum_product_dispatched_for_orb_kernel(self, mocks):
        # .orb files are dispatched to OrbnumFileProduct.
        mocks.ReleasePlan.return_value.kernel_list = ['maven_2024.orb']
        run_pipeline(_args())
        mocks.OrbnumFileProduct.assert_called_once()

    def test_orbnum_product_labeled_with_pds4_label(self, mocks):
        # One kernel in the list, so exactly one product and one label call.
        mocks.ReleasePlan.return_value.kernel_list = ['maven_2024.orb']
        run_pipeline(_args())
        orbnum_product = mocks.OrbnumFileProduct.return_value

        # PDS4 only -- there's no PDS3 label for orbnum files at all, so this
        # class is never shared with another call site.
        mocks.OrbnumFilePDS4Label.assert_called_once_with(orbnum_product)

        # The label built above is what ends up assigned back onto the product.
        assert orbnum_product.label is mocks.OrbnumFilePDS4Label.return_value

        # npb.py writes the label itself, right after building it.
        mocks.OrbnumFilePDS4Label.return_value.write_label.assert_called_once()

    def test_orbnum_product_not_labeled_for_pds3(self, mocks):
        # Product is still built for PDS3 (it archives to "extras", not
        # "spice_kernels")...
        mocks.Setup.return_value.pds_version = '3'
        mocks.ReleasePlan.return_value.kernel_list = ['maven_2024.orb']
        run_pipeline(_args())

        # ...but this mirrors the guard that used to live inside
        # OrbnumFileProduct itself: no label at all when not PDS4.
        mocks.OrbnumFilePDS4Label.assert_not_called()

    def test_tm_kernel_skipped_in_product_dispatch_loop(self, mocks):
        # .tm files are skipped; meta-kernels are handled in a later dedicated step.
        mocks.ReleasePlan.return_value.kernel_list = ['maven_2024.tm']
        run_pipeline(_args())
        mocks.SpiceKernelProduct.assert_not_called()
        mocks.OrbnumFileProduct.assert_not_called()

    def test_multiple_kernels_produce_multiple_products(self, mocks):
        # Each non-meta kernel in the list produces exactly one product of the correct type.
        mocks.ReleasePlan.return_value.kernel_list = [
            'maven_2024.bc', 'maven_2024.bsp', 'maven_2024.nrb'
        ]
        run_pipeline(_args())
        assert mocks.SpiceKernelProduct.call_count == 2
        assert mocks.OrbnumFileProduct.call_count == 1

    def test_determine_meta_kernels_called(self, mocks):
        # Meta-kernels are identified from the SPICE kernels collection after the loop.
        run_pipeline(_args())
        mocks.SpiceKernelsCollection.return_value.determine_meta_kernels.assert_called_once()

    def test_meta_kernel_product_added_to_skc_for_pds4(self, mocks):
        # In PDS4 mode, a determined meta-kernel is added to the SPICE kernels collection.
        mocks.SpiceKernelsCollection.return_value.determine_meta_kernels.return_value = {
            'maven_v01.tm': None
        }
        mocks.Setup.return_value.pds_version = '4'
        run_pipeline(_args())
        mocks.MetaKernelProduct.assert_called_once()
        mocks.SpiceKernelsCollection.return_value.add.assert_called()

    def test_meta_kernel_labeled_with_pds4_label(self, mocks):
        # One meta-kernel determined, so exactly one product and one label call.
        mocks.SpiceKernelsCollection.return_value.determine_meta_kernels.return_value = {
            'maven_v01.tm': None
        }
        mocks.Setup.return_value.pds_version = '4'
        run_pipeline(_args())
        meta_kernel = mocks.MetaKernelProduct.return_value

        # PDS4 only -- there's no PDS3 meta-kernel label, so this class is never
        # shared with another call site.
        mocks.MetaKernelPDS4Label.assert_called_once_with(meta_kernel)

        # The label built above is what ends up assigned back onto the product.
        assert meta_kernel.label is mocks.MetaKernelPDS4Label.return_value

        # npb.py writes the label itself, right after building it.
        mocks.MetaKernelPDS4Label.return_value.write_label.assert_called_once()

    def test_meta_kernel_product_added_to_misc_for_pds3(self, mocks):
        # In PDS3 mode, a determined meta-kernel is added to the miscellaneous collection.
        mocks.SpiceKernelsCollection.return_value.determine_meta_kernels.return_value = {
            'maven_v01.tm': None
        }
        mocks.Setup.return_value.pds_version = '3'
        run_pipeline(_args())
        mocks.MetaKernelProduct.assert_called_once()
        mocks.MiscellaneousCollection.return_value.add.assert_called()

    def test_meta_kernel_not_labeled_for_pds3(self, mocks):
        # Product is still built for PDS3 (dispatched to the miscellaneous
        # collection instead), but mirrors the guard that used to live inside
        # MetaKernelProduct itself: no label at all when not PDS4.
        mocks.SpiceKernelsCollection.return_value.determine_meta_kernels.return_value = {
            'maven_v01.tm': None
        }
        mocks.Setup.return_value.pds_version = '3'
        run_pipeline(_args())
        mocks.MetaKernelPDS4Label.assert_not_called()

    def test_no_meta_kernel_product_when_none_determined(self, mocks):
        # When determine_meta_kernels returns empty, no MetaKernelProduct is constructed.
        mocks.SpiceKernelsCollection.return_value.determine_meta_kernels.return_value = {}
        run_pipeline(_args())
        mocks.MetaKernelProduct.assert_not_called()


# ---------------------------------------------------------------------------
# Phase 7 – Labels-only mode
# ---------------------------------------------------------------------------

class TestPhase7LabelsOnlyMode:
    # Phase 7 – Labels-only mode
    # When faucet='labels' the pipeline enters a dedicated branch that skips all
    # product generation and jumps straight to label writing for products already
    # in the staging area. Inside this branch, if write_plan() returns a falsy
    # value (no products found) the pipeline returns immediately without writing
    # any labels. Otherwise, it calls files_in_staging(), copy_to_bundle(), and
    # finish_execution() before returning — mirroring the normal tail of the
    # pipeline but without creating any new archive products.

    def test_bundle_add_called_with_spice_kernels_collection(self, mocks):
        # The SPICE kernels collection is registered with the bundle in labels mode.
        run_pipeline(_args(faucet='labels'))
        mocks.Bundle.return_value.add.assert_called_with(
            mocks.SpiceKernelsCollection.return_value
        )

    def test_files_in_staging_called(self, mocks):
        # Staging area contents are listed before copying in labels mode.
        run_pipeline(_args(faucet='labels'))
        mocks.Bundle.return_value.files_in_staging.assert_called_once()

    def test_copy_to_bundle_called(self, mocks):
        # Products are copied to the bundle area before the labels-mode exit.
        run_pipeline(_args(faucet='labels'))
        mocks.Bundle.return_value.copy_to_bundle.assert_called_once()

    def test_finish_execution_called(self, mocks):
        # The pipeline shuts down cleanly after the labels-mode copy.
        run_pipeline(_args(faucet='labels'))
        mocks.finish_execution.assert_called_once_with(
            mocks.Setup.return_value, mocks.RunState.return_value,
            mocks.Log.return_value
        )

    def test_document_collection_not_created_in_labels_mode(self, mocks):
        # DocumentCollection is not created when the pipeline exits at the labels faucet.
        run_pipeline(_args(faucet='labels'))
        mocks.DocumentCollection.assert_not_called()

    def test_checksum_not_created_in_labels_mode(self, mocks):
        # ChecksumProduct is not created when the pipeline exits at the labels faucet.
        run_pipeline(_args(faucet='labels'))
        mocks.ChecksumProduct.assert_not_called()


# ---------------------------------------------------------------------------
# Phase 8 – Collection metadata (PDS4)
# ---------------------------------------------------------------------------

class TestPhase8CollectionMetadata:
    # Phase 8 – SPICE kernel collection metadata
    # For PDS4, set_increment_times() is called on the SPICE kernels collection
    # to record the temporal coverage of the release. If the collection was
    # updated (spice_kernels_collection.updated is truthy), set_collection_vid()
    # is called for PDS4 to bump the collection version identifier, and an
    # inventory product is created for the collection regardless of PDS version.
    # validate() is called on the collection to check internal consistency.
    # For PDS3, set_increment_times() and set_collection_vid() are both skipped,
    # but an inventory product is still created when the collection is updated.

    def test_set_increment_times_called_for_pds4(self, mocks):
        # Increment start/stop times are computed for PDS4 archives.
        run_pipeline(_args())
        mocks.SpiceKernelsCollection.return_value.set_increment_times.assert_called_once()

    def test_set_increment_times_not_called_for_pds3(self, mocks):
        # Increment times are not computed for PDS3 archives.
        mocks.Setup.return_value.pds_version = '3'
        run_pipeline(_args())
        mocks.SpiceKernelsCollection.return_value.set_increment_times.assert_not_called()

    def test_collection_vid_set_for_pds4(self, mocks):
        # The SPICE kernels collection version ID is set for PDS4 archives.
        run_pipeline(_args())
        mocks.SpiceKernelsCollection.return_value.set_collection_vid.assert_called()

    def test_validate_called_on_spice_kernels_collection(self, mocks):
        # The SPICE kernels collection is validated after products are generated.
        run_pipeline(_args())
        mocks.SpiceKernelsCollection.return_value.validate.assert_called_once()

    @pytest.mark.parametrize("pds_version, inventory_class", [
        pytest.param('4', 'InventoryPDS4Product', id='pds4'),
        pytest.param('3', 'InventoryPDS3Product', id='pds3'),
    ])
    def test_inventory_product_created_when_collection_updated(
            self, mocks, pds_version, inventory_class):
        """When the SPICE kernels collection has new products, its inventory
        is built with the class of the archive's PDS version.
        """
        mocks.Setup.return_value.pds_version = pds_version
        mocks.SpiceKernelsCollection.return_value.updated = True
        run_pipeline(_args())
        inventory = getattr(mocks, inventory_class)
        inventory.assert_called()
        # The positional arguments are (setup, collection).
        first_call_collection = inventory.call_args_list[0][0][1]
        assert first_call_collection is mocks.SpiceKernelsCollection.return_value

    def test_inventory_product_not_created_for_skc_when_not_updated(self, mocks):
        # No inventory is generated for the SPICE kernels collection when nothing changed.
        mocks.SpiceKernelsCollection.return_value.updated = False
        run_pipeline(_args())
        # When SKC is not updated, no inventory for it specifically.
        # All inventory calls should be for other collections.
        skc = mocks.SpiceKernelsCollection.return_value
        # Either version's class could have been used, so check both.
        calls_for_skc = [
            c for c in (mocks.InventoryPDS3Product.call_args_list
                        + mocks.InventoryPDS4Product.call_args_list)
            if c[0][1] is skc
        ]
        assert calls_for_skc == []

    def test_pds3_updated_skc_creates_inventory_without_vid_call(self, mocks):
        # For PDS3, an updated SKC gets an inventory but set_collection_vid is not called (line 311).
        mocks.Setup.return_value.pds_version = '3'
        mocks.SpiceKernelsCollection.return_value.updated = True
        run_pipeline(_args())

        skc = mocks.SpiceKernelsCollection.return_value
        skc.set_collection_vid.assert_not_called()
        calls_for_skc = [
            c for c in mocks.InventoryPDS3Product.call_args_list
            if c[0][1] is skc
        ]
        assert len(calls_for_skc) == 1
        # The PDS3 run must not build a PDS4 inventory.
        mocks.InventoryPDS4Product.assert_not_called()
        skc.add.assert_called()

    def test_skc_inventory_labeled_with_pds4_label(self, mocks):
        # Force the SKC inventory branch to run at all.
        mocks.SpiceKernelsCollection.return_value.updated = True
        run_pipeline(_args())
        inventory = mocks.InventoryPDS4Product.return_value

        # assert_any_call, not assert_called_once: the misc inventory (built
        # later in the same run, always PDS4) calls this same label class too,
        # so InventoryPDS4Label fires more than once.
        mocks.InventoryPDS4Label.assert_any_call(
            inventory)

        # The label built above is what actually gets assigned back.
        assert inventory.label is mocks.InventoryPDS4Label.return_value

        # Every label built in this run is also written, once each.
        label_class = mocks.InventoryPDS4Label
        assert (label_class.return_value.write_label.call_count
                == label_class.call_count)

    def test_skc_inventory_labeled_with_pds3_label(self, mocks):
        # Same setup as above, but switched to PDS3.
        mocks.Setup.return_value.pds_version = '3'
        mocks.SpiceKernelsCollection.return_value.updated = True
        run_pipeline(_args())
        inventory = mocks.InventoryPDS3Product.return_value

        # PDS3 has no misc-inventory branch, so this is the only call --
        # assert_called_once_with is safe here, unlike the PDS4 test above.
        mocks.InventoryPDS3Label.assert_called_once_with(inventory)

        assert inventory.label is mocks.InventoryPDS3Label.return_value

        # npb.py writes the label itself, right after building it.
        mocks.InventoryPDS3Label.return_value.write_label.assert_called_once()

    def test_pds3_label_written_before_dsindex_files_generated(
            self, mocks: SimpleNamespace) -> None:
        """The PDS3 index label is written to disk before the dsindex files
        are generated, because generating them copies that label."""
        # Make both calls append to one shared list, so their order is kept.
        calls = []
        mocks.InventoryPDS3Label.return_value.write_label.side_effect = (
            lambda: calls.append('label written'))
        dsindex = mocks.InventoryPDS3Product.return_value.generate_dsindex_files
        dsindex.side_effect = lambda: calls.append('dsindex generated')

        # Run the pipeline under PDS3 with the SPICE kernels collection
        # updated, which is what builds the index inventory.
        mocks.Setup.return_value.pds_version = '3'
        mocks.SpiceKernelsCollection.return_value.updated = True
        run_pipeline(_args())

        # If the label were written later, the copy would fail because
        # index.lbl would not exist yet.
        assert calls == ['label written', 'dsindex generated']


# ---------------------------------------------------------------------------
# Phase 9 – PDS4 document + miscellaneous + checksum
# ---------------------------------------------------------------------------

class TestPhase9PDS4DocumentMiscChecksum:
    # Phase 9 – PDS4 document collection, miscellaneous products, and checksum
    # DocumentCollection is constructed and its VID is set. SpicedsProduct is
    # constructed; if it was generated, both the product and an inventory
    # are added to the document collection. All three collections (SPICE kernels,
    # miscellaneous, document) are registered with the bundle via bundle.add().
    # ChecksumProduct is then constructed for the miscellaneous collection, with
    # set_coverage() and generate() called in order. ReadmeProduct is constructed,
    # and the miscellaneous collection VID is updated. If setup.increment is True
    # and the checksum directory does not yet exist, a backfill loop creates one
    # ChecksumProduct per historical release in bundle.history. Finally, the
    # pipeline iterates over misc.product and sets new_product=False on any item
    # that is already a ChecksumProduct (lines 443-444).

    def test_document_collection_constructed_with_setup_and_bundle(self, mocks):
        # DocumentCollection is constructed with the shared setup and bundle objects.
        run_pipeline(_args())
        mocks.DocumentCollection.assert_called_with(
            mocks.Setup.return_value, mocks.Bundle.return_value
        )

    def test_document_collection_vid_set(self, mocks):
        # The document collection version ID is set before any documents are added.
        run_pipeline(_args())
        mocks.DocumentCollection.return_value.set_collection_vid.assert_called()

    def test_spiceds_product_constructed(self, mocks):
        # SpicedsProduct is constructed with setup and the document collection.
        run_pipeline(_args())
        mocks.SpicedsProduct.assert_called_once_with(
            mocks.Setup.return_value, mocks.DocumentCollection.return_value
        )

    @pytest.mark.parametrize('generated', [True, False])
    def test_spiceds_registered_whether_or_not_generated(
            self, mocks, generated):
        # The pipeline hands over the spiceds either way; the run state
        # decides whether there is anything to register.
        mocks.SpicedsProduct.return_value.generated = generated
        run_pipeline(_args())
        mocks.RunState.return_value.register_product.assert_any_call(
            mocks.SpicedsProduct.return_value)

    def test_spiceds_labeled_with_pds4_label_when_generated(self, mocks):
        # Force the "spiceds changed" branch so labeling actually runs.
        mocks.SpicedsProduct.return_value.generated = True
        run_pipeline(_args())
        spiceds = mocks.SpicedsProduct.return_value

        # DocumentPDS4Label is only ever used for spiceds, so
        # assert_called_once_with is safe (no other call site shares it).
        mocks.DocumentPDS4Label.assert_called_once_with(spiceds)

        # The label built above is what ends up assigned back onto the product.
        assert spiceds.label is mocks.DocumentPDS4Label.return_value

        # npb.py writes the label itself, right after building it.
        mocks.DocumentPDS4Label.return_value.write_label.assert_called_once()

    def test_spiceds_not_labeled_when_not_generated(self, mocks):
        # generated=False is the default mock value (an unchanged spiceds file
        # needs no new release), so no override is needed here.
        run_pipeline(_args())

        # Mirrors the guard that used to live inside SpicedsProduct itself:
        # nothing is labeled when the file hasn't changed.
        mocks.DocumentPDS4Label.assert_not_called()

    def test_document_inventory_created_when_spiceds_generated(self, mocks):
        # When a SPICEDS document is generated, it and its inventory are added to the document collection.
        mocks.SpicedsProduct.return_value.generated = True
        run_pipeline(_args())
        doc_col = mocks.DocumentCollection.return_value
        # The code calls doc_col.add(spiceds) first, then doc_col.add(inventory).
        # assert_any_call checks that spiceds was added at some point.
        doc_col.add.assert_any_call(mocks.SpicedsProduct.return_value)
        inventory_calls_for_doc = [
            c for c in mocks.InventoryPDS4Product.call_args_list
            if c[0][1] is doc_col
        ]
        assert len(inventory_calls_for_doc) >= 1

    def test_document_inventory_labeled_with_pds4_label(self, mocks):
        # This inventory only gets built when spiceds was generated.
        mocks.SpicedsProduct.return_value.generated = True
        run_pipeline(_args())
        inventory = mocks.InventoryPDS4Product.return_value

        # PDS4 only -- there's no PDS3 branch for the document collection.
        # assert_any_call: the misc inventory built later shares the same mock
        # InventoryPDS4Product/InventoryPDS4Label return values.
        mocks.InventoryPDS4Label.assert_any_call(inventory)

        assert inventory.label is mocks.InventoryPDS4Label.return_value

        # Every label built in this run is also written, once each.
        label_class = mocks.InventoryPDS4Label
        assert (label_class.return_value.write_label.call_count
                == label_class.call_count)

    def test_document_inventory_not_created_when_spiceds_not_generated(self, mocks):
        # When SPICEDS is not generated, no inventory is created for the document collection.
        mocks.SpicedsProduct.return_value.generated = False
        run_pipeline(_args())
        doc_col = mocks.DocumentCollection.return_value
        inventory_calls_for_doc = [
            c for c in mocks.InventoryPDS4Product.call_args_list
            if c[0][1] is doc_col
        ]
        assert inventory_calls_for_doc == []

    def test_reused_previous_spiceds_is_not_published(self, mocks):
        """With an increment, a previous spiceds and no new one, the spiceds
        is not generated: it is not labelled, not added to the document
        collection, has no inventory and has nothing to record in the run.
        """
        # SpicedsProduct and RunState are the real classes here. The patched
        # names build them and keep each instance in 'built', so the test can
        # inspect them after the run.
        built = {}

        def real_run_state():
            built['run_state'] = RunState()
            return built['run_state']

        def real_spiceds(setup, collection):
            built['spiceds'] = SpicedsProduct(setup, collection)
            return built['spiceds']

        mocks.RunState.side_effect = real_run_state
        mocks.SpicedsProduct.side_effect = real_spiceds

        # An increment whose configuration provides no new spiceds. The
        # collection name is part of the directory searched for the previous
        # one.
        setup = mocks.Setup.return_value
        setup.increment = True
        setup.spiceds = ''
        doc_col = mocks.DocumentCollection.return_value
        doc_col.name = 'document'
        previous = Path('/fake/bundle/maven_spice/document/spiceds_v005.html')

        # Run the pipeline with the search for the previous spiceds finding
        # the v005 file.
        with patch('pathlib.Path.glob', return_value=[previous]):
            run_pipeline(_args())

        # The product itself reports that it was not generated and that it
        # has no file to register.
        assert built['spiceds'].generated is False
        assert built['spiceds'].is_registrable is False

        # So the pipeline did not label it nor add it to the document
        # collection.
        mocks.DocumentPDS4Label.assert_not_called()
        doc_col.add.assert_not_called()

        # No inventory was built for the document collection (the first
        # argument of each InventoryPDS4Product call is its collection).
        inventory_calls_for_doc = [
            c for c in mocks.InventoryPDS4Product.call_args_list
            if c[0][1] is doc_col
        ]
        assert inventory_calls_for_doc == []

    def test_bundle_add_called_with_spice_kernels_collection(self, mocks):
        # The SPICE kernels collection is registered with the bundle.
        run_pipeline(_args())
        add_calls = mocks.Bundle.return_value.add.call_args_list
        added_args = [c[0][0] for c in add_calls]
        assert mocks.SpiceKernelsCollection.return_value in added_args

    def test_bundle_add_called_with_miscellaneous_collection(self, mocks):
        # The miscellaneous collection is registered with the bundle.
        run_pipeline(_args())
        add_calls = mocks.Bundle.return_value.add.call_args_list
        added_args = [c[0][0] for c in add_calls]
        assert mocks.MiscellaneousCollection.return_value in added_args

    def test_bundle_add_called_with_document_collection(self, mocks):
        # The document collection is registered with the bundle.
        run_pipeline(_args())
        add_calls = mocks.Bundle.return_value.add.call_args_list
        added_args = [c[0][0] for c in add_calls]
        assert mocks.DocumentCollection.return_value in added_args

    def test_checksum_product_created_for_miscellaneous_collection(self, mocks):
        # A ChecksumProduct is created for the miscellaneous collection.
        run_pipeline(_args())
        misc = mocks.MiscellaneousCollection.return_value
        checksum_calls_for_misc = [
            c for c in mocks.ChecksumProduct.call_args_list
            if c[0][1] is misc
        ]
        assert len(checksum_calls_for_misc) >= 1

    def test_checksum_set_coverage_called(self, mocks):
        # Coverage times are computed before the checksum file is written.
        run_pipeline(_args())
        mocks.ChecksumProduct.return_value.set_coverage.assert_called_once()

    def test_checksum_generate_called(self, mocks):
        # The checksum file is written for the current release.
        run_pipeline(_args())
        mocks.ChecksumProduct.return_value.generate.assert_called()

    def test_current_checksum_added_to_miscellaneous_collection_once(
            self, mocks: SimpleNamespace) -> None:
        """Check the current checksum is added to the collection once.

        In a default PDS4 run the miscellaneous collection receives the
        release's checksum product exactly one time, so the bundle lists
        its file and label a single time.
        """
        # The mocks hand back one collection and one checksum object, so
        # the collection's 'add' calls can be checked against that object.
        misc = mocks.MiscellaneousCollection.return_value
        checksum = mocks.ChecksumProduct.return_value

        # Run the whole PDS4 pipeline with the default mocks.
        run_pipeline(_args())

        # Each 'add' call has one positional argument: the added product.
        # Count how many of those are the checksum.
        added = [c[0][0] for c in misc.add.call_args_list]
        assert added.count(checksum) == 1

    def test_checksum_in_collection_when_inventory_is_built(
            self, mocks: SimpleNamespace) -> None:
        """Check the checksum is already in the collection for the inventory.

        The miscellaneous inventory lists the products of the collection, so
        the checksum has to be added before the inventory product is built.
        """
        # Let 'add' really store the product in the collection list, and
        # take a copy of that list at the moment the inventory is built.
        misc = mocks.MiscellaneousCollection.return_value
        checksum = mocks.ChecksumProduct.return_value
        misc.add.side_effect = misc.product.append
        products_seen = []
        mocks.InventoryPDS4Product.side_effect = (
            lambda _setup, collection: products_seen.extend(collection.product)
            or MagicMock())

        # Run the whole PDS4 pipeline with the default mocks.
        run_pipeline(_args())

        # The checksum must be among the products the inventory could see.
        assert checksum in products_seen

    def test_checksum_labeled_with_pds4_label(self, mocks):
        # generate() no longer builds the label itself -- npb.py must build it
        # right after generate() returns and assign it back onto the product,
        # the same way it already does for every other product type.
        run_pipeline(_args())
        checksum = mocks.ChecksumProduct.return_value

        # Default mocks run no backfill loop, so this is the only checksum built
        # in this test -- assert_called_once_with is safe here.
        mocks.ChecksumPDS4Label.assert_called_once_with(checksum)

        assert checksum.label is mocks.ChecksumPDS4Label.return_value

        # npb.py writes the label itself right after building it.
        mocks.ChecksumPDS4Label.return_value.write_label.assert_called_once()

    def test_readme_product_created(self, mocks):
        # A ReadmeProduct is created with the shared setup and bundle.
        run_pipeline(_args())
        mocks.ReadmeProduct.assert_called_once_with(
            mocks.Setup.return_value, mocks.Bundle.return_value
        )

    def test_bundle_label_constructed_after_readme_product(self, mocks):
        # Label construction now happens here, not inside ReadmeProduct, so
        # this test is what guards it: built from the readme product and
        # assigned back as product.label, which other modules read later.
        run_pipeline(_args())
        readme_product = mocks.ReadmeProduct.return_value
        mocks.BundlePDS4Label.assert_called_once_with(readme_product)
        assert readme_product.label is mocks.BundlePDS4Label.return_value

        # npb.py writes the label itself, right after building it.
        mocks.BundlePDS4Label.return_value.write_label.assert_called_once()

    def test_bundle_label_written_before_checksum_generated(
            self, mocks: SimpleNamespace) -> None:
        """The bundle label is written to disk before the checksum product
        is generated, so the checksum can hash the label file."""

        # Make both calls append to one shared list, so their order is kept.
        calls = []
        mocks.BundlePDS4Label.return_value.write_label.side_effect = (
            lambda: calls.append('label written'))
        mocks.ChecksumProduct.return_value.generate.side_effect = (
            lambda *args, **kwargs: calls.append('checksum generated'))

        # Run the pipeline once with the default PDS4 mocks, which build
        # no previous releases, so 'generate' is called a single time.
        run_pipeline(_args())

        # If the label were written later, the checksum would hash a file
        # that does not exist yet.
        assert calls == ['label written', 'checksum generated']

    def test_checksum_registered_between_generate_and_label(self, mocks):
        # The checksum is registered right after its file is written and
        # before it is labeled.
        calls = []
        checksum = mocks.ChecksumProduct.return_value
        checksum.generate.side_effect = (
            lambda *args, **kwargs: calls.append('generated'))
        mocks.RunState.return_value.register_product.side_effect = (
            lambda product: calls.append('registered')
            if product is checksum else None)
        mocks.ChecksumPDS4Label.side_effect = (
            lambda product: calls.append('labeled') or MagicMock())

        run_pipeline(_args())

        assert calls == ['generated', 'registered', 'labeled']

    def test_backfilled_checksums_registered_between_generate_and_label(
            self, mocks):
        # Each past release checksum goes through the same three steps, one
        # release after the other, and the current checksum follows.
        mocks.Setup.return_value.increment = True
        mocks.isdir.return_value = False
        mocks.Bundle.return_value.history = {
            'release_01': ('data', 'label'), 'release_02': ('data2', 'label2')}
        calls = []
        checksum = mocks.ChecksumProduct.return_value
        checksum.generate.side_effect = (
            lambda *args, **kwargs: calls.append('generated'))
        mocks.RunState.return_value.register_product.side_effect = (
            lambda product: calls.append('registered')
            if product is checksum else None)
        mocks.ChecksumPDS4Label.side_effect = (
            lambda product: calls.append('labeled') or MagicMock())

        run_pipeline(_args())

        assert calls == ['generated', 'registered', 'labeled'] * 3

    @pytest.fixture
    def past_releases(self, mocks):
        """Make the pipeline rebuild the checksums of two past releases.

        Every checksum, inventory and miscellaneous collection that the
        pipeline builds gets its own mock, in the order it builds them.
        """
        mocks.Setup.return_value.increment = True
        mocks.isdir.return_value = False
        mocks.Bundle.return_value.history = {
            'release_01': ('data', 'label'),
            'release_02': ('data2', 'label2')}

        # The first collection the pipeline builds is the current one, which
        # the default mocks already configure.
        checksums = [MagicMock(name=name) for name in (
            'checksum_1', 'checksum_2', 'checksum')]
        inventories = [MagicMock(name=name) for name in (
            'inventory_1', 'inventory_2', 'inventory')]
        misc = mocks.MiscellaneousCollection.return_value
        past_misc = [MagicMock(name='misc_1'), MagicMock(name='misc_2')]
        mocks.ChecksumProduct.side_effect = checksums
        mocks.InventoryPDS4Product.side_effect = inventories
        mocks.MiscellaneousCollection.side_effect = [misc, *past_misc]

        return SimpleNamespace(checksums=checksums, inventories=inventories,
                               misc=misc, past_misc=past_misc)

    def test_current_checksum_added_before_collection_vid(self, mocks):
        """Check when the checksum of this release is added to its collection.

        The checksum is added once to the miscellaneous collection, before the
        VID of the collection is set, and the inventory is added after it.
        """
        checksum = mocks.ChecksumProduct.return_value
        inventory = mocks.InventoryPDS4Product.return_value

        run_pipeline(_args())

        # The collection mock keeps the order of the calls it received.
        assert mocks.MiscellaneousCollection.return_value.mock_calls == [
            call.add(checksum),
            call.set_collection_vid(),
            call.add(inventory)]

    def test_past_release_products_added_to_both_collections(
            self, mocks, past_releases):
        """Check where the pipeline adds the checksums of the past releases.

        The checksum and the inventory of each past release are added once to
        the miscellaneous collection of that release and once to the current
        one. The VID of the current collection is set after the past releases,
        and then the checksum and the inventory of this release are added.
        """
        checksum_1, checksum_2, checksum = past_releases.checksums
        inventory_1, inventory_2, inventory = past_releases.inventories
        misc_1, misc_2 = past_releases.past_misc

        run_pipeline(_args())

        # Each past release collection receives its own two products and
        # sets its VID between them.
        assert misc_1.mock_calls == [
            call.add(checksum_1),
            call.set_collection_vid(),
            call.add(inventory_1)]
        assert misc_2.mock_calls == [
            call.add(checksum_2),
            call.set_collection_vid(),
            call.add(inventory_2)]

        # The current collection receives the products of both releases and
        # then those of this release; its VID is set twice in an increment.
        assert past_releases.misc.mock_calls == [
            call.add(checksum_1),
            call.add(inventory_1),
            call.add(checksum_2),
            call.add(inventory_2),
            call.set_collection_vid(),
            call.add(checksum),
            call.set_collection_vid(),
            call.add(inventory)]

        # Each past checksum is generated from the history of its release.
        assert checksum_1.generate.call_args_list == [
            call(history=('release_01', ('data', 'label')))]
        assert checksum_2.generate.call_args_list == [
            call(history=('release_02', ('data2', 'label2')))]

    def test_current_checksum_calls_in_order(self, mocks):
        """Check the order of the checksum calls for this release.

        The checksum is added to its collection and the collection VID and
        the coverage are set before the checksum is generated, registered
        and labeled.
        """
        checksum = mocks.ChecksumProduct.return_value

        # Send the calls of the checksum, its collection and its label to one
        # parent mock, which keeps them in the order they happen.
        parent = _record_checksum_sequence(
            mocks, {'checksum': checksum},
            {'misc': mocks.MiscellaneousCollection.return_value},
            mocks.ChecksumPDS4Label)

        run_pipeline(_args())

        # The checksum goes into the collection and the VID and coverage are
        # set first; the file is generated after that, then registered and
        # labeled.
        assert parent.mock_calls == [
            call.misc.add(checksum),
            call.misc.set_collection_vid(),
            call.checksum.set_coverage(),
            call.checksum.generate(),
            call.register_product(checksum),
            call.label(checksum)]

    def test_past_release_checksum_calls_in_order(
            self, mocks, past_releases):
        """Check the order of the checksum calls across the past releases.

        Each past checksum is generated, registered and labeled, and then
        added to its release collection and to the current one, before the
        VID of that release collection is set. The checksum of this release
        follows once every past release is done.
        """
        checksum_1, checksum_2, checksum = past_releases.checksums
        misc_1, misc_2 = past_releases.past_misc

        # Send the calls of every checksum and collection to one parent mock.
        # 'misc' is the current collection; 'misc_1' and 'misc_2' belong to
        # the past releases.
        parent = _record_checksum_sequence(
            mocks,
            {'checksum_1': checksum_1, 'checksum_2': checksum_2,
             'checksum': checksum},
            {'misc': past_releases.misc, 'misc_1': misc_1, 'misc_2': misc_2},
            mocks.ChecksumPDS4Label)

        run_pipeline(_args())

        # Each past release is complete before the next one starts, and the
        # current collection gets its VID once all of them are added. The
        # checksum of this release comes last.
        assert parent.mock_calls == [
            call.checksum_1.generate(history=('release_01', ('data', 'label'))),
            call.register_product(checksum_1),
            call.label(checksum_1),
            call.misc_1.add(checksum_1),
            call.misc.add(checksum_1),
            call.misc_1.set_collection_vid(),
            call.checksum_2.generate(
                history=('release_02', ('data2', 'label2'))),
            call.register_product(checksum_2),
            call.label(checksum_2),
            call.misc_2.add(checksum_2),
            call.misc.add(checksum_2),
            call.misc_2.set_collection_vid(),
            call.misc.set_collection_vid(),
            call.misc.add(checksum),
            call.misc.set_collection_vid(),
            call.checksum.set_coverage(),
            call.checksum.generate(),
            call.register_product(checksum),
            call.label(checksum)]

    def test_misc_collection_vid_set(self, mocks):
        # The miscellaneous collection version ID is updated after its products are finalized.
        run_pipeline(_args())
        mocks.MiscellaneousCollection.return_value.set_collection_vid.assert_called()

    def test_miscellaneous_inventory_labeled_with_pds4_label(self, mocks):
        # Default mocks: SKC not updated, spiceds not generated, no  backfill
        # -- this is the only inventory built in this run, so it's the only
        # InventoryPDS4Label call to check for.
        run_pipeline(_args())
        inventory = mocks.InventoryPDS4Product.return_value

        mocks.InventoryPDS4Label.assert_called_once_with(inventory)

        assert inventory.label is mocks.InventoryPDS4Label.return_value

        # The label is also written, once.
        mocks.InventoryPDS4Label.return_value.write_label.assert_called_once()

    def test_backfill_loop_runs_when_increment_and_no_checksum_dir(self, mocks):
        # When the checksum directory is absent, one ChecksumProduct is created per past release.
        setup = mocks.Setup.return_value
        setup.increment = True
        mocks.isdir.return_value = False
        bundle = mocks.Bundle.return_value
        bundle.history = {'release_01': ('data', 'label'), 'release_02': ('data2', 'label2')}

        run_pipeline(_args())

        # ChecksumProduct should be called once per historical release
        # (add_previous_checksum=False) plus once for the current release.
        backfill_calls = [
            c for c in mocks.ChecksumProduct.call_args_list
            if c[1].get('add_previous_checksum') is False
        ]
        assert len(backfill_calls) == len(bundle.history)

    def test_release_miscellaneous_inventory_labeled_during_backfill(self, mocks):
        # Same trigger as the ChecksumProduct backfill test above: an increment
        # with no existing checksum dir runs the backfill loop once per past
        # release.
        setup = mocks.Setup.return_value
        setup.increment = True
        mocks.isdir.return_value = False
        bundle = mocks.Bundle.return_value
        bundle.history = {'release_01': ('data', 'label'),
                          'release_02': ('data2', 'label2')}
        run_pipeline(_args())

        # One InventoryPDS4Label call per historical release (backfill loop),
        # plus one for the current release's own inventory.
        assert mocks.InventoryPDS4Label.call_count == len(bundle.history) + 1

        # Every label built in this run is also written, once each.
        label_class = mocks.InventoryPDS4Label
        assert (label_class.return_value.write_label.call_count
                == label_class.call_count)

    def test_release_checksum_labeled_during_backfill(self, mocks):
        # Setting increment=True with no existing checksum directory forces the
        # backfill loop to run once per historical release in bundle.history,
        # rebuilding a ChecksumProduct -- and now labeling it too -- for each
        # past release that predates this PDS4 archive.
        setup = mocks.Setup.return_value
        setup.increment = True
        mocks.isdir.return_value = False
        bundle = mocks.Bundle.return_value
        bundle.history = {'release_01': ('data', 'label'),
                          'release_02': ('data2', 'label2')}
        run_pipeline(_args())

        # One ChecksumPDS4Label call per historical release from the backfill
        # loop, plus one more for the current release's own checksum, built
        # later in the same run.
        assert mocks.ChecksumPDS4Label.call_count == len(bundle.history) + 1

        # Every label built, past releases and current one, is also written
        # exactly once; the mock shares one return_value across all calls.
        write_label = mocks.ChecksumPDS4Label.return_value.write_label
        assert write_label.call_count == len(bundle.history) + 1

    def test_backfill_loop_skipped_when_checksum_dir_exists(self, mocks):
        # When the checksum directory already exists, the backfill loop does not run.
        setup = mocks.Setup.return_value
        setup.increment = True
        mocks.isdir.return_value = True

        run_pipeline(_args())

        backfill_calls = [
            c for c in mocks.ChecksumProduct.call_args_list
            if c[1].get('add_previous_checksum') is False
        ]
        assert len(backfill_calls) == 0

    def test_backfill_loop_skipped_when_not_an_increment(self, mocks):
        # The backfill loop is gated on setup.increment; non-increment runs skip it.
        mocks.Setup.return_value.increment = False
        mocks.isdir.return_value = False

        run_pipeline(_args())

        backfill_calls = [
            c for c in mocks.ChecksumProduct.call_args_list
            if c[1].get('add_previous_checksum') is False
        ]
        assert len(backfill_calls) == 0

    def test_existing_checksum_in_misc_product_marked_as_not_new(self, mocks):
        # A ChecksumProduct already in misc.product is marked new_product=False before the current checksum is added.
        prior_checksum = _StubChecksum()

        with patch(f'{_MODULE}.ChecksumProduct', _StubChecksum):
            mocks.MiscellaneousCollection.return_value.product = [prior_checksum]
            run_pipeline(_args())

        assert prior_checksum.new_product is False

    def test_non_checksum_product_in_misc_product_not_mutated(self, mocks):
        # A non-ChecksumProduct in misc.product is not mutated by the isinstance guard (branch 443->442).
        prior_checksum = _StubChecksum()
        other_product = MagicMock()

        with patch(f'{_MODULE}.ChecksumProduct', _StubChecksum):
            mocks.MiscellaneousCollection.return_value.product = [
                prior_checksum, other_product
            ]
            run_pipeline(_args())

        assert prior_checksum.new_product is False
        assert other_product.new_product != False


# ---------------------------------------------------------------------------
# Phase 10 – PDS3 path
# ---------------------------------------------------------------------------

class TestPhase10PDS3Path:
    # Phase 10 – PDS3 path (document collection and checksum)
    # When setup.pds_version == '3' the pipeline takes a separate branch that
    # constructs DocumentCollection and calls get_pds3_documents() on it instead
    # of building a SpicedsProduct. All three collections are then registered
    # with the bundle. ChecksumProduct is created with add_previous_checksum=False
    # (PDS3 archives do not chain checksum files across releases) and generate()
    # is called immediately. set_increment_times() and bundle.validate() are both
    # skipped, reflecting the simpler structure of PDS3 delivery packages.

    @pytest.fixture(autouse=True)
    def set_pds3(self, mocks):
        mocks.Setup.return_value.pds_version = '3'

    def test_document_collection_constructed_for_pds3(self, mocks):
        # DocumentCollection is constructed with setup and bundle for PDS3.
        run_pipeline(_args())
        mocks.DocumentCollection.assert_called_with(
            mocks.Setup.return_value, mocks.Bundle.return_value
        )

    def test_get_pds3_documents_called(self, mocks):
        # PDS3 documents are retrieved from the document collection.
        run_pipeline(_args())
        mocks.DocumentCollection.return_value.get_pds3_documents.assert_called_once()

    def test_pds3_documents_registered_in_order(self, mocks):
        # Every document the collection returns is registered, in that order.
        docs = [MagicMock(), MagicMock(), MagicMock()]
        mocks.DocumentCollection.return_value.get_pds3_documents.return_value = docs
        run_pipeline(_args())
        registered = [
            c[0][0] for c in
            mocks.RunState.return_value.register_product.call_args_list
            if c[0][0] in docs
        ]
        assert registered == docs

    def test_bundle_add_called_for_skc_doc_misc(self, mocks):
        # All three collections are registered with the bundle for PDS3.
        run_pipeline(_args())
        add_calls = [c[0][0] for c in mocks.Bundle.return_value.add.call_args_list]
        assert mocks.SpiceKernelsCollection.return_value in add_calls
        assert mocks.DocumentCollection.return_value in add_calls
        assert mocks.MiscellaneousCollection.return_value in add_calls

    def test_checksum_created_without_previous_checksum(self, mocks):
        # The PDS3 checksum is created without referencing any previous checksum.
        run_pipeline(_args())
        mocks.ChecksumProduct.assert_called_once_with(
            mocks.Setup.return_value,
            mocks.MiscellaneousCollection.return_value,
            add_previous_checksum=False,
        )

    def test_checksum_generate_called_for_pds3(self, mocks):
        # The checksum file is written for the current PDS3 release.
        run_pipeline(_args())
        mocks.ChecksumProduct.return_value.generate.assert_called_once()

    def test_pds3_checksum_registered_between_generate_and_label(self, mocks):
        # The PDS3 checksum is registered right after its file is written and
        # before it is labeled.
        calls = []
        checksum = mocks.ChecksumProduct.return_value
        checksum.generate.side_effect = (
            lambda *args, **kwargs: calls.append('generated'))
        mocks.RunState.return_value.register_product.side_effect = (
            lambda product: calls.append('registered')
            if product is checksum else None)
        mocks.ChecksumPDS3Label.side_effect = (
            lambda product: calls.append('labeled') or MagicMock())

        run_pipeline(_args())

        assert calls == ['generated', 'registered', 'labeled']

    def test_pds3_checksum_added_once_to_collection(self, mocks):
        """Check that the PDS3 checksum is added once to its collection."""
        checksum = mocks.ChecksumProduct.return_value

        run_pipeline(_args())

        assert mocks.MiscellaneousCollection.return_value.mock_calls == [
            call.add(checksum)]

    def test_pds3_checksum_calls_in_order(self, mocks):
        """Check the order of the PDS3 checksum calls.

        The checksum is generated, registered and labeled before it is added
        to its collection.
        """
        checksum = mocks.ChecksumProduct.return_value

        # Send the calls of the checksum, its collection and its label to one
        # parent mock, which keeps them in the order they happen.
        parent = _record_checksum_sequence(
            mocks, {'checksum': checksum},
            {'misc': mocks.MiscellaneousCollection.return_value},
            mocks.ChecksumPDS3Label)

        run_pipeline(_args())

        # Unlike PDS4, the checksum is only added to the collection after it
        # has been generated, registered and labeled.
        assert parent.mock_calls == [
            call.checksum.generate(),
            call.register_product(checksum),
            call.label(checksum),
            call.misc.add(checksum)]

    def test_checksum_labeled_with_pds3_label(self, mocks):
        # This test class runs under pds_version="3" (set by the set_pds3
        # fixture above). npb.py's PDS3 branch must pick ChecksumPDS3Label
        # instead of ChecksumPDS4Label -- this is the same version choice
        # that used to be an if/else inside ChecksumProduct.generate().
        run_pipeline(_args())
        checksum = mocks.ChecksumProduct.return_value

        mocks.ChecksumPDS3Label.assert_called_once_with(checksum)

        mocks.ChecksumPDS4Label.assert_not_called()

        assert checksum.label is mocks.ChecksumPDS3Label.return_value

        # npb.py writes the label itself right after building it.
        mocks.ChecksumPDS3Label.return_value.write_label.assert_called_once()

    def test_set_increment_times_not_called_for_pds3(self, mocks):
        # Increment times are not computed for PDS3 archives.
        run_pipeline(_args())
        mocks.SpiceKernelsCollection.return_value.set_increment_times.assert_not_called()

    def test_bundle_validate_not_called_for_pds3(self, mocks):
        # Bundle history validation is skipped for PDS3 archives.
        run_pipeline(_args())
        mocks.Bundle.return_value.validate.assert_not_called()


# ---------------------------------------------------------------------------
# Registration order
# ---------------------------------------------------------------------------

def _track_products(mocks: SimpleNamespace) -> None:
    """Make every product class return its own labeled product.

    The default mocks return the same object on every call, which would hide
    both the order and the repetitions of the registrations.
    """
    # 'registered_as' is the label the tests read back from each product.
    def labeled(label: str, **attributes) -> MagicMock:
        return MagicMock(registered_as=label, **attributes)

    mocks.SpiceKernelProduct.side_effect = (
        lambda setup, kernel, collection: labeled(f'kernel {kernel}'))
    mocks.OrbnumFileProduct.side_effect = (
        lambda setup, kernel, misc, skc: labeled(f'orbnum {kernel}'))
    mocks.MetaKernelProduct.side_effect = (
        lambda setup, kernel, collection, user_input: labeled(
            f'meta-kernel {kernel}'))

    # An inventory takes the name of the collection it lists.
    for inventory in (mocks.InventoryPDS3Product, mocks.InventoryPDS4Product):
        inventory.side_effect = (
            lambda setup, collection: labeled(f'{collection.name} inventory'))
    mocks.DocumentCollection.return_value.name = 'document'

    # The pipeline only builds the document inventory for a generated spiceds.
    mocks.SpicedsProduct.side_effect = (
        lambda setup, collection: labeled('spiceds', generated=True))
    mocks.ReadmeProduct.side_effect = (
        lambda setup, bundle: labeled('readme'))
    mocks.ChecksumProduct.side_effect = (
        lambda *args, **kwargs: labeled('checksum'))


def _registered(mocks: SimpleNamespace) -> list:
    """Return the products given to the run state, in the order received."""
    register_product = mocks.RunState.return_value.register_product
    return [call[0][0] for call in register_product.call_args_list]


class TestRegistrationOrder:
    # The File List and the Checksum Registry follow the order in which the
    # run state receives the products.

    @pytest.mark.parametrize('pds_version, kernels, documents, expected', [
        pytest.param(
            '4',
            ['maven_2024.bc', 'maven_2024.orb', 'maven_2024.bsp'],
            [],
            ['kernel maven_2024.bc',
             'orbnum maven_2024.orb',
             'kernel maven_2024.bsp',
             'meta-kernel maven_v01.tm',
             'spice_kernels inventory',
             'spiceds',
             'document inventory',
             'checksum',
             'miscellaneous inventory',
             'checksum',
             'miscellaneous inventory',
             'miscellaneous inventory',
             'readme',
             'checksum'],
            id='pds4'),
        pytest.param(
            '3',
            ['maven_2024.bc', 'maven_2024.bsp'],
            ['document aareadme.txt', 'document release.cat'],
            ['kernel maven_2024.bc',
             'kernel maven_2024.bsp',
             'meta-kernel maven_v01.tm',
             'spice_kernels inventory',
             'document aareadme.txt',
             'document release.cat',
             'checksum'],
            id='pds3'),
    ])
    def test_products_registered_once_in_generation_order(
            self, mocks, pds_version, kernels, documents, expected) -> None:
        """A run with every kind of product gives each one to the run state
        exactly once, in the order it was generated.

        In PDS4 the two past releases bring their own checksum, each followed
        by the miscellaneous inventory of that release. In PDS3 the new
        documents come between the kernels inventory and the checksum.
        """

        # Every product class returns its own labeled product, so the order
        # and any repetition can be told apart.
        _track_products(mocks)

        # A run with a kernel list, one meta-kernel and an updated kernels
        # collection. The two past releases only matter to PDS4 and the
        # documents only to PDS3, so each version ignores the other's.
        mocks.Setup.return_value.pds_version = pds_version
        mocks.Setup.return_value.increment = True
        mocks.isdir.return_value = False
        mocks.Bundle.return_value.history = {
            'release_01': ('data', 'label'), 'release_02': ('data2', 'label2')}
        mocks.ReleasePlan.return_value.kernel_list = kernels
        skc = mocks.SpiceKernelsCollection.return_value
        skc.updated = True
        skc.determine_meta_kernels.return_value = {'maven_v01.tm': None}
        document_collection = mocks.DocumentCollection.return_value
        document_collection.get_pds3_documents.return_value = [
            MagicMock(registered_as=label) for label in documents]

        # Run the whole pipeline.
        run_pipeline(_args())

        # The run state got the products in the expected order.
        registered = _registered(mocks)
        assert [p.registered_as for p in registered] == expected

        # None of them was given twice.
        assert len({id(p) for p in registered}) == len(registered)


# ---------------------------------------------------------------------------
# Phase 11 – Staging recap + copy
# ---------------------------------------------------------------------------

class TestPhase11StagingRecapAndCopy:
    # Phase 11 – Staging recap and bundle copy
    # bundle.files_in_staging() is called to log the full contents of the staging
    # area before anything is moved. The 'staging' faucet stops the pipeline here
    # via finish_execution(), leaving all products in staging for manual review.
    # On a full run, bundle.copy_to_bundle() transfers the staged products to the
    # final bundle directory. The 'bundle' faucet then stops the pipeline via
    # finish_execution() after the copy, skipping the final validation step.

    def test_files_in_staging_called(self, mocks):
        # Staging contents are listed before products are copied to the bundle area.
        run_pipeline(_args())
        mocks.Bundle.return_value.files_in_staging.assert_called_once()

    def test_finish_execution_called_when_faucet_is_staging(self, mocks):
        # faucet='staging' stops the pipeline with a clean shutdown after staging.
        run_pipeline(_args(faucet='staging'))
        mocks.finish_execution.assert_called_once_with(
            mocks.Setup.return_value, mocks.RunState.return_value,
            mocks.Log.return_value
        )

    def test_copy_to_bundle_not_called_when_faucet_is_staging(self, mocks):
        # The bundle copy is skipped when the pipeline exits at the staging faucet.
        run_pipeline(_args(faucet='staging'))
        mocks.Bundle.return_value.copy_to_bundle.assert_not_called()

    def test_copy_to_bundle_called_on_full_run(self, mocks):
        # Products are copied to the bundle area on a full run.
        run_pipeline(_args())
        mocks.Bundle.return_value.copy_to_bundle.assert_called_once()

    def test_finish_execution_called_when_faucet_is_bundle(self, mocks):
        # faucet='bundle' stops the pipeline with a clean shutdown after the bundle copy.
        run_pipeline(_args(faucet='bundle'))
        mocks.finish_execution.assert_called_once_with(
            mocks.Setup.return_value, mocks.RunState.return_value,
            mocks.Log.return_value
        )

    def test_bundle_validate_not_called_when_faucet_is_bundle(self, mocks):
        # Final validation is skipped when the pipeline exits at the bundle faucet.
        run_pipeline(_args(faucet='bundle'))
        mocks.Bundle.return_value.validate.assert_not_called()


# ---------------------------------------------------------------------------
# Phase 12 – Final validation
# ---------------------------------------------------------------------------

class TestPhase12FinalValidation:
    # Phase 12 – Final validation and shutdown
    # For PDS4, bundle.validate() cross-checks the bundle history against the
    # generated checksum files to detect any inconsistencies introduced during
    # the run. This call is skipped entirely for PDS3. The pipeline then iterates
    # over spice_kernels_collection.product and calls validate() on every item
    # that is an instance of MetaKernelProduct, verifying that each meta-kernel
    # references only kernels that are present in the archive. Finally,
    # finish_execution(setup, log) is called unconditionally as the last action
    # of a complete pipeline run, closing the log and writing the run summary.

    def test_bundle_validate_called_for_pds4(self, mocks):
        # Bundle history is validated against checksum files for PDS4 archives.
        run_pipeline(_args())
        mocks.Bundle.return_value.validate.assert_called_once()

    def test_bundle_validate_not_called_for_pds3(self, mocks):
        # Bundle history validation is skipped for PDS3 archives.
        mocks.Setup.return_value.pds_version = '3'
        run_pipeline(_args())
        mocks.Bundle.return_value.validate.assert_not_called()

    def test_meta_kernel_validate_called_for_mk_product(self, mocks_no_mk):
        # A MetaKernelProduct in the collection has validate() called on it.
        mk_instance = MagicMock(spec=MetaKernelProduct)
        mk_instance.name = 'maven_v01.tm'
        mocks_no_mk.SpiceKernelsCollection.return_value.product = [mk_instance]

        run_pipeline(_args())

        mk_instance.validate.assert_called_once()

    def test_non_meta_kernel_product_not_validated(self, mocks_no_mk):
        # Products that are not MetaKernelProduct instances are not validated.
        plain_product = MagicMock()
        mocks_no_mk.SpiceKernelsCollection.return_value.product = [plain_product]

        run_pipeline(_args())

        plain_product.validate.assert_not_called()

    def test_validate_called_for_each_mk_in_collection(self, mocks_no_mk):
        # validate() is called once per MetaKernelProduct in the collection.
        mk1 = MagicMock(spec=MetaKernelProduct)
        mk1.name = 'maven_v01.tm'
        mk2 = MagicMock(spec=MetaKernelProduct)
        mk2.name = 'maven_v02.tm'
        mocks_no_mk.SpiceKernelsCollection.return_value.product = [mk1, mk2]

        run_pipeline(_args())

        mk1.validate.assert_called_once()
        mk2.validate.assert_called_once()

    def test_finish_execution_called_at_end_of_full_run(self, mocks):
        # finish_execution is the last call in a complete pipeline run.
        run_pipeline(_args())
        mocks.finish_execution.assert_called_once_with(
            mocks.Setup.return_value, mocks.RunState.return_value,
            mocks.Log.return_value
        )

    def test_finish_execution_receives_log_instance(self, mocks):
        # The log instance (not the class) is passed to finish_execution.
        run_pipeline(_args())
        _, _, log_arg = mocks.finish_execution.call_args[0]
        assert log_arg is mocks.Log.return_value

    def test_pipeline_shares_one_run_state_with_every_step(self, mocks):
        """A full run builds a single RunState and hands that same object to
        every log_step call, so the step counter advances across the run."""

        # Run a complete pipeline with every collaborator mocked.
        run_pipeline(_args())

        # Take the RunState received by each log_step call.
        received = [call.args[1] for call in mocks.log_step.call_args_list]

        # Only one RunState was built and all the steps used it.
        mocks.RunState.assert_called_once_with()
        assert received
        assert all(state is mocks.RunState.return_value for state in received)


# ---------------------------------------------------------------------------
# Phase 13 - NPBError -> handle_npb_error routing
# ---------------------------------------------------------------------------

# Real utils.files failures, used as triggers by TestNPBErrorHandling. Each one
# makes a genuine call fail, so the NPBError comes from the actual function.
# They all take tmp_path so the test can call them the same way, even though
# not every one needs it.
def _invalid_eol(tmp_path):
    files.add_carriage_return("line", "bad")


def _bad_eol_in_config(tmp_path):
    kernel = tmp_path / "kernel.tf"
    kernel.write_text("text\n")
    files.check_eol(kernel, "bad")


def _meta_kernel_without_kernels(tmp_path):
    mk = tmp_path / "empty.tm"
    mk.write_text("KPL/MK\n\\begindata\nKERNELS_TO_LOAD = (\n)\n")
    files.mk_to_list(str(mk))


class TestNPBErrorHandling:
    # run_pipeline wraps its body in two broad try/except blocks: Block A
    # around Setup() construction alone, Block B around everything from
    # Log() construction to the end. Both catch NPBError and forward it to
    # the *real* handle_npb_error (not mocked here). Block B's handler
    # performs cleanup -- writes the file list and checksum registry, removes
    # template files, clears the SPICE kernel pool -- and then always raises
    # NPBError with the same message; Block A's handler skips cleanup
    # entirely since no setup instance exists yet. Each parametrized case
    # below forces one Block-B call site to raise NPBError and asserts both
    # that cleanup ran and that the re-raised NPBError carries the original
    # message. The table covers every product, collection, label, and
    # setup.py call site in npb.py that can raise NPBError -- every class
    # under classes/ migrated to `raise NPBError(...)` has at least one
    # routing case here. Three call sites need their own dedicated test
    # instead of a table row, because they're only reached with non-default
    # args mutually exclusive with the args the table's cases share:
    # ReleasePlan.read_plan() and KernelList.read_list() (both need a
    # non-default `args.plan`/`args.kerlist`), and Setup() construction
    # itself (Block A's no-setup case).
    # test_error_from_files_function_is_handled_once goes the other way: it
    # triggers real utils.files failures instead of invented ones, to check
    # they take this same route and are logged only once.

    @staticmethod
    def _apply_overrides(mocks, overrides):
        for path, value in overrides.items():
            *attrs, last = path.split('.')
            target = mocks
            for attr in attrs:
                target = getattr(target, attr)
            setattr(target, last, value)

    @staticmethod
    def _resolve(mocks, dotted_path):
        # Walks a dotted path off `mocks` (e.g. "ChecksumProduct" for a
        # construction-site failure, or "ChecksumProduct.return_value.generate"
        # for a failure in a call on the constructed instance) and returns the
        # mock at the end of it, so the caller can set .side_effect on it.
        target = mocks
        for attr in dotted_path.split('.'):
            target = getattr(target, attr)
        return target

    # Each case: (dotted attribute overrides on `mocks`, dotted mock attribute
    # to fail (resolved via `_resolve`, e.g. a bare class name for a
    # construction-site failure, or "ChecksumProduct.return_value.generate"
    # for a failure in a call on the constructed instance), expected message).
    @pytest.mark.parametrize('overrides, target_attr, message', [
        pytest.param(
            {'ReleasePlan.return_value.kernel_list': ['maven_2024.orb']},
            'OrbnumFileProduct', 'boom orbnum', id='orbnum_file_product',
        ),
        pytest.param(
            {'ReleasePlan.return_value.kernel_list': ['maven_2024.bc']},
            'SpiceKernelProduct', 'boom kernel', id='spice_kernel_product',
        ),
        pytest.param(
            {'SpiceKernelsCollection.return_value.determine_meta_kernels.return_value': {'maven_v01.tm': None}},
            'MetaKernelProduct', 'boom mk', id='meta_kernel_product',
        ),
        pytest.param(
            {'SpiceKernelsCollection.return_value.updated': True},
            'InventoryPDS4Product', 'boom skc inventory', id='skc_inventory',
        ),
        # Same site as above, built under PDS3, where the pipeline picks the
        # PDS3 class instead.
        pytest.param(
            {
                'Setup.return_value.pds_version': '3',
                'SpiceKernelsCollection.return_value.updated': True,
            },
            'InventoryPDS3Product', 'boom skc pds3 inventory',
            id='skc_pds3_inventory',
        ),
        pytest.param({}, 'SpicedsProduct', 'boom spiceds', id='spiceds_product'),
        pytest.param(
            {'SpicedsProduct.return_value.generated': True},
            'InventoryPDS4Product', 'boom doc inventory', id='doc_inventory',
        ),
        pytest.param(
            {
                'Setup.return_value.increment': True,
                'isdir.return_value': False,
                'Bundle.return_value.history': {'release_01': ('data', 'label')},
            },
            'ChecksumProduct', 'boom checksum backfill', id='release_checksum_backfill',
        ),
        pytest.param(
            {
                'Setup.return_value.increment': True,
                'isdir.return_value': False,
                'Bundle.return_value.history': {'release_01': ('data', 'label')},
            },
            'InventoryPDS4Product', 'boom release misc inventory', id='release_misc_inventory',
        ),
        pytest.param({}, 'ChecksumProduct', 'boom checksum misc', id='misc_checksum'),
        pytest.param({}, 'InventoryPDS4Product', 'boom misc inventory', id='misc_inventory'),
        pytest.param({}, 'ReadmeProduct', 'boom readme', id='readme_product'),
        pytest.param(
            {'Setup.return_value.pds_version': '3'},
            'ChecksumProduct', 'boom checksum pds3', id='pds3_checksum',
        ),
        # The four sites below are not construction calls but post-construction
        # calls on an already-built ChecksumProduct (.generate()/.set_coverage()),
        # which previously sat outside any try/except NPBError. Failing them
        # exercises the same routing via the dotted
        # "ChecksumProduct.return_value.<method>" path.
        pytest.param(
            {
                'Setup.return_value.increment': True,
                'isdir.return_value': False,
                'Bundle.return_value.history': {'release_01': ('data', 'label')},
            },
            'ChecksumProduct.return_value.generate', 'boom release checksum generate',
            id='release_checksum_generate',
        ),
        pytest.param(
            {}, 'ChecksumProduct.return_value.set_coverage', 'boom checksum set_coverage',
            id='misc_checksum_set_coverage',
        ),
        pytest.param(
            {}, 'ChecksumProduct.return_value.generate', 'boom checksum generate',
            id='misc_checksum_generate',
        ),
        pytest.param(
            {'Setup.return_value.pds_version': '3'},
            'ChecksumProduct.return_value.generate', 'boom checksum pds3 generate',
            id='pds3_checksum_generate',
        ),
        # ReleasePlan.write_plan() is called with the default args (no
        # kerlist, no .plan file), so it needs no extra overrides to be
        # reached -- unlike read_plan(), which needs args.plan set to a
        # .plan path and is covered separately below.
        pytest.param(
            {}, 'ReleasePlan.return_value.write_plan', 'boom write_plan',
            id='release_plan_write_plan',
        ),
        # The sites below were migrated to `raise NPBError(...)` after this
        # table was first written, and never got a row: label construction,
        # KernelList, SpiceKernelsCollection
        # (collection_kernels.py's own class), and Bundle. Bundle.validate()
        # covers both of its private helpers, _check_times() and
        # _validate_history() -- both are called from validate() with Bundle
        # fully mocked here, so there is no way to tell them apart at this
        # boundary; one row stands for both.
        pytest.param(
            {'ReleasePlan.return_value.kernel_list': ['maven_2024.bc']},
            'SpiceKernelPDS4Label', 'boom spice kernel label', id='spice_kernel_label',
        ),
        pytest.param(
            {
                'Setup.return_value.pds_version': '3',
                'ReleasePlan.return_value.kernel_list': ['maven_2024.bc'],
            },
            'SpiceKernelPDS3Label', 'boom spice kernel pds3 label', id='spice_kernel_pds3_label',
        ),
        # PDS4Label's __init__/get_missions/get_observers/get_targets carry
        # the raise sites; every PDS4 label class inherits them, so each is
        # an equally valid NPBError source. PDS3Label does not share them --
        # it only overrides _eol() -- so InventoryPDS3Label and
        # ChecksumPDS3Label can never actually raise NPBError and get no row
        # here (SpiceKernelPDS3Label is the one exception, with its own
        # separate raise site). Several PDS4 classes (InventoryPDS4Label,
        # ChecksumPDS4Label) are built at more than one call site in npb.py;
        # each row below is one representative construction, reached via the
        # same overrides already used by the corresponding *product*-level
        # row above, not full per-call-site parity.
        # One orbnum kernel in the release, so its label build is the only one that happens.
        pytest.param(
            {'ReleasePlan.return_value.kernel_list': ['maven_2024.orb']},
            'OrbnumFilePDS4Label', 'boom orbnum label', id='orbnum_label',
        ),
        # One meta-kernel is determined, so its label build is the only one that happens.
        pytest.param(
            {'SpiceKernelsCollection.return_value.determine_meta_kernels.return_value': {'maven_v01.tm': None}},
            'MetaKernelPDS4Label', 'boom mk label', id='meta_kernel_label',
        ),
        # Default run: the SKC and document inventories are both skipped, so
        # the current release's own miscellaneous inventory is the only one built.
        pytest.param({}, 'InventoryPDS4Label', 'boom misc inventory label', id='misc_inventory_label'),
        # Forces the SKC inventory to be built under PDS3: generate_dsindex_files()
        # runs right after the PDS3 label is assigned, copying index.lbl --
        # this is a separate call from the InventoryPDS3Product construction
        # itself, and (unlike the label) it does have its own raise site.
        pytest.param(
            {
                'Setup.return_value.pds_version': '3',
                'SpiceKernelsCollection.return_value.updated': True,
            },
            'InventoryPDS3Product.return_value.generate_dsindex_files',
            'boom generate_dsindex_files', id='skc_inventory_generate_dsindex_files',
        ),
        # Forces the "spiceds file changed" branch, so the document gets
        # labeled instead of being skipped as unchanged.
        pytest.param(
            {'SpicedsProduct.return_value.generated': True},
            'DocumentPDS4Label', 'boom doc label', id='doc_label',
        ),
        # Default run: the bundle's own label is always built, right after the readme.
        pytest.param({}, 'BundlePDS4Label', 'boom bundle label', id='bundle_label'),
        # Default run: no backfill for past releases, so the current
        # release's own checksum is the only one labeled.
        pytest.param({}, 'ChecksumPDS4Label', 'boom misc checksum label', id='misc_checksum_label'),
        # No row for ChecksumPDS3Label: like InventoryPDS3Label above, it
        # inherits from PDS3Label, which has no raise sites of its own, so
        # it can never actually raise NPBError.
        pytest.param({}, 'KernelList', 'boom kernel_list construction', id='kernel_list_construction'),
        pytest.param(
            {}, 'KernelList.return_value.write_list', 'boom write_list',
            id='kernel_list_write_list',
        ),
        pytest.param(
            {}, 'KernelList.return_value.check_products', 'boom check_products',
            id='kernel_list_check_products',
        ),
        pytest.param(
            {}, 'SpiceKernelsCollection.return_value.determine_meta_kernels',
            'boom determine_meta_kernels', id='skc_determine_meta_kernels',
        ),
        pytest.param(
            {}, 'SpiceKernelsCollection.return_value.validate', 'boom skc validate',
            id='skc_validate',
        ),
        pytest.param({}, 'Bundle', 'boom bundle construction', id='bundle_construction'),
        pytest.param(
            {}, 'Bundle.return_value.validate', 'boom bundle validate',
            id='bundle_validate',
        ),
        # Configuration validation runs right after the log is attached to
        # set up, before anything else in the run -- this is distinct from
        # Setup() construction itself (Block A, covered by its own dedicated
        # test below).
        pytest.param(
            {}, 'Setup.return_value.check_configuration', 'boom check_configuration',
            id='setup_check_configuration',
        ),
        # Kernel loading runs once, before any product in the release is built.
        pytest.param(
            {}, 'Setup.return_value.load_kernels', 'boom load_kernels',
            id='setup_load_kernels',
        ),
    ])
    def test_npb_error_is_routed_to_handle_npb_error(self, mocks, overrides, target_attr, message):
        self._apply_overrides(mocks, overrides)
        self._resolve(mocks, target_attr).side_effect = NPBError(message)
        args = _args()

        with pytest.raises(NPBError, match=message):
            run_pipeline(args)

        setup = mocks.Setup.return_value
        run_state = mocks.RunState.return_value
        run_state.write_file_list.assert_called_once_with(setup)
        run_state.write_checksum_registry.assert_called_once_with(setup)

    def test_npb_error_from_release_plan_read_plan_is_routed_to_handle_npb_error(self, mocks):
        # read_plan() is only reached when args.plan is set to a .plan path
        # (kerlist absent), so it can't be folded into the parametrize table
        # above, which relies on the default args() reaching write_plan()
        # instead.
        mocks.ReleasePlan.return_value.read_plan.side_effect = NPBError('boom read_plan')
        args = _args(plan='mission_release_01.plan')

        with pytest.raises(NPBError, match='boom read_plan'):
            run_pipeline(args)

        setup = mocks.Setup.return_value
        run_state = mocks.RunState.return_value
        run_state.write_file_list.assert_called_once_with(setup)
        run_state.write_checksum_registry.assert_called_once_with(setup)

    def test_npb_error_from_kernel_list_read_list_is_routed_to_handle_npb_error(self, mocks):
        # read_list() is only reached when args.kerlist is set, which is
        # mutually exclusive with write_list() (the case covered by the
        # 'kernel_list_write_list' row above), so it needs the same
        # dedicated-test treatment as ReleasePlan.read_plan() above.
        mocks.KernelList.return_value.read_list.side_effect = NPBError('boom read_list')
        args = _args(kerlist='mission_release_01.kernel_list')

        with pytest.raises(NPBError, match='boom read_list'):
            run_pipeline(args)

        setup = mocks.Setup.return_value
        run_state = mocks.RunState.return_value
        run_state.write_file_list.assert_called_once_with(setup)
        run_state.write_checksum_registry.assert_called_once_with(setup)

    # fragment is the part of each message that doesn't include the temp path,
    # which changes on every run.
    @pytest.mark.parametrize('trigger, fragment', [
        pytest.param(_invalid_eol, 'Invalid EOL requested',
                     id='add_carriage_return'),
        pytest.param(_bad_eol_in_config, 'Incorrect EOL in configuration',
                     id='check_eol'),
        pytest.param(_meta_kernel_without_kernels, 'No kernels present',
                     id='mk_to_list'),
    ])
    def test_error_from_files_function_is_handled_once(
            self, mocks, tmp_path, caplog, trigger, fragment):
        # A real utils.files failure raised inside the main try block must
        # reach the real handle_npb_error along with the run's setup, and be
        # logged exactly once. check_products() runs inside that block, so a
        # failure there takes the same route as one inside the real classes.
        mocks.KernelList.return_value.check_products.side_effect = (
            lambda: trigger(tmp_path))

        args = _args()
        with caplog.at_level(logging.ERROR), \
                pytest.raises(NPBError, match=fragment) as raised:
            run_pipeline(args)

        setup = mocks.Setup.return_value
        run_state = mocks.RunState.return_value
        run_state.write_file_list.assert_called_once_with(setup)
        run_state.write_checksum_registry.assert_called_once_with(setup)
        errors = [r.getMessage() for r in caplog.records
                  if r.levelno == logging.ERROR]
        assert errors == [f"-- {raised.value}"]

    def test_npb_error_from_setup_construction_is_routed_without_setup(self, mocks):
        # Setup() itself failing is a special case (Block A): there is no
        # setup instance yet, so handle_npb_error is called with no `setup`
        # kwarg and no cleanup (write_file_list/write_checksum_registry) is
        # attempted. No RunState exists either, since it is built right after
        # the setup. Log must never be constructed either, since it depends
        # on a successfully-built setup.
        mocks.Setup.side_effect = NPBError('boom setup')
        args = _args()

        with pytest.raises(NPBError, match='boom setup'):
            run_pipeline(args)

        mocks.Log.assert_not_called()
        mocks.RunState.assert_not_called()

    def test_npb_internal_error_is_not_routed_to_handle_npb_error(self, mocks):
        # NPBInternalError is a sibling of NPBError, not a subclass, so neither
        # of run_pipeline's two `except NPBError` blocks (Block A around
        # Setup(), Block B around everything else) can catch it. It must
        # propagate straight out of run_pipeline uncaught, and none of Block B's
        # cleanup (write_file_list/write_checksum_registry) should run -- unlike
        # every NPBError-routed case above.
        mocks.BundlePDS4Label.side_effect = NPBInternalError('bundle label is broken')
        args = _args()

        with pytest.raises(NPBInternalError, match='NPB bug: bundle label is broken'):
            run_pipeline(args)

        run_state = mocks.RunState.return_value
        run_state.write_file_list.assert_not_called()
        run_state.write_checksum_registry.assert_not_called()


# ---------------------------------------------------------------------------
# Label registration
# ---------------------------------------------------------------------------

class TestLabelRegistration:
    """The pipeline, not the labels, adds each label to the run file list."""

    @pytest.mark.parametrize('pds_version', ['3', '4'])
    def test_every_label_written_is_registered_once_and_in_order(
            self, mocks, pds_version: str) -> None:
        """Each path write_label returns reaches the run state exactly once,
        in the order the labels were written."""

        mocks.Setup.return_value.pds_version = pds_version
        mocks.ReleasePlan.return_value.kernel_list = ['maven_2024.bsp']

        # Every label class hands out a unique path, in the order the labels
        # are written, so a skipped, repeated or reordered registration shows.
        written = []

        def write_label() -> str:
            written.append(f'label_{len(written)}')
            return written[-1]

        label_classes = [getattr(mocks, name) for name in _PATCH_TARGETS
                         if name.endswith('Label')]
        for label_class in label_classes:
            label_class.return_value.write_label.side_effect = write_label

        run_pipeline(_args())

        registered = [
            call.args[0] for call in
            mocks.RunState.return_value.register_label_file.call_args_list]

        # The run writes several labels, and all of them are registered.
        assert len(written) > 1
        assert registered == written
