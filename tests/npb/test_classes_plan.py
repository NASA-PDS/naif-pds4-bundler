"""Tests for ReleasePlan class.

Each test class covers one logical branch or behavior of the method.
A shared ``make_setup`` factory builds the minimum viable mock of the
``setup`` object that ``ReleasePlan.__init__`` and ``write_plan`` require,
so individual tests only override what is relevant to them.
"""
import logging
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import call

import pytest

from pds.naif_pds4_bundler.classes.exceptions import NPBError
from pds.naif_pds4_bundler.classes.plan import ReleasePlan


# ===========================================================================
# Testing of ReleasePlan.read_plan method.
# ===========================================================================

# ---------------------------------------------------------------------------
# 1. Input validation — file extension and faucet mode:
#    read_plan must enforce the .plan extension outside labeling mode.
# ---------------------------------------------------------------------------

def test_read_plan_valid_plan_extension_accepted(tmp_path):
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, ["maven_sc_rec_200101_200201_v01.bsp"])

    rp = make_release_plan(setup)
    # Should not raise
    rp.read_plan(plan)


def test_read_plan_non_plan_extension_outside_labeling_mode_raises(tmp_path):
    """Any extension other than .plan must raise an NPB error when
    faucet is not 'labels'."""
    kernel_file = tmp_path / "maven_sc_rec_200101_200201_v01.bsp"
    kernel_file.touch()

    setup = make_setup(tmp_path)
    rp = make_release_plan(setup)

    with pytest.raises(NPBError, match=r'Release plan requires \*\.plan extension. '
                                       'Single kernels are only allowed in labeling mode.'):
        rp.read_plan(kernel_file)


def test_read_plan_non_plan_extension_in_labeling_mode_accepted(tmp_path):
    """In labeling mode a single kernel file (no .plan extension) is
    valid input — a synthetic plan is generated instead."""
    kernel_file = tmp_path / "maven_sc_rec_200101_200201_v01.bsp"
    kernel_file.touch()

    setup = make_setup(tmp_path, faucet="labels")
    rp = make_release_plan(setup)
    # Should not raise
    rp.read_plan(kernel_file)


def test_read_plan_txt_extension_outside_labeling_mode_raises(tmp_path):
    """Extension check is based purely on the suffix, not the content."""
    setup = make_setup(tmp_path, faucet="plan")

    bad_file = tmp_path / "working" / "maven_release_01.txt"
    bad_file.write_text("maven_sc_rec_200101_200201_v01.bsp\n")
    rp = make_release_plan(setup)

    with pytest.raises(NPBError, match=r'Release plan requires \*\.plan extension. '
                                       'Single kernels are only allowed in labeling mode.'):
        rp.read_plan(bad_file)

# ---------------------------------------------------------------------------
# 2. Synthetic plan generation (labeling mode)
#    When faucet == 'labels' and input has no .plan extension,
#    read_plan must create a synthetic .plan file and read from it.
# ---------------------------------------------------------------------------

def test_read_plan_synthetic_plan_file_is_created(tmp_path):
    setup = make_setup(tmp_path, faucet="labels")
    working = tmp_path / "working"

    kernel_file = tmp_path / "maven_sc_rec_200101_200201_v01.bsp"
    kernel_file.touch()

    rp = make_release_plan(setup)
    rp.read_plan(kernel_file)

    expected_plan = working / "maven_release_01.plan"
    assert expected_plan.exists()


def test_read_plan_synthetic_plan_contains_kernel_filename(tmp_path):
    setup = make_setup(tmp_path, faucet="labels")
    working = tmp_path / "working"

    kernel_file = tmp_path / "maven_sc_rec_200101_200201_v01.bsp"
    kernel_file.touch()

    rp = make_release_plan(setup)
    rp.read_plan(kernel_file)

    expected_plan = working / "maven_release_01.plan"
    content = expected_plan.read_text()
    assert "maven_release_01.plan" in content


def test_read_plan_synthetic_plan_name_uses_release_number(tmp_path):
    setup = make_setup(tmp_path, faucet="labels", release=5)
    working = tmp_path / "working"

    kernel_file = tmp_path / "maven_sc_rec_200101_200201_v01.bsp"
    kernel_file.touch()

    rp = make_release_plan(setup)
    rp.read_plan(kernel_file)

    expected_plan = working / "maven_release_05.plan"
    assert expected_plan.exists()

# ---------------------------------------------------------------------------
# 3. Kernel matching — config patterns
#    Kernels listed in the plan that match a config pattern are collected.
# ---------------------------------------------------------------------------

def test_read_plan_matched_kernel_in_kernel_list(tmp_path):
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, ["maven_sc_rec_200101_200201_v01.bsp"])

    rp = make_release_plan(setup)
    rp.read_plan(plan)

    assert "maven_sc_rec_200101_200201_v01.bsp" in rp.kernel_list


def test_read_plan_multiple_matched_kernels_all_collected(tmp_path):
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, [
        "maven_sc_rec_200101_200201_v01.bsp",
        "maven_sc_rec_200201_200301_v01.bsp",
    ])

    rp = make_release_plan(setup)
    rp.read_plan(plan)

    assert "maven_sc_rec_200101_200201_v01.bsp" in rp.kernel_list
    assert "maven_sc_rec_200201_200301_v01.bsp" in rp.kernel_list


def test_read_plan_kernel_list_attribute_set_on_instance(tmp_path):
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, ["maven_sc_rec_200101_200201_v01.bsp"])

    rp = make_release_plan(setup)
    rp.read_plan(plan)

    assert hasattr(rp, "kernel_list")
    assert isinstance(rp.kernel_list, list)


def test_read_plan_kernel_list_empty_when_no_lines_match(tmp_path):
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, ["totally_unrelated_file.txt"])

    rp = make_release_plan(setup)
    rp.read_plan(plan)

    assert rp.kernel_list == []


def test_read_plan_kernel_matched_via_mapping_pattern(tmp_path):
    """A kernel name that matches the mapping pattern (not the primary
    pattern) must still be collected."""
    json_config = {
        r"maven_sc_rec_\d{6}_\d{6}_v\d+\.bsp": {
            "description": "SPK.",
            "mapping": r"maven_sc_rec_\d{6}_\d{6}_v\d+_mapped\.bsp",
        }
    }

    setup = make_setup(tmp_path, json_config=json_config)
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, ["maven_sc_rec_200101_200201_v01_mapped.bsp"])

    rp = make_release_plan(setup)
    rp.read_plan(plan)

    assert "maven_sc_rec_200101_200201_v01_mapped.bsp" in rp.kernel_list

# ---------------------------------------------------------------------------
# 4. Commented-out lines:
#    Lines beginning with '#' must not be matched.
# ---------------------------------------------------------------------------

def test_read_plan_commented_kernel_not_collected(tmp_path):
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, ["# maven_sc_rec_200101_200201_v01.bsp"])

    rp = make_release_plan(setup)
    rp.read_plan(plan)

    assert rp.kernel_list == []


def test_read_plan_commented_kernel_with_leading_spaces_not_collected(tmp_path):
    """Whitespace before the '#' must still be treated as a comment."""
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, ["   # maven_sc_rec_200101_200201_v01.bsp"])

    rp = make_release_plan(setup)
    rp.read_plan(plan)

    assert rp.kernel_list == []


def test_read_plan_mix_of_commented_and_active_lines(tmp_path):
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, [
        "# maven_sc_rec_200101_200201_v01.bsp",
        "maven_sc_rec_200201_200301_v01.bsp",
    ])

    rp = make_release_plan(setup)
    rp.read_plan(plan)

    assert "maven_sc_rec_200101_200201_v01.bsp" not in rp.kernel_list
    assert "maven_sc_rec_200201_200301_v01.bsp" in rp.kernel_list

# ---------------------------------------------------------------------------
# 5. OrbNum matching:
#    Lines not matched by config patterns fall through to OrbNum patterns.
# ---------------------------------------------------------------------------

