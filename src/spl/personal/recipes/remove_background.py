from typing import Annotated


def remove_background(
    images: Annotated[
        list[str],
        {
            "json_schema": {
                "type": "array",
                "minItems": 1,
                "maxItems": 16,
                "items": {"type": "string", "maxLength": 108},
            }
        },
    ],
    output: Annotated[str, {"json_schema": {"type": "string", "enum": ["both", "cutout", "mask"]}}] = "both",
):
    from splime_task import client

    return client.models.images.remove_background(images, output=output)
