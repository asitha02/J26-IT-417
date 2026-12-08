import unittest
from unittest.mock import Mock, patch

import app.core.config as config
from google.genai.errors import APIError

# Avoid connecting to a developer's real database during test imports.
config.MONGODB_URI = None

from fastapi.testclient import TestClient
from pymongo.errors import PyMongoError

from app.api.routes import generate as generate_route
from app.api.routes import export as export_route
from app.services import llm
from app.services import translator
from app.services.llm import LLMConfigurationError, LLMProviderError
from main import app


class TranslatorSpeedTests(unittest.TestCase):
    def test_sentences_are_translated_in_batches_and_original_order(self):
        batches = []

        class FakeBatch(dict):
            def to(self, device):
                return self

        class FakeTokenizer:
            src_lang = None

            def convert_tokens_to_ids(self, language):
                return 1

            def __call__(self, texts, **kwargs):
                batches.append(list(texts))
                return FakeBatch(texts=texts)

            def batch_decode(self, output, **kwargs):
                return output

        class FakeModel:
            def generate(self, texts, **kwargs):
                return [f"si:{text}" for text in texts]

        sentences = ["long sentence", "x", "middle", "four", "y"]
        with patch.object(
            translator, "_load", return_value=(FakeTokenizer(), FakeModel(), "cpu")
        ):
            translated = translator.translate_sentences(sentences)

        self.assertEqual(translated, [f"si:{text}" for text in sentences])
        self.assertEqual([len(batch) for batch in batches], [4, 1])


class GenerateApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.database = Mock()
        self.database.kb_items.find.return_value.limit.return_value = [
            {"kb_id": "kb_00001", "type": "fact", "text": "A test fact."}
        ]

    def test_gemini_api_diagnostic_is_preserved(self):
        provider_error = APIError(
            429, {"error": {"message": "Quota exceeded for this model."}}
        )
        with (
            patch.object(llm, "LLM_API_KEY", "test-key"),
            patch.object(llm, "LLM_MODEL", "test-model"),
            patch.object(llm, "LLM_PROVIDER", "gemini"),
            patch("google.genai.Client") as client_factory,
            self.assertLogs("app.services.llm", level="ERROR"),
        ):
            client_factory.return_value.models.generate_content.side_effect = provider_error
            with self.assertRaises(LLMProviderError) as raised:
                llm.complete("test prompt")

        self.assertIn("429", str(raised.exception))
        self.assertIn("Quota exceeded", str(raised.exception))

    def test_gemini_service_overload_tries_fallback_models(self):
        overloaded = APIError(
            503, {"error": {"message": "This model is currently experiencing high demand."}}
        )
        fallback_response = Mock(text="Generated with fallback.")
        with (
            patch.object(llm, "LLM_API_KEY", "test-key"),
            patch.object(llm, "LLM_MODEL", "gemini-3.5-flash-lite"),
            patch.object(llm, "LLM_PROVIDER", "gemini"),
            patch("google.genai.Client") as client_factory,
        ):
            client_factory.return_value.models.generate_content.side_effect = [
                overloaded,
                overloaded,
                fallback_response,
            ]
            result = llm.complete("test prompt")

        self.assertEqual(result, "Generated with fallback.")
        calls = client_factory.return_value.models.generate_content.call_args_list
        self.assertEqual(
            [call.kwargs["model"] for call in calls],
            ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.1-flash-lite"],
        )

    def test_all_gemini_models_overloaded_returns_clear_error(self):
        overloaded = APIError(
            503, {"error": {"message": "This model is currently experiencing high demand."}}
        )
        with (
            patch.object(llm, "LLM_API_KEY", "test-key"),
            patch.object(llm, "LLM_MODEL", "gemini-3.5-flash-lite"),
            patch.object(llm, "LLM_PROVIDER", "gemini"),
            patch("google.genai.Client") as client_factory,
            self.assertLogs("app.services.llm", level="ERROR"),
        ):
            client_factory.return_value.models.generate_content.side_effect = [
                overloaded,
                overloaded,
                overloaded,
            ]
            with self.assertRaises(LLMProviderError) as raised:
                llm.complete("test prompt")

        self.assertIn("currently overloaded", str(raised.exception))
        self.assertIn("Last error", str(raised.exception))

    def test_provider_failure_returns_bad_gateway(self):
        with (
            patch.object(generate_route, "require_db", return_value=self.database),
            patch.object(
                generate_route,
                "generate",
                side_effect=LLMProviderError("Provider unavailable."),
            ),
        ):
            response = self.client.post(
                "/generate", json={"output_type": "summary", "language": "en"}
            )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["detail"], "Provider unavailable.")

    def test_missing_llm_configuration_returns_service_unavailable(self):
        with (
            patch.object(generate_route, "require_db", return_value=self.database),
            patch.object(
                generate_route,
                "generate",
                side_effect=LLMConfigurationError("LLM_API_KEY is not configured."),
            ),
        ):
            response = self.client.post(
                "/generate", json={"output_type": "summary", "language": "en"}
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn("LLM_API_KEY", response.json()["detail"])

    def test_sinhala_model_out_of_memory_returns_service_unavailable(self):
        import torch

        with (
            patch.object(generate_route, "require_db", return_value=self.database),
            patch.object(generate_route, "generate", return_value="Generated text."),
            patch.object(
                generate_route,
                "translate_with_pairs",
                side_effect=torch.OutOfMemoryError("simulated"),
            ),
        ):
            response = self.client.post(
                "/generate", json={"output_type": "summary", "language": "si"}
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn("600M NLLB model", response.json()["detail"])

    def test_database_write_failure_returns_service_unavailable(self):
        self.database.generated_content.insert_one.side_effect = PyMongoError(
            "simulated database failure"
        )
        with (
            patch.object(generate_route, "require_db", return_value=self.database),
            patch.object(generate_route, "generate", return_value="Generated text."),
        ):
            response = self.client.post(
                "/generate", json={"output_type": "summary", "language": "en"}
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn("MongoDB became unavailable", response.json()["detail"])


class ExportApiTests(unittest.TestCase):
    def test_generated_pdf_download(self):
        database = Mock()
        database.generated_content.find_one.return_value = {
            "output_type": "summary",
            "language": "si",
            "content": "පරිගණක ජාලය සංකල්පයක්.",
        }
        client = TestClient(app)

        with patch.object(export_route, "require_db", return_value=database):
            response = client.get(
                "/export/generated.pdf",
                params={"output_type": "summary", "language": "si"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertIn("attachment", response.headers["content-disposition"])
        self.assertTrue(response.content.startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