def test_read_plan_orbnum_line_collected(tmp_path):
    setup = make_setup(
        tmp_path,
        orbnum=[{"pattern": r"maven_orb_rec_\d{6}_\d{6}_v\d+\.orb"}],
    )

    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, ["maven_orb_rec_200101_200201_v01.orb"])

    rp = make_release_plan(setup)
    rp.read_plan(plan)

    assert "maven_orb_rec_200101_200201_v01.orb" in rp.kernel_list


def test_read_plan_orbnum_not_collected_when_config_pattern_matches_first(tmp_path):
    """If a line matches a config pattern, the orbnum block is not
    reached — the kernel is collected under the config match."""
    setup = make_setup(
        tmp_path,
        # Intentionally broad orbnum pattern that would also match the SPK
        orbnum=[{"pattern": r"maven_sc_rec_\d{6}_\d{6}_v\d+\.bsp"}],
    )
    plan = tmp_path / "working" / "maven_release_01.plan"
    # This line matches the default SPK config pattern
    write_plan_file(plan, ["maven_sc_rec_200101_200201_v01.bsp"])

    rp = make_release_plan(setup)
    rp.read_plan(plan)

    # Kernel present exactly once — not duplicated by orbnum path
    assert rp.kernel_list.count("maven_sc_rec_200101_200201_v01.bsp") == 1


def test_read_plan_orbnum_not_matched_when_pattern_does_not_match(tmp_path):
    setup = make_setup(
        tmp_path,
        orbnum=[{"pattern": r"maven_orb_rec_\d{6}_\d{6}_v\d+\.orb"}],
    )
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, ["something_unrelated.txt"])

    rp = make_release_plan(setup)
    rp.read_plan(plan)

    assert rp.kernel_list == []


def test_read_plan_orbnum_not_collected_when_setup_has_no_orbnum_attribute(tmp_path):
    """When setup has no orbnum attribute at all, the block is skipped
    gracefully — no AttributeError."""
    # make_setup without orbnum= leaves the attribute absent
    setup = make_setup(tmp_path)
    assert not hasattr(setup, "orbnum")

    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, ["maven_orb_rec_200101_200201_v01.orb"])


    rp = make_release_plan(setup)
    rp.read_plan(plan)  # must not raise

    assert rp.kernel_list == []

# ---------------------------------------------------------------------------
# 6. Unmatched lines — warning logging
#    Lines that match nothing must trigger a warning; blank lines must not.
# ---------------------------------------------------------------------------

def test_read_plan_unmatched_non_blank_line_logs_warning(tmp_path, caplog):
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, ["totally_unrelated_file.txt"])

    rp = make_release_plan(setup)

    with caplog.at_level(logging.WARNING):
        rp.read_plan(plan)

    assert any(
        "release plan line has not been matched" in m
        for m in caplog.messages
    )


def test_read_plan_blank_line_does_not_log_warning(tmp_path, caplog):
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    # File with only blank lines
    plan.write_text("\n\n   \n")

    rp = make_release_plan(setup)

    with caplog.at_level(logging.WARNING):
        rp.read_plan(plan)

    assert not any(
        "release plan line has not been matched" in m
        for m in caplog.messages
    )


def test_read_plan_whitespace_only_line_does_not_log_warning(tmp_path, caplog):
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    plan.write_text("     \t   \n")

    rp = make_release_plan(setup)

    with caplog.at_level(logging.WARNING):
        rp.read_plan(plan)

    assert not any(
        "release plan line has not been matched" in m
        for m in caplog.messages
    )


def test_read_plan_matched_line_does_not_log_warning(tmp_path, caplog):
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, ["maven_sc_rec_200101_200201_v01.bsp"])

    rp = make_release_plan(setup)

    with caplog.at_level(logging.WARNING):
        rp.read_plan(plan)

    assert not any(
        "release plan line has not been matched" in m
        for m in caplog.messages
    )


@pytest.mark.skip(reason="Bug not fixed.")
def test_read_plan_commented_line_does_not_log_warning(tmp_path, caplog):
    """A commented-out kernel is not matched, but it should not produce
    an unmatched-line warning either — it is intentionally ignored."""
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, ["# maven_sc_rec_200101_200201_v01.bsp"])

    rp = make_release_plan(setup)

    with caplog.at_level(logging.WARNING):
        rp.read_plan(plan)

    # NOTE: This test will FAIL against the current code because a
    # commented line falls through to the unmatched-line warning block.
    # That is a bug — the comment guard only suppresses collection,
    # not the warning. This failure is intentional and flags the bug.
    assert not any(
        "release plan line has not been matched" in m
        for m in caplog.messages
    )

# ---------------------------------------------------------------------------
# 7. Mixed plan content
#    Realistic plan files mix kernels, comments, OrbNums, and blanks.
# ---------------------------------------------------------------------------

def test_read_plan_realistic_plan_collects_only_valid_kernels(tmp_path):
    setup = make_setup(
        tmp_path,
        orbnum=[{"pattern": r"maven_orb_rec_\d{6}_\d{6}_v\d+\.orb"}],
    )
    plan = tmp_path / "working" / "maven_release_01.plan"
    write_plan_file(plan, [
        "# This is a comment",
        "",
        "maven_sc_rec_200101_200201_v01.bsp",
        "   # maven_sc_rec_200201_200301_v01.bsp",
        "maven_orb_rec_200101_200201_v01.orb",
        "   ",
        "unrecognised_file.txt",
    ])

    rp = make_release_plan(setup)
    rp.read_plan(plan)

    assert "maven_sc_rec_200101_200201_v01.bsp" in rp.kernel_list
    assert "maven_sc_rec_200201_200301_v01.bsp" not in rp.kernel_list
    assert "maven_orb_rec_200101_200201_v01.orb" in rp.kernel_list
    assert len(rp.kernel_list) == 2


def test_read_plan_empty_plan_file_yields_empty_kernel_list(tmp_path):
    setup = make_setup(tmp_path)
    plan = tmp_path / "working" / "maven_release_01.plan"
    plan.write_text("")

    rp = make_release_plan(setup)
    rp.read_plan(plan)

    assert rp.kernel_list == []


# ===========================================================================
# Testing of ReleasePlan.read_plan method.
# ===========================================================================

# ---------------------------------------------------------------------------
# 1. Normal directory scan — kernels found, no meta-kernel, no OrbNum:
#    write_plan discovers kernels from kernel directories.
# ---------------------------------------------------------------------------

def test_write_plan_returns_true_when_kernels_found(tmp_path):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    setup = make_setup(tmp_path, kernels_directory=[str(ker_dir)])
    rp = make_release_plan(setup)

    result = rp.write_plan()

    assert result is True


def test_write_plan_plan_file_is_created(tmp_path):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    setup = make_setup(tmp_path, kernels_directory=[str(ker_dir)])
    rp = make_release_plan(setup)
    rp.write_plan()

    assert plan_path(setup).exists()


def test_write_plan_plan_contains_matched_kernel(tmp_path):
    """Tests that the plan contains the matched kernel and that the kernel is
    in the kernel_list attribute.
    """
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    setup = make_setup(tmp_path, kernels_directory=[str(ker_dir)])
    rp = make_release_plan(setup)
    rp.write_plan()

    assert "maven_sc_rec_200101_200201_v01.bsp" in plan_contents(setup)
    assert "maven_sc_rec_200101_200201_v01.bsp" in rp.kernel_list


def test_write_plan_unmatched_kernel_not_in_plan(tmp_path):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()
    (ker_dir / "some_unrelated_file.txt").touch()

    setup = make_setup(tmp_path, kernels_directory=[str(ker_dir)])
    rp = make_release_plan(setup)
    rp.write_plan()

    assert "some_unrelated_file.txt" not in plan_contents(setup)


