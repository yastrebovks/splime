def read_text(document: str, pages: str = "all"):
    from splime_task import client

    return client.models.ocr(document, pages=pages)
