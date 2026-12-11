def document_to_markdown(document: str, pages: str = 'all'):
    from splime_task import client
    result = client.models.ocr(document, pages=pages)
    return {'markdown': '\n\n'.join(page['markdown'] for page in result['pages']),
            'pages': result['pages']}