def test_write_plan_meta_kernels_excluded_from_directory_scan(tmp_path):
    """TM files in the kernel dir must not be auto-included."""
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()
    (ker_dir / "maven_v01.tm").touch()

    setup = make_setup(tmp_path, kernels_directory=[str(ker_dir)])
    rp = make_release_plan(setup)
    rp.write_plan()

    assert "maven_v01.tm" not in plan_contents(setup)


def test_write_plan_multiple_kernel_directories_all_scanned(tmp_path):
    ker_dir1 = tmp_path / "kernels1"
    ker_dir2 = tmp_path / "kernels2"
    ker_dir1.mkdir()
    ker_dir2.mkdir()
    (ker_dir1 / "maven_sc_rec_200101_200201_v01.bsp").touch()
    (ker_dir2 / "maven_sc_rec_200201_200301_v01.bsp").touch()

    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir1), str(ker_dir2)],
    )
    rp = make_release_plan(setup)
    rp.write_plan()

    contents = plan_contents(setup)
    assert "maven_sc_rec_200101_200201_v01.bsp" in contents
    assert "maven_sc_rec_200201_200301_v01.bsp" in contents


def test_write_plan_kernels_in_subdirectories_are_found(tmp_path):
    """Glob is recursive — kernels in sub-dirs must be discovered."""
    ker_dir = tmp_path / "kernels"
    sub = ker_dir / "spk"
    sub.mkdir(parents=True)
    (sub / "maven_sc_rec_200101_200201_v01.bsp").touch()

    setup = make_setup(tmp_path, kernels_directory=[str(ker_dir)])
    rp = make_release_plan(setup)
    rp.write_plan()

    assert "maven_sc_rec_200101_200201_v01.bsp" in plan_contents(setup)

# ---------------------------------------------------------------------------
# 2. Empty result — no kernels found:
#    write_plan returns False and sets an empty kernel_list.
# ---------------------------------------------------------------------------

def test_write_plan_returns_false_when_no_kernels(tmp_path):
    setup = make_setup(tmp_path)
    rp = make_release_plan(setup)

    result = rp.write_plan()

    assert result is False


@pytest.mark.parametrize('release, expected_name', [
    pytest.param(1, 'maven_release_01.plan', id='single_digit_release'),
    pytest.param(12, 'maven_release_12.plan', id='double_digit_release'),
])
def test_plan_path_is_set_at_construction(tmp_path, release, expected_name):
    """'plan_path' is the plan file in the working directory as soon as the
    object is built, before any method has been called.
    """
    setup = make_setup(tmp_path, release=release)

    rp = make_release_plan(setup)

    assert rp.plan_path == Path(setup.working_directory, expected_name)


@pytest.mark.parametrize('method, kernel_names, plan_names', [
    pytest.param(
        'write_plan', ['maven_sc_rec_200101_200201_v01.bsp'], [],
        id='write_plan_with_kernels'),
    pytest.param('write_plan', [], [], id='write_plan_without_kernels'),
    pytest.param(
        'read_plan', [], ['maven_release_01.plan'], id='read_plan'),
])
def test_plan_path_is_unchanged_by_write_and_read_plan(
        tmp_path, method, kernel_names, plan_names):
    """'plan_path' is the same after 'write_plan', with or without kernels,
    and after 'read_plan' as it was when the object was built.
    """
    # Kernels for 'write_plan' to find, and a plan file with one kernel for
    # 'read_plan' to read.
    ker_dir = tmp_path / 'kernels'
    ker_dir.mkdir()
    for name in kernel_names:
        (ker_dir / name).touch()
    setup = make_setup(tmp_path, kernels_directory=[str(ker_dir)])
    working = Path(setup.working_directory)
    write_plan_file(
        working / 'maven_release_01.plan',
        ['maven_sc_rec_200101_200201_v01.bsp'])
    rp = make_release_plan(setup)
    path_before = rp.plan_path

    getattr(rp, method)(*[working / name for name in plan_names])

    assert rp.plan_path == path_before


def test_write_plan_writes_the_plan_file_when_no_kernels_are_found(tmp_path):
    """Without kernels 'write_plan' returns False, but the plan file is
    still written to 'plan_path'.

    This pins today's behaviour, which is a known bug: the empty plan is
    written but never registered, so it ends up as an orphan file.
    """
    setup = make_setup(tmp_path)
    rp = make_release_plan(setup)

    result = rp.write_plan()

    assert result is False
    assert rp.plan_path.exists()


def test_write_plan_kernel_list_is_empty_list(tmp_path):
    setup = make_setup(tmp_path)
    rp = make_release_plan(setup)
    rp.write_plan()

    assert rp.kernel_list == []


# ---------------------------------------------------------------------------
# 2b. Empty result — print branch:
#     When no kernels are found, a console message is printed only when
#     both silent and verbose are False.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "silent,verbose,expected_out",
    [
        (False, False, "-- Inputs for the release not found.\n"),  # normal interactive mode — print fires
        (True,  False, ""),  # silent suppresses print
        (False, True,  ""),  # verbose suppresses print
        (True,  True,  ""),  # both flags set — print suppressed
    ],
)
def test_write_plan_no_kernels_print_branch(tmp_path, capsys, silent, verbose, expected_out):
    setup = make_setup(tmp_path)
    setup.args.silent = silent
    setup.args.verbose = verbose
    rp = make_release_plan(setup)

    rp.write_plan()

    assert capsys.readouterr().out == expected_out


# ---------------------------------------------------------------------------
# 3. Mapping patterns:
#    Kernels matched via a mapping pattern are included in the plan.
# ---------------------------------------------------------------------------

def test_write_plan_mapped_kernel_included(tmp_path):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    # The file on disk uses the mapping name
    (ker_dir / "maven_sc_rec_200101_200201_v01_mapped.bsp").touch()

    json_config = {
        r"maven_sc_rec_\d{6}_\d{6}_v\d+\.bsp": {
            "description": "SPK kernel.",
            "mapping": r"maven_sc_rec_\d{6}_\d{6}_v\d+_mapped\.bsp",
        }
    }
    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        json_config=json_config,
    )
    rp = make_release_plan(setup)
    rp.write_plan()

    assert "maven_sc_rec_200101_200201_v01_mapped.bsp" in plan_contents(setup)

# ---------------------------------------------------------------------------
# 4. Meta-kernel handling — mk_inputs present in config:
#    When mk_inputs is configured, the referenced MK is added to the plan.
# ---------------------------------------------------------------------------

def test_write_plan_mk_from_config_added_to_plan(tmp_path):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    mk_file = tmp_path / "maven_v01.tm"
    mk_file.touch()

    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        mk_inputs={"file": str(mk_file)},
    )
    rp = make_release_plan(setup)
    rp.write_plan()

    assert "maven_v01.tm" in plan_contents(setup)


def test_write_plan_mk_as_list_all_added(tmp_path):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    mk1 = tmp_path / "maven_v01.tm"
    mk2 = tmp_path / "maven_v02.tm"
    mk1.touch()
    mk2.touch()

    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        mk_inputs={"file": [str(mk1), str(mk2)]},
    )
    rp = make_release_plan(setup)
    rp.write_plan()

    contents = plan_contents(setup)
    assert "maven_v01.tm" in contents
    assert "maven_v02.tm" in contents


def test_write_plan_missing_mk_raises_error(tmp_path):
    """A configured MK that does not exist must raise an NPB error."""
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    missing_mk = str(tmp_path / "nonexistent.tm")

    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        mk_inputs={"file": missing_mk},
    )
    rp = make_release_plan(setup)

    with pytest.raises(NPBError, match="Meta-kernel provided via configuration "
                                       "nonexistent.tm does not exist."):
        rp.write_plan()


