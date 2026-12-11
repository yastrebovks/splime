from typing import Annotated


def upscale_image(
    image: str,
    scale: Annotated[int, {"json_schema": {"type": "integer", "enum": [2, 4]}}] = 4,
):
    from splime_task import client

    return client.models.images.upscale(image, scale=scale)
