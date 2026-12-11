from typing import Annotated


def edit_image(
    image: str,
    prompt: Annotated[str, {"json_schema": {"type": "string", "minLength": 1, "maxLength": 32768}}],
    strength: Annotated[float, {"json_schema": {"type": "number", "minimum": 0, "maximum": 1}}] = 1.0,
):
    from splime_task import client

    return client.models.images.edit(image, prompt, strength=strength)