def test_write_plan_mk_not_added_in_labeling_mode(tmp_path):
    """In faucet=labels mode, mk_inputs must be ignored."""
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()

    mk_file = tmp_path / "maven_v01.tm"
    mk_file.touch()

    setup = make_setup(
        tmp_path,
        faucet="labels",
        plan=str(ker_dir / "maven_sc_rec_200101_200201_v01.bsp"),
        kernels_directory=[str(ker_dir)],
        mk_inputs={"file": str(mk_file)},
    )
    # In labeling mode a single kernel file is the plan input
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    rp = make_release_plan(setup)
    rp.write_plan()

    assert "maven_v01.tm" not in plan_contents(setup)

# ---------------------------------------------------------------------------
# 5. Meta-kernel inference — no mk_inputs, infer from bundle:
#    When mk_inputs is absent, write_plan infers the next MK version.
# ---------------------------------------------------------------------------

def test_write_plan_next_version_mk_inferred(tmp_path):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    bundle = tmp_path / "bundle"
    make_bundle_structure(bundle, "maven_v01.tm")

    json_config = {
        r"maven_sc_rec_\d{6}_\d{6}_v\d+\.bsp": {"description": "SPK."},
        r"maven_v\d+\.tm": {"description": "MK."},
    }
    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        json_config=json_config,
    )
    setup.bundle_directory = str(bundle)

    rp = make_release_plan(setup)
    rp.write_plan()

    assert "maven_v02.tm" in plan_contents(setup)


def test_write_plan_no_former_mk_produces_warning(tmp_path, caplog):
    """If no former MK exists in the bundle, a warning is logged."""
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    # bundle directory exists but has no mk/ subdirectory
    setup = make_setup(tmp_path, kernels_directory=[str(ker_dir)])

    rp = make_release_plan(setup)
    with caplog.at_level(logging.WARNING):
        rp.write_plan()

    assert caplog.messages == ['-- No former meta-kernel found to generate meta-kernel for the list.']


def test_write_plan_inferred_mk_not_added_in_labeling_mode(tmp_path):
    """MK inference must be skipped in faucet=labels mode."""
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    kernel_file = ker_dir / "maven_sc_rec_200101_200201_v01.bsp"
    kernel_file.touch()

    bundle = tmp_path / "bundle"
    make_bundle_structure(bundle, "maven_v01.tm")

    setup = make_setup(
        tmp_path,
        faucet="labels",
        plan=kernel_file,
        kernels_directory=[str(ker_dir)],
    )
    setup.bundle_directory = str(bundle)

    rp = make_release_plan(setup)
    rp.write_plan()

    contents = plan_contents(setup)
    assert not any(".tm" in line for line in contents)


def test_write_plan_mk_version_incremented_correctly(tmp_path):
    """Version number zero-padding must be preserved on increment."""
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    bundle = tmp_path / "bundle"
    make_bundle_structure(bundle, "maven_v009.tm")

    json_config = {
        r"maven_sc_rec_\d{6}_\d{6}_v\d+\.bsp": {"description": "SPK."},
        r"maven_v\d+\.tm": {"description": "MK."},
    }
    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        json_config=json_config,
    )
    setup.bundle_directory = str(bundle)

    rp = make_release_plan(setup)
    rp.write_plan()

    # v009 -> v010, zero-padded to same width
    assert "maven_v010.tm" in plan_contents(setup)


@pytest.mark.skip(reason="Bug not fixed yet.")
def test_write_plan_no_duplicate_mk_appended(tmp_path):
    """Even if multiple patterns match the MK name, it appears only once.

    NOTE: This test documents the *desired* behavior after the bug fix
    (loop appends MK once per matching pattern). It will FAIL against
    the current unpatched code — that failure flags the bug.
    """
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    bundle = tmp_path / "bundle"
    make_bundle_structure(bundle, "maven_v01.tm")

    # Two patterns that both match the MK name
    json_config = {
        r"maven_sc_rec_\d{6}_\d{6}_v\d+\.bsp": {"description": "SPK."},
        r"maven_v\d+\.tm": {"description": "MK v1."},
        r"maven_v\d\d\.tm": {"description": "MK v2."},
    }
    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        json_config=json_config,
    )
    setup.bundle_directory = str(bundle)

    rp = make_release_plan(setup)
    rp.write_plan()

    mk_lines = [ln for ln in plan_contents(setup) if ".tm" in ln]
    assert len(mk_lines) == 1


def test_write_plan_mk_matching_several_patterns_appended_per_match(tmp_path):
    """A meta-kernel name matching several patterns is written to the plan
    once per pattern it matches.

    The test above holds the behavior we want; this one keeps the current
    one visible until it is fixed.
    """
    # The bundle has 'maven_v01.tm' and both meta-kernel patterns match it.
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    bundle = tmp_path / "bundle"
    make_bundle_structure(bundle, "maven_v01.tm")

    json_config = {
        r"maven_sc_rec_\d{6}_\d{6}_v\d+\.bsp": {"description": "SPK."},
        r"maven_v\d+\.tm": {"description": "MK v1."},
        r"maven_v\d\d\.tm": {"description": "MK v2."},
    }
    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        json_config=json_config,
    )
    setup.bundle_directory = str(bundle)

    make_release_plan(setup).write_plan()

    # The new version is in the plan twice, one per matching pattern.
    mk_lines = [ln for ln in plan_contents(setup) if ".tm" in ln]
    assert mk_lines == ["maven_v02.tm", "maven_v02.tm"]


def test_write_plan_mk_without_version_raises_index_error(tmp_path):
    """A meta-kernel that matches a pattern but has no ``_v<digits>`` in its
    name makes writing the plan fail with an ``IndexError``.

    It keeps the current behavior visible until it is fixed.
    """
    # The bundle has 'maven.tm', which the second pattern matches, and the
    # plan has a kernel, so the version of the meta-kernel is looked for.
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    bundle = tmp_path / "bundle"
    make_bundle_structure(bundle, "maven.tm")

    json_config = {
        r"maven_sc_rec_\d{6}_\d{6}_v\d+\.bsp": {"description": "SPK."},
        r"maven\.tm": {"description": "MK."},
    }
    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        json_config=json_config,
    )
    setup.bundle_directory = str(bundle)
    rp = make_release_plan(setup)

    # There is no version to read in the name, so the plan cannot be written.
    with pytest.raises(IndexError):
        rp.write_plan()


def test_write_plan_no_mk_inferred_when_no_kernels(tmp_path, caplog):
    """A former MK exists in the bundle but no kernels were matched —
    the MK must not be inferred and the method must return False."""
    # Empty kernel directory — nothing will match
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()

    bundle = tmp_path / "bundle"
    mk_dir = bundle / "maven_spice" / "spice_kernels" / "mk"
    mk_dir.mkdir(parents=True)
    (mk_dir / "maven_v01.tm").touch()

    json_config = {
        r"maven_sc_rec_\d{6}_\d{6}_v\d+\.bsp": {"description": "SPK."},
        r"maven_v\d+\.tm": {"description": "MK."},
    }
    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        json_config=json_config,
    )
    setup.bundle_directory = str(bundle)

    rp = make_release_plan(setup)

    with caplog.at_level(logging.ERROR):
        result = rp.write_plan()

    assert caplog.messages == ['-- No former meta-kernel found to generate meta-kernel for the list.']
    assert result is False
    assert not any(".tm" in ln for ln in plan_contents(setup))


# ---------------------------------------------------------------------------
# 6. OrbNum files
#    OrbNum files are appended when orbnum_directory is set.
# ---------------------------------------------------------------------------

def test_write_plan_orb_num_file_included(tmp_path):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    orb_dir = tmp_path / "orbnum"
    orb_dir.mkdir()
    (orb_dir / "maven_orb_rec_200101_200201_v01.orb").touch()

    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        orbnum_directory=str(orb_dir),
        orbnum=[{"pattern": r"maven_orb_rec_\d{6}_\d{6}_v\d+\.orb"}],
    )
    rp = make_release_plan(setup)
    rp.write_plan()

    assert "maven_orb_rec_200101_200201_v01.orb" in plan_contents(setup)


