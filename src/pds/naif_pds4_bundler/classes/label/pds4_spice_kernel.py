"""Implementation of the PDS4 version of a label for SPICE kernel files.
"""
from .pds4_label import PDS4Label


class SpiceKernelPDS4Label(PDS4Label):
    """Class to generate a non-MK PDS4 SPICE Kernel Label.

    :param product: SPICE Kernel product to be labeled
    """

    # Missions, observers and targets are read from the product, not setup.
    _context_from_product = True

    def __init__(self, product) -> None:
        """Constructor."""
        # PDSLabel.__init__ sets self.setup from product.setup.
        super().__init__(product)

        self._template = self._resolve_template(
            "template_product_spice_kernel.xml")

        #
        # Fields from Kernels
        #
        self._label_fields["FILE_NAME"] = product.name
        self._label_fields["PRODUCT_LID"] = self.product.lid
        # A kernel is binary when its extension starts with 'b'.
        extension = product.name.split(".")[-1]
        self._label_fields["FILE_FORMAT"] = (
            "Binary" if extension[0].lower() == "b" else "Character")
        self._label_fields["START_TIME"] = product.start_time
        self._label_fields["STOP_TIME"] = product.stop_time
        self._label_fields["KERNEL_TYPE_ID"] = product.type.upper()
        self._label_fields["PRODUCT_VID"] = self.product.vid
        self._label_fields["SPICE_KERNEL_DESCRIPTION"] = product.description
