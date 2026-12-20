"""Owner-imported profile facts. Neither a catalog signature nor a quality claim."""
from copy import deepcopy
from .validation import digest

# Pinned llama.h ftype values; other values remain explicitly unknown.
QUANTS={0:'F32',1:'F16',2:'Q4_0',3:'Q4_1',7:'Q8_0',8:'Q5_0',9:'Q5_1',10:'Q2_K',11:'Q3_K_S',
        12:'Q3_K_M',13:'Q3_K_L',14:'Q4_K_S',15:'Q4_K_M',16:'Q5_K_S',17:'Q5_K_M',18:'Q6_K',19:'IQ2_XXS',20:'IQ2_XS',21:'Q2_K_S',22:'IQ3_XS',23:'IQ3_XXS',24:'IQ1_S',25:'IQ4_NL',26:'IQ3_S',27:'IQ3_M',28:'IQ2_S',29:'IQ2_M',30:'IQ4_XS',31:'IQ1_M',32:'BF16',36:'TQ1_0',37:'TQ2_0',38:'MXFP4_MOE',39:'NVFP4',40:'Q1_0',41:'Q2_0',42:'F8_E4M3'}

def metadata_summary(raw):
    keys=('format','architecture','context_tokens','tensor_count','metadata_bytes','metadata_digest','tokenizer_digest',
          'template_digest','template_source','tensor_integrity','runtime_self_test','split')
    return {**{k:deepcopy(raw.get(k)) for k in keys},'facts':{k:(v[:2048] if isinstance(v,str) else v) for k,v in raw.get('facts',{}).items()}}


def geometry(metadata):
    a=metadata['architecture'];f=metadata['facts']
    if not isinstance(a,str):return None
    layers=f.get(a+'.block_count');embedding=f.get(a+'.embedding_length');heads=f.get(a+'.attention.head_count')
    kv=f.get(a+'.attention.head_count_kv',heads)
    if any(type(n) is not int or not 0<n<=65536 for n in (layers,embedding,heads,kv)) or embedding%heads:return None
    key=f.get(a+'.attention.key_length',embedding//heads);value=f.get(a+'.attention.value_length',embedding//heads)
    if any(type(n) is not int or not 0<n<=65536 for n in (key,value)):return None
    # F16 K and V, every layer: conservative for sliding/hybrid layers.
    return layers*kv*(key+value)*2


def memory_geometry(metadata):
    """Full-layer KV is an upper estimate, not proof of absent recurrence."""
    architecture=metadata.get('architecture');facts=metadata.get('facts',{})
    # Exact gpt-oss name/attention+MoE KV graph: pinned b12722/e6443bd7e,
    # llama-arch.cpp and models/openai-moe.cpp; no inferred architecture aliases.
    attention_only=architecture in {'llama','qwen2','qwen2moe','qwen3','qwen3moe',
        'gemma','gemma2','gemma3','phi2','phi3','mistral','mixtral','gpt-oss'}
    recurrent=any('.ssm.' in key or '.recurrent.' in key for key in facts)
    kv=geometry(metadata)
    return {'kv_bytes_per_token':kv,'recurrent_bytes':0 if attention_only and not recurrent else None,
        'unknown_memory_terms':(['kv_bytes'] if kv is None else [])+([] if attention_only and not recurrent else ['recurrent_bytes'])}


def import_memory_margin(profile):
    # Separate qualification allowance, not an observed peak or 50% of files.
    return 1 << 30


def make_profile(job_id,name,weights,metadata,lineage,license,*,template=None,projector=None,runtime,task='chat',weight_files=None):
    source={k:weights[k] for k in ('kind','repo','revision','filename') if k in weights}
    source['sha256']=weights['sha256']
    memory=memory_geometry(metadata);kv=memory['kv_bytes_per_token'];filetype=metadata['facts'].get('general.file_type')
    weight_files=weight_files or [weights]
    def manifest_file(file,role):
        if file.get('kind')=='cached_component':
            # Shared content belongs to the blob store, never another import's
            # disposable directory. The ordinary setup verifies it again.
            return {k:deepcopy(v) for k,v in file['component'].items() if k not in ('role','optional','import_id')}
        return {'name':file.get('managed_name','weights.gguf' if role=='weights' else 'projector.gguf'),
            'format':'gguf','bytes':file['bytes'],'sha256':file['sha256'],'import_id':job_id,
            'sources':[file['source']] if file.get('source') else []}
    files=[manifest_file(f,'weights') for f in weight_files]
    if len(files)>1:source['shards']=[{k:f[k] for k in ('filename','bytes','sha256')} for f in weight_files]
    components=[{'role':'weights',**deepcopy(f)} for f in files]
    if projector:
        files.append(manifest_file(projector,'projector'))
        components.append({'role':'projector',**deepcopy(files[-1])})
    total_bytes=sum(f['bytes'] for f in files)
    template_digest=template.get('sha256') if template else None
    projector_digest=projector.get('sha256') if projector else None
    identity={'weights_sha256':weights['sha256'],'metadata_digest':metadata['metadata_digest'],'source':source,
              'lineage':lineage,'license':license,'template_override_sha256':template_digest,'projector_sha256':projector_digest}
    tasks={'chat':{},'vision.describe':{}} if projector else {task:{}}
    return {'id':'import-'+job_id,'title':name,'kind':'embedding' if task=='text.embed' else 'chat','tasks':tasks,'bytes':total_bytes,'files':files,'components':components,
        'modalities':{'input':['text','image'] if projector else ['text'],'output':['vector'] if task=='text.embed' else ['text']},
        'revision':digest(identity),'origin':'imported','signature_status':'Imported — not catalog-signed',
        'source_identity':source,'source':weights.get('source'),'metadata':deepcopy(metadata),'lineage':deepcopy(lineage),
        'lineage_status':'Owner-supplied labels; hashes identify these files, not the truth of the supplied ancestry.',
        'license':license or 'Not provided','license_url':None,'license_status':'Owner supplied; not verified by the catalog',
        'languages':['Not provided'],'quantization':QUANTS.get(filetype,'Unknown GGUF file type '+str(filetype)),
        'template_source':'Not applicable · embeddings' if task=='text.embed' else 'Explicit Jinja data' if template else 'Embedded GGUF template','template_sha256':template_digest,'template_bytes':template.get('bytes') if template else None,
        'projector_sha256':projector_digest,'projector':deepcopy(projector),
        'projector_use':'Configured for llama.cpp --mmproj. Pair compatibility and image quality are unmeasured until a real runtime check.' if projector else 'No projector selected; this profile accepts text inputs.',
        'layers':metadata['facts'].get(metadata['architecture']+'.block_count'),
        'kv_method':'Full-layer F16 KV upper estimate from GGUF geometry' if kv is not None else 'Unknown: GGUF memory geometry is incomplete',
        **memory,'compatibility_unknown':kv is None,
        'estimate_margin_bytes':import_memory_margin({}),
        'estimate_method':'Full-layer F16 KV upper estimate, separate workspace and a 1 GiB import qualification allowance. Unknown recurrent expenses remain unknown. Not a measurement.',
        'selected_runtime':{'release':runtime['release'],'archive_sha256':runtime['sha256'],'runtime_self_test':'NOT_RUN'},
        'approval_notice':'Importing verifies file identity. Qualify on this computer to measure tools, schema support and speed.'}