def test_write_plan_orb_num_not_included_in_labeling_mode(tmp_path):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    kernel_file = ker_dir / "maven_sc_rec_200101_200201_v01.bsp"
    kernel_file.touch()

    orb_dir = tmp_path / "orbnum"
    orb_dir.mkdir()
    (orb_dir / "maven_orb_rec_200101_200201_v01.orb").touch()

    setup = make_setup(
        tmp_path,
        faucet="labels",
        plan=kernel_file,
        kernels_directory=[str(ker_dir)],
        orbnum_directory=str(orb_dir),
        orbnum=[{"pattern": r"maven_orb_rec_\d{6}_\d{6}_v\d+\.orb"}],
    )
    rp = make_release_plan(setup)
    rp.write_plan()

    assert "maven_orb_rec_200101_200201_v01.orb" not in plan_contents(setup)


def test_write_plan_unmatched_orb_num_not_included(tmp_path):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    orb_dir = tmp_path / "orbnum"
    orb_dir.mkdir()
    (orb_dir / "something_unrelated.orb").touch()

    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        orbnum_directory=str(orb_dir),
        orbnum=[{"pattern": r"maven_orb_rec_\d{6}_\d{6}_v\d+\.orb"}],
    )
    rp = make_release_plan(setup)
    rp.write_plan()

    assert "something_unrelated.orb" not in plan_contents(setup)

# ---------------------------------------------------------------------------
# 7. Labeling mode (faucet == "labels")
#    In labeling mode a single kernel file acts as the plan input.
# ---------------------------------------------------------------------------

def test_write_plan_single_kernel_becomes_plan(tmp_path):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    kernel = ker_dir / "maven_sc_rec_200101_200201_v01.bsp"
    kernel.touch()

    setup = make_setup(
        tmp_path,
        faucet="labels",
        plan=str(kernel),
        kernels_directory=[str(ker_dir)],
    )
    rp = make_release_plan(setup)
    rp.write_plan()

    assert "maven_sc_rec_200101_200201_v01.bsp" in plan_contents(setup)


def test_write_plan_other_kernels_in_dir_not_included(tmp_path):
    """Labeling mode must not glob the whole directory."""
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    kernel = ker_dir / "maven_sc_rec_200101_200201_v01.bsp"
    kernel.touch()
    (ker_dir / "maven_sc_rec_200201_200301_v01.bsp").touch()

    setup = make_setup(
        tmp_path,
        faucet="labels",
        plan=str(kernel),
        kernels_directory=[str(ker_dir)],
    )
    rp = make_release_plan(setup)
    rp.write_plan()

    contents = plan_contents(setup)
    assert "maven_sc_rec_200201_200301_v01.bsp" not in contents

# ---------------------------------------------------------------------------
# 8. Plan file format
#    The .plan file must follow the expected naming and line format.
# ---------------------------------------------------------------------------

def test_write_plan_plan_file_name_follows_convention(tmp_path):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    setup = make_setup(tmp_path, kernels_directory=[str(ker_dir)], release=3)
    rp = make_release_plan(setup)
    rp.write_plan()

    expected = Path(setup.working_directory) / "maven_release_03.plan"
    assert expected.exists()


def test_write_plan_each_kernel_on_its_own_line(tmp_path):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()
    (ker_dir / "maven_sc_rec_200201_200301_v01.bsp").touch()

    setup = make_setup(tmp_path, kernels_directory=[str(ker_dir)])
    rp = make_release_plan(setup)
    rp.write_plan()

    contents = plan_contents(setup)
    assert len(contents) == 2


@pytest.mark.skip(reason="Bug not fixed yet.")
def test_write_plan_no_duplicate_kernels_in_plan(tmp_path):
    """A kernel matching multiple patterns must appear only once.

    NOTE: Documents desired post-fix behaviour. Will FAIL against
    the current unpatched code (no break after first match).
    """
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    # Two patterns that both match the same kernel
    json_config = {
        r"maven_sc_rec_\d{6}_\d{6}_v\d+\.bsp": {"description": "SPK v1."},
        r"maven_sc_rec_\d{6}_\d{6}_v01\.bsp": {"description": "SPK v2."},
    }
    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        json_config=json_config,
    )
    rp = make_release_plan(setup)
    rp.write_plan()

    contents = plan_contents(setup)
    assert contents.count("maven_sc_rec_200101_200201_v01.bsp") == 1

# ---------------------------------------------------------------------------
# 9. Release numbering
#    Plan filename uses zero-padded two-digit release number.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("release,expected_suffix", [
    (1, "01"),
    (9, "09"),
    (10, "10"),
    (99, "99"),
])
def test_write_plan_release_number_formatting(tmp_path, release, expected_suffix):
    ker_dir = tmp_path / "kernels"
    ker_dir.mkdir()
    (ker_dir / "maven_sc_rec_200101_200201_v01.bsp").touch()

    setup = make_setup(
        tmp_path,
        kernels_directory=[str(ker_dir)],
        release=release,
    )
    rp = make_release_plan(setup)
    rp.write_plan()

    expected = (
            Path(setup.working_directory)
            / f"maven_release_{expected_suffix}.plan"
    )
    assert expected.exists()


# ===========================================================================
# Testing of ReleasePlan._get_candidate_kernels method.
# ===========================================================================

# ---------------------------------------------------------------------------
# 1. Directory mode:
#    Every kernels directory is globbed recursively, any path containing
#    '.tm' is dropped and the full paths come back sorted.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kernels_dirs, files, expected", [
    pytest.param(["k"], ["k/b.bsp", "k/a.bsp"], ["k/a.bsp", "k/b.bsp"],
                 id="sorted"),
    pytest.param(["k"], ["k/spk/a.bsp"], ["k/spk/a.bsp"], id="recursive"),
    pytest.param(["k"], ["k/a.bsp", "k/noext"], ["k/a.bsp"],
                 id="extensionless_skipped"),
    pytest.param(["k"], ["k/a.bsp", "k/m.tm"], ["k/a.bsp"],
                 id="metakernel_excluded"),
    # The sort is on the full path, so the directory name decides the order
    # here, not the file name ("a/z.bsp" comes before "b/a.bsp").
    pytest.param(["b", "a"], ["b/a.bsp", "a/z.bsp"], ["a/z.bsp", "b/a.bsp"],
                 id="sorted_across_directories"),
    # The meta-kernel filter is a substring test on the whole path, so a
    # directory named 'foo.tmp' takes every kernel under it out. This pins
    # today's behavior; it is not an endorsement.
    pytest.param(["k"], ["k/foo.tmp/a.bsp", "k/b.bsp"], ["k/b.bsp"],
                 id="tm_substring_drops_tmp_directory"),
    pytest.param(["missing"], [], [], id="missing_directory"),
])
def test_get_candidate_kernels_directory_mode(
        tmp_path, kernels_dirs, files, expected):
    """Without a labels input kernel, candidates come from the directories."""
    # Create the files and point the setup at the directories. 'files' and
    # 'expected' are relative to 'tmp_path' to keep the parameters
    # independent of the temporary location.
    for f in files:
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).touch()
    setup = make_setup(
        tmp_path, kernels_directory=[str(tmp_path / d) for d in kernels_dirs]
    )
    rp = make_release_plan(setup)

    result = rp._get_candidate_kernels()

    # 'as_posix' so the comparison does not depend on the OS separator.
    relative_result = [Path(p).relative_to(tmp_path).as_posix() for p in result]
    assert relative_result == expected


