from typing import Literal

import torch
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from pymongo.errors import PyMongoError

from app.db.mongo import require_db
from app.services.consistency import check_consistency
from app.services.generator import generate
from app.services.llm import LLMConfigurationError, LLMProviderError
from app.services.translator import translate_with_pairs

router = APIRouter(prefix="/generate", tags=["generate"])


class GenerateRequest(BaseModel):
    output_type: Literal["summary", "notes", "quiz"]
    language: Literal["en", "si"] = "en"
    kb_ids: list[str] | None = None


@router.post("")
def generate_content(req: GenerateRequest):
    db = require_db()
    query = {"kb_id": {"$in": req.kb_ids}} if req.kb_ids else {}
    items = list(db.kb_items.find(query, {"_id": 0, "embedding": 0}).limit(200))
    if not items:
        raise HTTPException(404, "No KB items found. Run /fusion/run first.")

    try:
        english = generate(req.output_type, items)
    except LLMConfigurationError as exc:
        raise HTTPException(503, str(exc)) from exc
    except LLMProviderError as exc:
        raise HTTPException(502, str(exc)) from exc

    doc = {
        "output_type": req.output_type,
        "language": req.language,
        "content_en": english,
        "content": english,
        "kb_ids": [i["kb_id"] for i in items],
    }
    if req.language == "si":
        try:
            sinhala, pairs = translate_with_pairs(english, target="si")
            doc["content"] = sinhala
            doc["consistency"] = check_consistency(pairs)
        except (torch.OutOfMemoryError, MemoryError) as exc:
            raise HTTPException(
                503,
                "The translation or consistency model ran out of memory. Use the "
                "600M NLLB model or free available memory, then restart the backend.",
            ) from exc
        except OSError as exc:
            raise HTTPException(
                503,
                "A translation or consistency model could not be loaded. Check the "
                "model download and available disk space, then retry.",
            ) from exc

    try:
        db.generated_content.insert_one(dict(doc))
    except PyMongoError as exc:
        raise HTTPException(
            503,
            "MongoDB became unavailable while saving generated content. Check the "
            "database connection and retry.",
        ) from exc
    return doc