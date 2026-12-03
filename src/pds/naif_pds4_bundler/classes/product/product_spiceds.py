"""Implementation of the SPICE DS file product class."""
import difflib
import filecmp
import logging
import os
import shutil
from datetime import date
from pathlib import Path

from .product_pds4 import PDS4Product
from ..exceptions import NPBError
from ...utils import add_carriage_return
from ...utils import compare_files
from ...utils import find_latest_versioned_file


class SpicedsProduct(PDS4Product):
    """Class to process the SPICEDS file.

    :param setup:      NPB execution setup object
    :param collection: Collection that the inventory product belongs to
    """

    def __init__(self, setup, collection) -> None:
        """Constructor."""
        super().__init__(setup)
        self.collection = collection

        try:
            spiceds = self.setup.spiceds

        # "spiceds" is an optional setup attribute.
        except AttributeError:
            spiceds = ""

        if not spiceds:
            logging.info("-- No spiceds file provided.")

        # True when the previous increment's file is reused as it is.
        reuse_previous = False

        if self.setup.increment:

            # Obtain the previous spiceds file if it exists
            latest_spiceds, latest_version = find_latest_versioned_file(
                paths=[Path(setup.bundle_directory)
                       / f"{setup.mission_acronym}_spice" / collection.name],
                pattern="spiceds_v*.html"
            )

            # latest_version is None either when no file matched, or when a file
            # matched but its name didn't parse as expected.
            if latest_version is not None:
                self.latest_spiceds = latest_spiceds
                self.latest_version = latest_version

                if not spiceds:

                    # No new spiceds was supplied in the configuration, so the
                    # previous increment's file is reused as-is: nothing to
                    # stage and the version stays the same.
                    logging.info('-- Previous spiceds found: %s', latest_spiceds)

                    reuse_previous = True
                    self.version = latest_version

                else:
                    self.version = latest_version + 1

            else:
                logging.warning("-- No previous version of spiceds_v*.html file found.")

                if not spiceds:

                    # Nothing to fall back to: no previous file and no new one
                    # provided in the configuration.
                    raise NPBError(
                        "spiceds not provided and not available "
                        "from previous releases."
                    )

                self.version = 1
                self.latest_spiceds = ""

        else:
            self.version = 1
            self.latest_spiceds = ""
            if not spiceds:
                raise NPBError(
                    "spiceds not provided and not available from previous releases."
                )

        self.set_product_lid()
        self.set_product_vid()

        if reuse_previous:

            # The existing file is neither staged nor registered, so it has
            # no file attributes to derive.
            self.name = latest_spiceds.name
            self.path = str(latest_spiceds)
            self.new_product = False
            self.generated = False

        else:

            #
            # Compare the previous SPICEDS file and the provided one. A user
            # might not remove a previously provided SPICEDS file from the
            # configuration file, if so, the user must be warned.
            #
            self.name = f'spiceds_v{self.version:0=3d}.html'
            self.path = (
                setup.staging_directory + os.sep + collection.name + os.sep
                + self.name
            )
            self.mission = setup

            logging.info(
                '-- spiceds file provided as input moved to staging area as %s',
                self.name)

            #
            # The provided spiceds file is moved to the staging area.
            #
            shutil.copy2(spiceds, self.path)

            #
            # The appropriate line endings are provided to the spiceds file,
            # If line endings did not have Carriage Return (CR), they are
            # added and the file timestamp is updated. Note that if the file
            # already had CRs the original timestamp is preserved.
            #
            self._check_cr()

            self.derive_file_attributes()

            #
            # Check if the spiceds has not changed.
            #
            self.generated = self._check_product()

            #
            # Validate the product by comparing it. Labeling used to happen
            # here too, under this same self.generated check; it's built in
            # the pipeline now, which reads self.generated to decide whether
            # to.
            #
            if self.generated and self.setup.args.diff:
                self._compare()

    def set_product_lid(self) -> None:
        """Set the Product LID."""
        self.lid = f"{self.setup.logical_identifier}:document:spiceds".lower()

    def set_product_vid(self) -> None:
        """Set the Product VID."""
        self.vid = f'{int(self.version)}.0'

    def _check_cr(self) -> None:
        """Determine whether if ``<CR>`` has to be added to the SPICEDS."""
        #
        # We add the date to the temporary file to have a unique name.
        #
        # TODO: BUG, date.today() returns a date with no time component, so
        #       strftime('%H:%M:%S.%f') always yields '00:00:00.000000'. The
        #       temporary filename is therefore NOT unique across multiple runs
        #       on the same day, which defeats the stated intent and risks
        #       clobbering a concurrent temporary file. Additionally, colons are
        #       illegal in filenames on Windows, so the suffix '00:00:00.000000'
        #       causes an OSError.
        today = date.today()
        time_string = today.strftime("%Y-%m-%dT%H:%M:%S.%f")
        temporary_file = f"{self.path}.{time_string}"

        with open(self.path, "r", encoding='utf-8') as s:
            with open(temporary_file, "w+", encoding='utf-8') as t:
                for line in s:
                    line = add_carriage_return(line, self.setup.eol_pds4)
                    t.write(line)

        #
        # If CRs have been added then we update the spiceds file.
        # The operator is notified.
        #
        if filecmp.cmp(temporary_file, self.path):
            os.remove(temporary_file)
        else:
            shutil.move(temporary_file, self.path)
            logging.info(
                "-- Carriage Return has been added to lines in the spiceds file."
            )

    def _check_product(self) -> bool:
        """Check if the SPICEDS product needs to be generated.

        :return: True if the SPICEDS products needs to be generated, False otherwise
        """
        #
        # If the previous spiceds document is the same then it does not
        # need to be generated.
        #
        generate_spiceds = True
        if self.latest_spiceds:
            with open(self.path, encoding='utf-8') as f:
                spiceds_current = f.readlines()
            with open(self.latest_spiceds, encoding='utf-8') as f:
                spiceds_latest = f.readlines()

            differ = difflib.Differ(charjunk=difflib.IS_CHARACTER_JUNK)
            diff = list(differ.compare(spiceds_current, spiceds_latest))

            generate_spiceds = False
            for line in diff:
                if line[0] == "-":
                    if (
                        "Last update" not in line
                        and line.strip() != "-"
                        and line.strip() != "-\n"
                    ):
                        generate_spiceds = True

            if not generate_spiceds:
                os.remove(self.path)
                logging.warning("-- spiceds document does not need to be updated.")
                logging.warning("")

        return generate_spiceds

    def _compare(self) -> None:
        """**Compare the SPICEDS Product with another SPICEDS**.

        The SPICEDS Product is compared with the previous
        version and if it does not exist with the sample INSIGHT SPICEDS
        product.
        """
        #
        # Compare spiceds with latest. First try with previous increment.
        #
        val_spd_path = (
            Path(self.setup.bundle_directory)
            / f"{self.setup.mission_acronym}_spice"
            / "document"
        )

        # Only the path is needed here, not a version, so the returned version
        # is ignored.
        #
        # TODO: BUG, "spiceds_v*.html" matches "_v" followed by anything, not
        #       just digits, so a non-numeric match can silently be returned
        #       as `fromfile` here instead of None.
        fromfile, _ = find_latest_versioned_file(
            [val_spd_path], "spiceds_v*.html"
        )

        if fromfile is None:

            #
            # No spiceds from a previous increment was found: compare with the
            # InSight example bundled with NPB instead.
            #
            logging.warning('-- No other version of %s has been found.', self.name)
            logging.warning('-- Comparing with default InSight example.')

            fromfile = Path(
                f"{self.setup.root_dir}/data/insight_spice/document/spiceds_v002.html"
            )

        logging.info("")
        tofile = self.path
        work_dir = self.setup.working_directory

        compare_files(fromfile, tofile, work_dir, self.setup.args.diff)