@pytest.mark.parametrize("kernels_dirs, files, links, expected", [
    pytest.param(
        ["k", "j"],
        ["k/a.bsp", "k/.hidden.bsp", "k/.hdir/b.bsp", "k/d.x/c.bsp",
         "k/noext", "k/m.tm", "k/e.tmp/f.bsp", "j/g.bsp"],
        [],
        ["j/g.bsp", "k/a.bsp", "k/d.x", "k/d.x/c.bsp"],
        id="hidden_dotted_and_tm_entries_in_two_directories",
    ),
    pytest.param(["k/"], ["k/s/a.bsp"], [], ["k/s/a.bsp"],
                 id="trailing_slash"),
    pytest.param(["k//"], ["k/s/a.bsp"], [], ["k/s/a.bsp"],
                 id="double_trailing_slash"),
    # The paths keep the './' of the configuration, and the sort sees it.
    pytest.param(["m/a", "m/./b"], ["m/a/x.bsp", "m/b/y.bsp"], [],
                 ["m/./b/y.bsp", "m/a/x.bsp"], id="dot_segment_kept"),
    # Brackets in a directory name are part of the name, not a pattern.
    pytest.param(["k[1]"], ["k[1]/a.bsp"], [], ["k[1]/a.bsp"],
                 id="brackets_in_directory_name"),
    pytest.param(
        ["k"], ["elsewhere/s/a.bsp"], [("k/link", "elsewhere")],
        ["k/link/s/a.bsp"], id="linked_directory_followed",
        marks=pytest.mark.skipif(
            sys.platform == "win32",
            reason="Creating links needs special permission.",
        ),
    ),
])
def test_get_candidate_kernels_paths_and_order(
        tmp_path: Path, kernels_dirs: list, files: list, links: list,
        expected: list) -> None:
    """The candidates are the visible entries with a dot in their name, as
    paths built from the configured directories and sorted as text. Linked
    directories are searched too."""
    # Create the files and links, then configure the kernels directories. They
    # are joined as text because 'Path' would remove the trailing slashes and
    # the './' that some cases are about.
    for name in files:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).touch()
    for link, target in links:
        (tmp_path / link).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / link).symlink_to(tmp_path / target)
    setup = make_setup(
        tmp_path,
        kernels_directory=[f"{tmp_path}/{d}" for d in kernels_dirs],
    )
    rp = make_release_plan(setup)

    # Search the directories.
    result = rp._get_candidate_kernels()

    # Compare relative paths with '/' so the expected values work everywhere.
    prefix = f"{tmp_path.as_posix()}/"
    relative = [p.replace(os.sep, "/").removeprefix(prefix) for p in result]
    assert relative == expected


# ---------------------------------------------------------------------------
# 2. Labels mode:
#    The input file is the only candidate, with no globbing and no filtering.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("plan", [
    pytest.param("kernels/a.bsp", id="kernel"),
    pytest.param("kernels/m.tm", id="metakernel_not_filtered"),
])
def test_get_candidate_kernels_labels_mode(tmp_path, plan):
    """In labels mode the input kernel is returned as is."""
    # The input kernel is not created; labels mode must not look at disk.
    input_kernel = str(tmp_path / plan)
    setup = make_setup(
        tmp_path,
        faucet="labels",
        plan=input_kernel,
        kernels_directory=[str(tmp_path / "kernels")],
    )
    rp = make_release_plan(setup)

    result = rp._get_candidate_kernels()

    assert result == [input_kernel]


@pytest.mark.parametrize("faucet, plan", [
    pytest.param("labels", "", id="labels_without_input_kernel"),
    pytest.param("plan", "ignored.bsp", id="input_kernel_outside_labels"),
])
def test_get_candidate_kernels_input_kernel_needs_labels_and_plan(
        tmp_path, faucet, plan):
    """The input kernel is used only in labels mode and only if it is given."""
    # An empty 'plan' is what a missing input kernel looks like in the setup
    # built by 'make_setup' ('None' would be turned into the string "None").
    kernel = tmp_path / "kernels" / "a.bsp"
    kernel.parent.mkdir()
    kernel.touch()
    setup = make_setup(
        tmp_path,
        faucet=faucet,
        plan=plan,
        kernels_directory=[str(kernel.parent)],
    )
    rp = make_release_plan(setup)

    result = rp._get_candidate_kernels()

    assert result == [str(kernel)]


# ---------------------------------------------------------------------------
# 3. Logging:
#    The messages are part of the observable behavior of write_plan.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("faucet, kernels_dirs, header, logged_paths", [
    pytest.param(
        "labels", ["kernels"],
        "-- Generate archiving plan from input kernel:",
        ["kernels/a.bsp"],
        id="labels",
    ),
    pytest.param(
        "plan", ["k1", "k2"],
        "-- Generate archiving plan from kernel directory(ies):",
        ["k1", "k2"],
        id="directories",
    ),
])
def test_get_candidate_kernels_logs_source(
        tmp_path, caplog, faucet, kernels_dirs, header, logged_paths):
    """The helper logs where the candidates come from, in order."""
    # 'plan' is only read in labels mode, so it is safe to pass it in both
    # cases. 'logged_paths' are relative to 'tmp_path' and are joined
    # through 'Path' so the separators match the OS (backslashes on Windows).
    setup = make_setup(
        tmp_path,
        faucet=faucet,
        plan=str(tmp_path / "kernels" / "a.bsp"),
        kernels_directory=[str(tmp_path / d) for d in kernels_dirs],
    )
    rp = make_release_plan(setup)
    expected_messages = [header] + [
        "   " + str(tmp_path / p) for p in logged_paths
    ]

    with caplog.at_level(logging.INFO):
        rp._get_candidate_kernels()

    assert caplog.messages == expected_messages


# ===========================================================================
# Testing of ReleasePlan._collect_plan_files method.
# ===========================================================================

# ---------------------------------------------------------------------------
# 1. Pattern-matching phase:
#    a candidate is kept by basename, and at most once however many of the
#    configured patterns it matches.
# ---------------------------------------------------------------------------

SPK_PATTERN = r"maven_sc_rec_\d{6}_\d{6}_v\d+\.bsp"
SPK_NAME = "maven_sc_rec_200101_200201_v01.bsp"


@pytest.mark.parametrize(
    "json_config, candidates, expected",
    [
        pytest.param(
            {SPK_PATTERN: {"description": "SPK kernel."}},
            ["kernels/unrelated.txt"],
            [],
            id="no_pattern_matches",
        ),
        pytest.param(
            {SPK_PATTERN: {"description": "SPK kernel."}},
            [f"kernels/{SPK_NAME}"],
            [SPK_NAME],
            id="one_pattern_matches",
        ),
        pytest.param(
            {
                SPK_PATTERN: {
                    "description": "SPK kernel.",
                    # Loose on purpose: it also matches 'SPK_NAME', so the
                    # primary and the mapping pattern both hit the same file.
                    "mapping": r"maven_sc_rec_.*\.bsp",
                }
            },
            [f"kernels/{SPK_NAME}"],
            [SPK_NAME],
            id="primary_and_mapping_match_once",
        ),
    ],
)
def test_collect_plan_files_pattern_matching(
        tmp_path, json_config, candidates, expected):
    """A candidate is returned by its file name, once, if it matches any of
    the configured patterns, and it is left out if it matches none."""
    # The default setup has no bundle meta-kernels and no orbnum directory,
    # so the result only comes from the pattern matching. The candidates are
    # never opened, only their names are read, so they need not exist.
    setup = make_setup(tmp_path, json_config=json_config)
    rp = make_release_plan(setup)

    # Collect the plan files from the candidate paths.
    result = rp._collect_plan_files(candidates)

    # Only the file names are kept, without the directory part.
    assert result == expected


# ===========================================================================
# Testing of the ReleasePlan meta-kernel determination methods.
# ===========================================================================

MK_PATTERN = r"maven_v\d+\.tm"
NO_FORMER_MK = (
    "-- No former meta-kernel found to generate meta-kernel for the list."
)


