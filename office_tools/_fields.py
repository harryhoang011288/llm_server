"""What the arguments of several Office steps have in common. Apps read the descriptions."""
from typing import Annotated

from pydantic import Field
FileId = Annotated[str, Field(min_length=8, max_length=64, description="Exact file_id from a tool or upload")]
Offset = Annotated[int, Field(ge=0)]
PageSize = Annotated[int, Field(ge=1, le=50)]
Chars = Annotated[int, Field(ge=1, le=8000)]
Body = Annotated[str, Field(min_length=1, max_length=16000)]
