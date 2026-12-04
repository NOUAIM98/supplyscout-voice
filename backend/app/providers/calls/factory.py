from ...config import Settings
from .base import CallProvider
from .fake import FakeCallProvider
from .vapi import VapiCallProvider


def create_call_provider(settings: Settings) -> CallProvider:
    if settings.call_provider_mode == "fake":
        return FakeCallProvider()
    if settings.call_provider_mode == "vapi":
        missing = [
            name for name, value in (
                ("VAPI_API_KEY", settings.vapi_api_key),
                ("VAPI_ASSISTANT_ID", settings.vapi_assistant_id),
                ("VAPI_PHONE_NUMBER_ID", settings.vapi_phone_number_id),
                # Without it no qualification could ever be read from a report.
                ("VAPI_STRUCTURED_OUTPUT_ID", settings.vapi_structured_output_id),
                # Without it no call result could ever be accepted back.
                ("VAPI_WEBHOOK_HMAC_SECRET", settings.vapi_webhook_hmac_secret),
            ) if not _present(value)
        ]
        if missing:
            raise RuntimeError("Vapi mode requires " + ", ".join(missing))
        if not settings.vapi_base_url.startswith("https://"):
            raise RuntimeError("VAPI_BASE_URL must use https")
        return VapiCallProvider(
            api_key=settings.vapi_api_key.get_secret_value(),
            assistant_id=settings.vapi_assistant_id,
            phone_number_id=settings.vapi_phone_number_id,
            base_url=settings.vapi_base_url,
            timeout=settings.vapi_request_timeout_seconds,
        )
    raise RuntimeError(f"Unsupported call provider mode: {settings.call_provider_mode}")


def _present(value: object) -> bool:
    if value is None:
        return False
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return bool(str(value).strip())