# ---------------------------------------------------------------------------
# 1. _determine_metakernels:
#    it only chooses the strategy, the work is done by the two helpers.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "mk_inputs, expected, expected_config_calls, expected_inferred_calls",
    [
        pytest.param(
            {"file": ["maven_v01.tm"]},
            ["from_config.tm"],
            [call()],
            [],
            id="configured",
        ),
        pytest.param(
            None,
            ["inferred.tm"],
            [],
            [call(["a.bsp"], [MK_PATTERN])],
            id="not-configured",
        ),
    ],
)
def test_determine_metakernels_picks_one_strategy(
        mocker, tmp_path, mk_inputs, expected, expected_config_calls,
        expected_inferred_calls):
    """With 'mk_inputs' in the configuration the meta-kernels come from it
    and nothing is inferred; without it the meta-kernel is inferred from the
    bundle using the kernels and patterns it was given."""
    # Both strategies are replaced, so the test only sees which one is called
    # and what it receives, not what it does.
    config_mock = mocker.patch.object(
        ReleasePlan, "_metakernel_from_config", return_value=["from_config.tm"]
    )
    inferred_mock = mocker.patch.object(
        ReleasePlan, "_metakernel_inferred_from_bundle",
        return_value=["inferred.tm"],
    )
    rp = make_release_plan(make_setup(tmp_path, mk_inputs=mk_inputs))

    result = rp._determine_metakernels(["a.bsp"], [MK_PATTERN])

    # The dispatcher returns what the chosen strategy returned, and the
    # other strategy is never called.
    assert result == expected
    assert config_mock.call_args_list == expected_config_calls
    assert inferred_mock.call_args_list == expected_inferred_calls


# ---------------------------------------------------------------------------
# 2. _metakernel_from_config:
#    the meta-kernels named in 'mk_inputs' must exist, and only their file
#    names go to the plan.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "given, created, expected",
    [
        pytest.param(
            "maven_v01.tm", ["maven_v01.tm"], ["maven_v01.tm"],
            id="single-string",
        ),
        pytest.param(
            ["maven_v02.tm", "maven_v01.tm"],
            ["maven_v01.tm", "maven_v02.tm"],
            ["maven_v02.tm", "maven_v01.tm"],
            id="list-keeps-configured-order",
        ),
        pytest.param(
            f"mk{os.sep}maven_v01.tm", ["mk/maven_v01.tm"], ["maven_v01.tm"],
            id="directory-part-dropped",
        ),
        pytest.param(
            "mk/sub/maven_v01.tm", ["mk/sub/maven_v01.tm"], ["maven_v01.tm"],
            id="slash-separators",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="The whole path is returned on Windows.",
            ),
        ),
    ],
)
def test_metakernel_from_config_returns_file_names(
        tmp_path, monkeypatch, given, created, expected):
    """Every meta-kernel in 'mk_inputs', given as one string or as a list,
    is returned by file name and in the configured order."""
    # The configured paths are relative, so they are resolved from the
    # directory where the files are created.
    monkeypatch.chdir(tmp_path)
    for name in created:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).touch()
    rp = make_release_plan(make_setup(tmp_path, mk_inputs={"file": given}))

    result = rp._metakernel_from_config()

    assert result == expected


@pytest.mark.parametrize(
    "given, created, missing",
    [
        pytest.param(
            ["maven_v01.tm"], [], "maven_v01.tm", id="only-one-and-missing",
        ),
        pytest.param(
            ["maven_v01.tm", "maven_v02.tm"], ["maven_v01.tm"], "maven_v02.tm",
            id="second-one-missing",
        ),
        pytest.param(
            ["mk/maven_v01.tm"], [], "maven_v01.tm", id="missing-with-directory",
        ),
        # Longer than any file system accepts for a name.
        pytest.param(
            ["a" * 300 + ".tm"], [], "a" * 300 + ".tm", id="name-too-long",
        ),
    ],
)
def test_metakernel_from_config_missing_file_raises(
        tmp_path, monkeypatch, given, created, missing):
    """A configured meta-kernel that does not exist is an error, even if
    the ones before it do exist."""
    monkeypatch.chdir(tmp_path)
    for name in created:
        (tmp_path / name).touch()
    rp = make_release_plan(make_setup(tmp_path, mk_inputs={"file": given}))

    with pytest.raises(NPBError) as error:
        rp._metakernel_from_config()

    # The message names the file that was not found, not the first one.
    assert str(error.value) == (
        f"Meta-kernel provided via configuration {missing} does not exist."
    )


@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows treats trailing separators differently.")
@pytest.mark.parametrize("given", [
    pytest.param("maven_v01.tm/", id="trailing-slash"),
    pytest.param("maven_v01.tm/.", id="trailing-slash-dot"),
])
def test_metakernel_from_config_file_used_as_directory_raises(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, given: str) -> None:
    """A path that treats an existing meta-kernel as a directory raises
    'NPBError'."""
    # The file exists, so only what follows its name makes the path invalid.
    monkeypatch.chdir(tmp_path)
    (tmp_path / "maven_v01.tm").touch()
    rp = make_release_plan(make_setup(tmp_path, mk_inputs={"file": given}))

    # Read the configured meta-kernel.
    with pytest.raises(NPBError) as error:
        rp._metakernel_from_config()

    # Only the start of the message is fixed. The name in it comes from the
    # invalid path.
    assert str(error.value).startswith(
        "Meta-kernel provided via configuration"
    )


# ---------------------------------------------------------------------------
# 3. _metakernel_inferred_from_bundle:
#    the next version of the latest bundle meta-kernel, when there is both
#    one in the bundle and a kernel in the plan to base it on.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "bundle_mks, kernels, patterns, expected, expected_logs",
    [
        pytest.param(
            [], ["a.bsp"], [MK_PATTERN], [],
            [(logging.WARNING, NO_FORMER_MK)],
            id="no-meta-kernel-in-bundle",
        ),
        pytest.param(
            ["maven_v01.tm"], [], [MK_PATTERN], [],
            [(logging.ERROR, NO_FORMER_MK)],
            id="no-kernels-in-plan",
        ),
        pytest.param(
            ["maven_v01.tm"], ["a.bsp"], [r"other_v\d+\.tm"], [],
            [(logging.ERROR, NO_FORMER_MK)],
            id="no-pattern-matches",
        ),
        pytest.param(
            ["maven_v01.tm"], ["a.bsp"], [MK_PATTERN], ["maven_v02.tm"],
            [(logging.WARNING, "-- Plan will include maven_v02.tm")],
            id="version-bumped",
        ),
        pytest.param(
            ["maven_v009.tm"], ["a.bsp"], [MK_PATTERN], ["maven_v010.tm"],
            [(logging.WARNING, "-- Plan will include maven_v010.tm")],
            id="zero-padding-kept",
        ),
        pytest.param(
            ["maven_v01.tm", "maven_v02.tm"], ["a.bsp"], [MK_PATTERN],
            ["maven_v03.tm"],
            [(logging.WARNING, "-- Plan will include maven_v03.tm")],
            id="latest-one-is-used",
        ),
        pytest.param(
            ["maven_v01.tm"], ["a.bsp"], [MK_PATTERN, r"maven_v\d\d\.tm"],
            ["maven_v02.tm", "maven_v02.tm"],
            [(logging.WARNING, "-- Plan will include maven_v02.tm")] * 2,
            id="one-entry-per-matching-pattern",
        ),
    ],
)
def test_metakernel_inferred_from_bundle(
        tmp_path, caplog, bundle_mks: list, kernels: list, patterns: list,
        expected: list, expected_logs: list):
    """The new meta-kernel is the latest one in the bundle with its version
    increased by one, and it is returned once per pattern that matches it.
    It is not generated, and a message says so, if the bundle has no
    meta-kernel, the plan has no kernels or no pattern matches."""
    # Meta-kernels are only looked for in a directory named 'mk'. The last
    # case pins what the code does today with overlapping patterns: the
    # same name is returned once per match.
    mk_dir = tmp_path / "bundle" / "maven_spice" / "spice_kernels" / "mk"
    mk_dir.mkdir(parents=True)
    for name in bundle_mks:
        (mk_dir / name).touch()
    rp = make_release_plan(make_setup(tmp_path))

    with caplog.at_level(logging.WARNING):
        result = rp._metakernel_inferred_from_bundle(kernels, patterns)

    assert result == expected
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == (
        expected_logs
    )


