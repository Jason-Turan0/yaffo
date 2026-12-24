"""Why an ML model can't be used. Shared by the face and label models."""


class ModelUnavailable(Exception):
    """The model can't run in this process."""


class ModelNotInstalled(ModelUnavailable):
    """Its files aren't on disk. They may still be downloading, so look again next time."""


class ModelLoadFailed(ModelUnavailable):
    """Its files are on disk but don't load."""
