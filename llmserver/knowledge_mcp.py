"""Document search on /mcp: one read-only tool with the same access, limits and usage record as /v1/kb/search."""
from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from .api_kb import find_passages
from .grounding import select_evidence, source_excerpt
from .office_mcp import failure, validation_message

TOOL = "search_knowledge_base"
DESCRIPTION = ("Look up facts in the user's own documents (knowledge base): policies, how-tos, manuals, prices, contacts, "
               "contracts. Use it first when a question is about their work, company, products or equipment, even if it "
               "doesn't mention documents. Needs no file_id.")
MAX_TEXT = 10_000  # characters of passages in one result


class Arguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    max_results: int = Field(5, ge=1, le=10)


# No field for a collection: a 4B model sometimes filled it in unasked with the wrong one, and then found nothing.
SCHEMA = {"type": "object", "required": ["query"], "additionalProperties": False, "properties": {
    "query": {"type": "string", "description": "What to look for, in a few words"},
    "max_results": {"type": "integer", "minimum": 1, "maximum": 10, "description": "Number of passages, 5 if left out"}}}


async def search(deps, request, collections, arguments):
    """The tool's result. `collections` are all the ones this account may search."""
    try:
        args = Arguments.model_validate(arguments)
    except ValidationError as exc:
        return failure("INVALID_ARGUMENT", validation_message(exc))
    try:
        found = await find_passages(deps, request, args.query, collections, args.max_results)
    except HTTPException as exc:  # today's tokens are used up, or the key's own limits
        code = "QUOTA_EXCEEDED" if getattr(exc, "code", None) == "insufficient_quota" else "RATE_LIMITED"
        return failure(code, str(exc.detail))
    passages = []
    for row in select_evidence(found, args.query, MAX_TEXT):
        if text := source_excerpt(row["text"]):
            page = {"page": row["page"]} if row["page"] else {}
            above = {"heading": heading} if (heading := source_excerpt(row.get("heading") or "")) else {}
            passages.append({"document": row["name"], "collection": row["collection"], **page, **above, "text": text,
                             **({"scan": True} if row.get("scan") else {})})
    data = {"passages": passages}
    if not passages:
        data["note"] = "No matching passages. Try other words, or say the documents don't answer it."
    return {"success": True, "data": data}
