"""Owner API compatibility over the shared stdlib artifact preview engine."""
from . import artifact_preview as engine
from .local_python.service import PythonFailure

PREVIEW_BYTES=engine.PREVIEW_BYTES
PREVIEW_ROWS=engine.PREVIEW_ROWS
PREVIEW_COLUMNS=engine.PREVIEW_COLUMNS
CELL_CHARS=engine.CELL_CHARS
XML_BYTES=engine.XML_BYTES


def _call(name,*args,**kwargs):
    try:return getattr(engine,name)(*args,**kwargs)
    except engine.ArtifactPreviewError as exc:
        raise PythonFailure(exc.code,422,exc.public_message) from None


def checked_options(value):return _call('checked_options',value)
def csv_preview(stream,options,size):return _call('csv_preview',stream,options,size)
def xlsx_preview(stream,options):return _call('xlsx_preview',stream,options)
def file_preview(stream,metadata,options):return _call('file_preview',stream,metadata,options)
