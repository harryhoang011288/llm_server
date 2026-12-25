"""Document search on /mcp: one read-only tool with the same access, limits and usage record as /v1/kb/search."""
from typing import Annotated, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from .api_kb import find_passages
from .grounding import select_evidence, source_excerpt
from .office_mcp import failure, validation_message

TOOL = "search_knowledge_base"
DESCRIPTION = ("Search the user's knowledge base: the policies, manuals, notes and other documents saved on this server. "
               "Returns passages with document name and page. Needs no file_id. Does not search the web.")
MAX_TEXT = 10_000  # characters of passages in one result


class Arguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    collection: Optional[str] = None
    max_results: int = Field(5, ge=1, le=10)


def schema(collections):
    fields = {"query": {"type": "string", "description": "What to look for, in a few words"},
              "max_results": {"type": "integer", "minimum": 1, "maximum": 10}}
    if len(collections) > 1:
        fields["collection"] = {"type": "string", "enum": collections, "description": "Optional: search only this one"}
    return {"type": "object", "properties": fields, "required": ["query"], "additionalProperties": False}


async def search(deps, request, collections, arguments):
    """The tool's result. `collections` are the ones this account may search, never the caller's word for it."""
    try:
        args = Arguments.model_validate(arguments)
    except ValidationError as exc:
        return failure("INVALID_ARGUMENT", validation_message(exc))
    chosen = collections
    if args.collection:
        chosen = [c for c in collections if c.casefold() == args.collection.strip().casefold()]
        if not chosen:
            return failure("INVALID_ARGUMENT", "Choose a collection: " + ", ".join(collections)[:400])
    try:
        found = await find_passages(deps, request, args.query, chosen, args.max_results)
    except HTTPException as exc:  # today's tokens are used up, or the key's own limits
        code = "QUOTA_EXCEEDED" if getattr(exc, "code", None) == "insufficient_quota" else "RATE_LIMITED"
        return failure(code, str(exc.detail))
    passages = []
    for row in select_evidence(found, args.query, MAX_TEXT):
        if text := source_excerpt(row["text"]):
            page = {"page": row["page"]} if row["page"] else {}
            passages.append({"document": row["name"], "collection": row["collection"], **page, "text": text})
    data = {"passages": passages}
    if not passages:
        data["note"] = "No matching passages. Try other words, or say the documents don't answer it."
    return {"success": True, "data": data}
