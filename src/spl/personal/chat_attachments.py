"""Attachment transport capabilities, independent of model catalogue labels.

The shared preparation layer produces text or original media. This adapter
describes only the content parts understood by the selected transport. A
configured projector permits an image attempt; it does not certify that the
weights/projector pair will run or understand an image correctly.
"""
from copy import deepcopy

PROTOCOL='openai-chat-completions'


def target_for_profile(profile,installed=None):
    """Describe an actual local setup, never infer vision from its task names.

    ``installed`` is LocalAI.model(profile_id), whose verified component roles
    are also used to construct the runtime command. A manifest or a legacy
    top-level projector declaration alone is not an installed component.
    """
    engine=profile.get('engine',{})
    engine=engine.get('id') if isinstance(engine,dict) else engine
    target={'protocol':PROTOCOL,'backend':'local','engine':engine or 'unknown',
            'profile_id':profile.get('id') or profile.get('profile_id'),
            'native_images':None,'native_audio':None,'native_files':None}
    if engine=='llama.cpp':
        installed=installed or {}
        roles=installed.get('task_components',{}) if installed.get('state')=='ready' and installed.get('hash_verified') is True else {}
        projector=bool(roles.get('projector'))
        target.update(native_images=projector,native_files=False,native_audio=False,
                      capability_source='verified_runtime_components')
        # Audio additionally needs an explicitly declared audio input. An image
        # projector alone is not evidence that this setup accepts audio.
        if projector and 'audio' in profile.get('modalities',{}).get('input',[]):
            target['native_audio']=True
    return target


def target_for_remote():
    """The configured service currently speaks Chat Completions only.

    Unknown capabilities are tried through that protocol. We do not identify a
    provider by hostname or a model-name substring, and do not silently switch
    to a different provider or model when the request is refused.
    """
    return {'protocol':PROTOCOL,'backend':'remote','engine':'provider',
            'native_images':None,'native_audio':None,'native_files':None,
            'capability_source':'provider_unverified'}


def checked_target(target):
    if target is None:return None
    if not isinstance(target,dict) or target.get('protocol')!=PROTOCOL:
        from .local_python.service import PythonFailure
        raise PythonFailure('chat_attachment_protocol_unavailable',422,
                            'This attachment transport is not available. The uploaded files are kept.')
    value=deepcopy(target)
    for key in ('native_images','native_audio','native_files'):
        if value.get(key) is not None and type(value[key]) is not bool:
            from .local_python.service import PythonFailure
            raise PythonFailure('chat_attachment_protocol_unavailable',422,
                                'This attachment transport has invalid capabilities. The uploaded files are kept.')
    return value


def native_part(raw,media_type,filename,data,target):
    """Encode only protocol parts permitted by this exact transport setup."""
    explicit=target is not None;target=target or {}
    if media_type.startswith('image/'):
        if target.get('native_images') is not False:
            return {'type':'image_url','image_url':{'url':data}},'original_image'
        return None,'metadata_only'
    if media_type.startswith('audio/') and explicit and target.get('native_audio') is not False:
        # Chat Completions input_audio has explicit supported formats, not a
        # generic data URI. Preserve every byte; never relabel/transcode here.
        format={'audio/wav':'wav','audio/x-wav':'wav','audio/mpeg':'mp3'}.get(media_type)
        if format:
            import base64
            return {'type':'input_audio','input_audio':{'data':base64.b64encode(raw).decode('ascii'),'format':format}},'original_audio'
    if target.get('native_files') is not False:
        return {'type':'file','file':{'filename':filename,'file_data':data}},'original_file'
    return None,'metadata_only'
