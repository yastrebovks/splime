from typing import Annotated


def read_aloud(
    text: Annotated[str, {"json_schema": {"type": "string", "minLength": 1, "maxLength": 32768}}],
    voice: str = "",
    speed: Annotated[float, {"json_schema": {"type": "number", "minimum": 0.5, "maximum": 2.0}}] = 1.0,
):
    from splime_task import client

    return client.models.speak(text, voice=voice or None, speed=speed)