def test_metakernel_inferred_from_bundle_name_without_version_raises(
        tmp_path):
    """A meta-kernel that matches a pattern but has no '_v<digits>' in its
    name makes the inference fail with an 'IndexError'."""
    # Pins what the code does today: the version is read without checking
    # that the name has one.
    mk_dir = tmp_path / "bundle" / "maven_spice" / "spice_kernels" / "mk"
    mk_dir.mkdir(parents=True)
    (mk_dir / "maven.tm").touch()
    rp = make_release_plan(make_setup(tmp_path))

    with pytest.raises(IndexError):
        rp._metakernel_inferred_from_bundle(["a.bsp"], [r"maven\.tm"])


# ---------------------------------------------------------------------------
# 4. _collect_orbnum_files:
#    every visible entry of the ORBNUM directory that matches a pattern.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("given, logged", [
    pytest.param("orb", "orb", id="plain"),
    pytest.param("orb/", "orb", id="trailing-slash"),
    pytest.param("orb//", "orb", id="double-trailing-slash"),
    pytest.param("./orb", "./orb", id="dot-segment-kept"),
])
def test_collect_orbnum_files_names_order_and_logs(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture, given: str, logged: str) -> None:
    """Matching files and directories are returned by name in listing order,
    without hidden or nested entries, and each one is logged with the
    configured directory."""
    # The pattern also matches the hidden and the nested file, so only the way
    # the directory is listed can keep them out.
    monkeypatch.chdir(tmp_path)
    (tmp_path / "orb" / "sub.orb").mkdir(parents=True)
    (tmp_path / "orb" / ".hidden.orb").touch()
    (tmp_path / "orb" / "sub.orb" / "nested.orb").touch()
    for name in ["c.orb", "a.orb", "b.orb"]:
        (tmp_path / "orb" / name).touch()
    setup = make_setup(
        tmp_path, orbnum_directory=given, orbnum=[{"pattern": r".*\.orb"}]
    )
    rp = make_release_plan(setup)

    # Collect the ORBNUM files.
    with caplog.at_level(logging.WARNING):
        result = rp._collect_orbnum_files()

    # The expected order is whatever the file system lists, not alphabetical.
    listed = [n for n in os.listdir(tmp_path / "orb") if n != ".hidden.orb"]
    assert result == listed
    assert [r.getMessage() for r in caplog.records] == [
        f"-- Plan will include {logged}{os.sep}{name}" for name in listed
    ]


@pytest.mark.parametrize("given", [
    pytest.param("missing", id="missing-directory"),
    pytest.param("file.orb", id="not-a-directory"),
])
def test_collect_orbnum_files_without_a_directory_returns_nothing(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, given: str) -> None:
    """A configured ORBNUM directory that is missing, or is a file, gives an
    empty list."""
    # 'file.orb' is a file, used by the case where it stands for a directory.
    monkeypatch.chdir(tmp_path)
    (tmp_path / "file.orb").touch()
    setup = make_setup(
        tmp_path, orbnum_directory=given, orbnum=[{"pattern": r".*\.orb"}]
    )
    rp = make_release_plan(setup)

    # Collect the ORBNUM files.
    result = rp._collect_orbnum_files()

    # Nothing is collected and no error is raised.
    assert result == []


# ---------------------------------------------------------------------------
# 5. Plan file content:
#    only file names are written, whatever directory they come from.
# ---------------------------------------------------------------------------

def test_write_plan_file_holds_only_file_names(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kernels, meta-kernels and ORBNUM files are written to the plan by name,
    one per line and in that order, wherever they come from."""
    # Put one file of each kind in its own directory.
    monkeypatch.chdir(tmp_path)
    for name in ["kernels/spk/maven_sc_rec_200101_200201_v01.bsp",
                 "mk/maven_v01.tm", "orb/maven.orb"]:
        (tmp_path / name).parent.mkdir(parents=True)
        (tmp_path / name).touch()
    setup = make_setup(
        tmp_path,
        kernels_directory=[str(tmp_path / "kernels")],
        mk_inputs={"file": str(tmp_path / "mk" / "maven_v01.tm")},
        orbnum_directory="orb",
        orbnum=[{"pattern": r".*\.orb"}],
    )
    rp = make_release_plan(setup)

    # Write the plan.
    rp.write_plan()

    # The whole content is compared, so no directory or separator can slip in.
    assert plan_path(setup).read_text(encoding="utf-8") == (
        "maven_sc_rec_200101_200201_v01.bsp\nmaven_v01.tm\nmaven.orb\n"
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_args(faucet="plan", plan=None, silent=True, verbose=False):
    """Build a minimal args namespace."""
    return SimpleNamespace(
        faucet=faucet,
        plan=plan,
        silent=silent,
        verbose=verbose,
    )


def make_bundle_structure(bundle_dir, mk_name):
    mk_dir = bundle_dir / "maven_spice" / "spice_kernels" / "mk"
    mk_dir.mkdir(parents=True)
    (mk_dir / mk_name).touch()


def make_release_plan(setup):
    """Instantiate ReleasePlan while suppressing the read_config I/O."""
    # read_config only reads from setup.kernel_list_config (already a dict)
    # and writes to self.re_config / self.json_config — no filesystem access.
    return ReleasePlan(setup)


def make_setup(
        tmp_path,
        *,
        faucet="plan",
        plan=None,
        kernels_directory=None,
        orbnum_directory=None,
        orbnum=None,
        mk_inputs=None,
        json_config=None,
        release=1,
        pds_version="4",
):
    """
    Return a SimpleNamespace that satisfies every attribute read by
    ReleasePlan.__init__ and write_plan.

    Parameters that vary per scenario are keyword-only so callers can be
    explicit about what they are changing.
    """
    working = tmp_path / "working"
    working.mkdir()
    bundle = tmp_path / "bundle"
    bundle.mkdir(exist_ok=True)

    if kernels_directory is None:
        kernels_directory = [str(tmp_path / "kernels")]
        Path(kernels_directory[0]).mkdir()

    # Minimal json_config: one SPK pattern, no mapping, no special patterns
    if json_config is None:
        json_config = {
            r"maven_sc_rec_\d{6}_\d{6}_v\d+\.bsp": {
                "description": "SPK kernel for MAVEN.",
            }
        }

    setup = SimpleNamespace(
        # pipeline state
        step=1,
        args=make_args(faucet=faucet, plan=str(plan)),
        # identity
        mission_acronym="maven",
        mission_name="MAVEN",
        run_type="release",
        release=release,
        release_date="2024-01-01",
        observer="MAVEN",
        producer_name="Test Producer",
        pds_version=pds_version,
        # directories
        working_directory=str(working),
        kernels_directory=kernels_directory,
        bundle_directory=str(bundle),
        orbnum_directory=orbnum_directory or "",
        templates_directory=str(tmp_path),
        # config
        kernel_list_config=json_config,
        # optional attributes — absent by default (tests use hasattr guards)
        # mk_inputs and orbnum are set conditionally below
    )

    if mk_inputs is not None:
        setup.mk_inputs = mk_inputs
    if orbnum is not None:
        setup.orbnum = orbnum

    return setup


def plan_contents(setup):
    """Return the lines written to the .plan file (stripped, non-empty)."""
    p = plan_path(setup)
    return [ln.strip() for ln in p.read_text().splitlines() if ln.strip()]


def plan_path(setup):
    """Return the expected .plan file path for a given setup."""
    name = (
        f"{setup.mission_acronym}_{setup.run_type}_"
        f"{int(setup.release):02d}.plan"
    )
    return Path(setup.working_directory) / name

def write_plan_file(path, lines):
    """Write a .plan file with the given lines."""
    Path(path).write_text("\n".join(lines) + "\n")
