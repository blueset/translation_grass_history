import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests


def response(status, body=None, headers=None):
    result = requests.Response()
    result.status_code = status
    result.headers.update(headers or {})
    if body is not None:
        result._content = json.dumps(body).encode()
    return result


class ArchiveOCRTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.image = Path(directory.name) / "photo.jpg"
        self.image.write_bytes(b"test JPEG body")
        self.endpoint = "https://example.test/"
        self.result_url = "https://example.test/analyzeResults/test-id"

    def test_submits_binary_image_and_preserves_line_breaks(self):
        from archive_ocr import recognize_text

        with (
            patch("requests.post", return_value=response(202, headers={
                "Operation-Location": self.result_url, "Retry-After": "3",
            })) as post,
            patch("requests.get", side_effect=[
                response(200, {"status": "running"}),
                response(200, {"status": "succeeded", "analyzeResult": {
                    "pages": [{"lines": [{"content": "中文"}, {"content": "English"}]}, {}],
                }}),
            ]) as get,
            patch("time.sleep") as sleep,
        ):
            self.assertEqual(recognize_text(self.image, self.endpoint, "test-key"), "中文\nEnglish")
            self.assertEqual(post.call_args.args[0],
                             "https://example.test/documentintelligence/documentModels/"
                             "prebuilt-read:analyze?api-version=2024-11-30")
            self.assertEqual(post.call_args.kwargs["data"], b"test JPEG body")
            self.assertEqual(post.call_args.kwargs["headers"]["Ocp-Apim-Subscription-Key"], "test-key")
            self.assertEqual([call.args[0] for call in get.call_args_list], [self.result_url] * 2)
            self.assertEqual(sleep.call_args_list[0].args, (3,))

    def test_throttling_without_retry_header_still_retrieves_result(self):
        from archive_ocr import recognize_text

        with (
            patch("requests.post", side_effect=[
                response(429), response(202, headers={"Operation-Location": self.result_url}),
            ]),
            patch("requests.get", side_effect=[
                response(429), response(200, {"status": "succeeded", "analyzeResult": {
                    "pages": [{"pageNumber": 1}],
                }}),
            ]),
            patch("time.sleep"),
        ):
            self.assertEqual(recognize_text(self.image, self.endpoint, "test-key"), "")

    def test_invalid_image_dimensions_keep_the_archive_placeholder(self):
        from archive_ocr import recognize_text

        with patch("requests.post", return_value=response(400, {
            "error": {"code": "InvalidRequest", "innererror": {
                "code": "InvalidContent", "details": [{"code": "InvalidContentDimensions"}],
            }},
        })):
            self.assertEqual(recognize_text(self.image, self.endpoint, "test-key"),
                             "(InvalidImageDimension)")

    def test_failed_analysis_surfaces_service_error(self):
        from archive_ocr import recognize_text

        with (
            patch("requests.post", return_value=response(202, headers={"Operation-Location": self.result_url})),
            patch("requests.get", return_value=response(200, {
                "status": "failed", "error": {"code": "InvalidContent"},
            })),
            patch("time.sleep"),
        ):
            with self.assertRaisesRegex(RuntimeError, "InvalidContent"):
                recognize_text(self.image, self.endpoint, "test-key")

    def test_pending_analysis_does_not_poll_indefinitely(self):
        from archive_ocr import recognize_text

        with (
            patch("requests.post", return_value=response(202, headers={"Operation-Location": self.result_url})),
            patch("requests.get", return_value=response(200, {"status": "running"})),
            patch("time.sleep"),
            patch("time.monotonic", side_effect=[0, 1, 200]),
        ):
            with self.assertRaises(TimeoutError):
                recognize_text(self.image, self.endpoint, "test-key")
