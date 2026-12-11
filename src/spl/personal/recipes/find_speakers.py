def find_speakers(audio: str, speakers: int = 0):
    from splime_task import client

    return client.models.diarize(audio, speakers=speakers or None)
