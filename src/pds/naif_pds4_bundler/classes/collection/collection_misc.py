"""Implementation of the PDS4 Miscellaneous Collection Class."""
from .collection import Collection


class MiscellaneousCollection(Collection):
    """Class to generate a PDS4 or PDS3 Miscellaneous Collection.

    :param setup:   NPB execution setup object
    :param bundle:  Bundle object
    :param kernels: Kernel List object
    """

    def __init__(self, setup, bundle, kernels) -> None:
        """Constructor."""
        if setup.pds_version == "4":
            c_type = "miscellaneous"
        else:
            c_type = "extras"

        #
        # Included for OrbNum files observers and targets.
        #
        self.list = kernels

        super().__init__(c_type, setup, bundle)
