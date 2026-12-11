from typing import Annotated


def rerank(
    query: Annotated[str, {"json_schema": {"type": "string", "minLength": 1, "maxLength": 4096}}],
    documents: Annotated[
        list[str],
        {
            "json_schema": {
                "type": "array",
                "minItems": 1,
                "maxItems": 64,
                "items": {"type": "string", "minLength": 1, "maxLength": 8192},
            }
        },
    ],
):
    from splime_task import client

    return client.models.rerank(query, documents)
