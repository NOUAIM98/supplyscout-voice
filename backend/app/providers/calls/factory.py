from ...config import Settings
from .base import CallProvider
from .fake import FakeCallProvider


def create_call_provider(settings: Settings) -> CallProvider:
    if settings.call_provider_mode == "fake":
        return FakeCallProvider()
    # Phase 2: the Vapi adapter is selected here.
    raise RuntimeError(f"Unsupported call provider mode: {settings.call_provider_mode}")
