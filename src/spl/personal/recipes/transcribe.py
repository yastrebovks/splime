def transcribe(audio: str, language: str = "auto"):
    """Use a media reference explicitly supplied to this Function."""
    from splime_task import client

    return client.models.transcribe(audio, language=language)
