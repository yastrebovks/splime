from typing import Annotated


def create_image(
    prompt: Annotated[str, {"json_schema": {"type": "string", "minLength": 1, "maxLength": 32768}}],
    width: Annotated[
        int, {"json_schema": {"type": "integer", "minimum": 256, "maximum": 1024, "multipleOf": 64}}
    ] = 512,
    height: Annotated[
        int, {"json_schema": {"type": "integer", "minimum": 256, "maximum": 1024, "multipleOf": 64}}
    ] = 512,
    count: Annotated[int, {"json_schema": {"type": "integer", "minimum": 1, "maximum": 4}}] = 1,
):
    from splime_task import client

    return client.models.images.generate(prompt, width=width, height=height, count=count)
