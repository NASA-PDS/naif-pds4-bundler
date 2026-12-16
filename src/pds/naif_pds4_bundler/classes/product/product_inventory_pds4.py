"""PDS4 version-specific collection inventory product."""

import logging
import os
from pathlib import Path
from typing import Optional

from .product_inventory import InventoryProduct
from .product_pds4 import PDS4Product
from ...utils import add_carriage_return
from ...utils import find_latest_versioned_file


def find_previous_inventory(
        setup, collection_name: str) -> tuple[Optional[Path], int]:
    """Find the previous inventory of a collection and the next version.

    Only an increment has a previous inventory. It is searched for in the
    bundle directory (earlier increments) and in the staging directory (the
    increment being built), and the new version is the one after the latest.

    :param setup:           NPB execution setup object
    :param collection_name: Name of the collection the inventory belongs to
    :return: The previous inventory file, or None if there isn't a usable
             one, and the version of the inventory to generate.
    """
    if not setup.increment:
        logging.warning('-- Default to version %d.', 1)
        logging.warning(
            '-- Make sure this is the first release of the archive.')
        return None, 1

    inventory_dirs = [
        Path(setup.bundle_directory)
        / f"{setup.mission_acronym}_spice"
        / collection_name,

        Path(setup.staging_directory) / collection_name,
    ]
    latest_file, latest_version = find_latest_versioned_file(
        inventory_dirs, f"collection_{collection_name}_inventory_v*.csv"
    )

    # latest_version is None either when no file matched, or when
    # a file matched but its name didn't parse as expected. Either way, start
    # over at version 1 rather than guessing one from a partial match.
    if latest_version is None:
        logging.warning('-- Previous inventory file not found.')
        logging.warning('-- Default to version %d.', 1)
        logging.warning('-- The version of this file might be incorrect.')
        return None, 1

    version = latest_version + 1
    logging.info('-- Previous inventory file is: %s', latest_file)
    logging.info('-- Generate version %d.', version)
    return latest_file, version


class InventoryPDS4Product(InventoryProduct, PDS4Product):
    """Collection inventory product of a PDS4 bundle (a CSV file)."""

    def _set_identity(self) -> None:
        """Set the identity of the PDS4 inventory.

        The version and the previous inventory come from
        find_previous_inventory(). The name, path, LID and VID are built
        from that version.
        """
        previous_inventory, self.version = find_previous_inventory(
            self.setup, self.collection.name)
        self.path_current = (
            previous_inventory if previous_inventory is not None else "")

        self.name = (
            f"collection_{self.collection.name}_inventory_v{self.version:03}.csv"
        )
        self.path = (
            self.setup.staging_directory
            + os.sep + self.collection.name
            + os.sep + self.name
        )

        self.set_product_lid()
        self.set_product_vid()

    def set_product_lid(self) -> None:
        """Set the Product LID."""
        self.lid = f"{self.setup.logical_identifier}:document:spiceds"

    def set_product_vid(self) -> None:
        """Set the Product VID."""
        self.vid = f'{int(self.version)}.0'

    def write_product(self) -> None:
        """Write the PDS4 Collection product, then validate it."""
        #
        # If there is an existing version we need to add the items from
        # the previous version as SECONDARY members
        #
        with open(self.path, "w+", encoding='utf-8') as f:
            if self.path_current:
                with open(self.path_current, "r", encoding='utf-8') as r:
                    for line in r:
                        if "P,urn" in line:
                            #
                            # All primary items in previous version shall
                            # be included as secondary in the new one
                            #
                            line = line.replace("P,urn", "S,urn")
                        line = add_carriage_return(line, self.setup.eol_pds4)
                        f.write(line)

            for product in self.collection.product:
                #
                # This conditional is added because miscellaneous inventories
                # are added to the collection before generating the inventory
                # product itself.
                #
                if not isinstance(product, InventoryPDS4Product):
                    if product.new_product:
                        line = f"P,{product.lid}::{product.vid}\r\n"
                        line = add_carriage_return(line, self.setup.eol_pds4)
                        f.write(line)

        self._finish_product()

    def validate(self) -> None:
        """Validate the PDS4 Inventory Product.

        The Inventory is validated by checking that all the products listed
        are present in the archive.
        """
        logging.info('-- Validating %s...', self.name)

        #
        # Check that all the products are listed in the collection product.
        #
        logging.info("      Check that all the products are in the collection.")

        for product in self.collection.product:
            if not isinstance(product, InventoryPDS4Product):
                product_found = False
                with open(self.path, "r", encoding='utf-8') as c:
                    for line in c:
                        if product.lid in line:
                            product_found = True
                    if not product_found:
                        logging.error(
                            '      Product %s not found. '
                            'Consider increment re-generation.', product.lid)

        logging.info("      OK")
        logging.info("")
