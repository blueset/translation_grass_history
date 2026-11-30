import time
from collections.abc import Callable
from pathlib import Path

import requests


def _retry_delay(response: requests.Response) -> int:
    value = response.headers.get("Retry-After", "")
    return max(1, int(value)) if value.isascii() and value.isdigit() else 2


def _retry_throttled(request: Callable[[], requests.Response], deadline: float) -> requests.Response:
    response = request()
    while response.status_code == 429:
        delay = _retry_delay(response)
        if time.monotonic() + delay >= deadline:
            response.raise_for_status()
        print(f"OCR throttled, retrying in {delay} seconds", flush=True)
        time.sleep(delay)
        response = request()
    return response


def _has_dimension_error(error: dict) -> bool:
    inner = error.get("innererror")
    return (
        error.get("code") == "InvalidContentDimensions"
        or (inner is not None and _has_dimension_error(inner))
        or any(_has_dimension_error(detail) for detail in error.get("details", []))
    )


def recognize_text(path: str | Path, endpoint: str, subscription_key: str) -> str:
    print("Recognizing text in", path, flush=True)
    auth = {"Ocp-Apim-Subscription-Key": subscription_key}
    url = f"{endpoint.rstrip('/')}/documentintelligence/documentModels/prebuilt-read:analyze?api-version=2024-11-30"
    image = Path(path).read_bytes()
    deadline = time.monotonic() + 120

    response = _retry_throttled(
        lambda: requests.post(
            url, headers={**auth, "Content-Type": "application/octet-stream"},
            data=image, timeout=30,
        ),
        deadline,
    )
    if response.status_code == 400 and _has_dimension_error(response.json()["error"]):
        print("OCR skipped: image dimensions are outside the Azure limits", flush=True)
        return "(InvalidImageDimension)"
    response.raise_for_status()
    result_url = response.headers["Operation-Location"]

    while (remaining := deadline - time.monotonic()) > 0:
        delay = _retry_delay(response)
        if delay >= remaining:
            break
        time.sleep(delay)
        response = _retry_throttled(
            lambda: requests.get(result_url, headers=auth, timeout=30), deadline,
        )
        response.raise_for_status()
        result = response.json()
        status = result["status"]
        if status == "succeeded":
            return "\n".join(
                line["content"]
                for page in result["analyzeResult"]["pages"]
                for line in page.get("lines", [])
            )
        if status not in ("notStarted", "running"):
            error = result.get("error", {})
            if _has_dimension_error(error):
                print("OCR skipped: image dimensions are outside the Azure limits", flush=True)
                return "(InvalidImageDimension)"
            raise RuntimeError(f"Document Intelligence analysis ended with status {status}: {error}")
    raise TimeoutError("Timed out waiting for Document Intelligence OCR")
