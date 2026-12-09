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
            self.type = "miscellaneous"
        else:
            self.type = "extras"

        #
        # Included for OrbNum files observers and targets.
        #
        self.list = kernels

        super().__init__(self.type, setup, bundle)

    @property
    def kind(self) -> str:
        """Type of PDS Miscellaneous Collection.
        """
        return self.type
