"""Implementation of the Document Collection Class."""
import glob

from .collection import Collection
from ..product import PDS3DocumentProduct


class DocumentCollection(Collection):
    """Class to generate a PDS3 or PDS4 Document Collection.

    :param setup: NPB execution setup object
    :param bundle: Bundle object
    """

    def __init__(self, setup, bundle) -> None:
        """Constructor."""
        if setup.pds_version == "3":
            c_type = "DOCUMENT"
        else:
            # PDS version 4.
            c_type = "document"

        super().__init__(c_type, setup, bundle)

    def get_pds3_documents(self) -> list[PDS3DocumentProduct]:
        """Collects the updated PDS3 documents for the increment.

        :return: The documents added to the collection, in the order found.
        """
        documents = []

        # '**/*.*' matches any name with a dot, at any depth. glob leaves
        # out hidden names, those that start with a dot.
        for file in glob.glob(
            f"{self.setup.staging_directory}/**/*.*", recursive=True
        ):
            if ".txt" in file or ".cat" in file or "aareadme." in file:
                document = PDS3DocumentProduct(self.setup, file)

                if document.new_product:
                    self.add(document)
                    documents.append(document)

        return documents
