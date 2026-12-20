"""Extract explicit code presentation wrappers, never repair or execute Python."""
import ast
import json
import re


def _string(text):
    try:value=ast.literal_eval(text)
    except (ValueError,SyntaxError,TypeError,RecursionError):return None
    return value if isinstance(value,str) else None


def _fence(text):
    match=re.fullmatch(r'```(?:python3?|py)?[ \t]*\r?\n([\s\S]*?)\r?\n```',text)
    return match[1] if match else None


def prepare(source,arguments,maximum_bytes):
    """Accept only whole wrappers and exactly redundant sibling parameters.

    Some model/runtime combinations duplicate an XML parameter inside a
    quoted source value. Its removal is permitted only after a complete code
    wrapper and only when every copied value equals its validated sibling.
    Arbitrary text, executable expressions and mismatched tails stay invalid.
    The original model call remains unchanged; review binds extracted source.
    """
    if not isinstance(source,str) or len(source.encode())>maximum_bytes:return source,None
    text=source.strip();removed=[]
    tags=list(re.finditer(r'(?m)^<parameter=(dependencies|mode)>[ \t]*\r?\n?',text))
    if tags:
        prefix=text[:tags[0].start()].strip()
        wrapped=_string(prefix) is not None or _fence(prefix) is not None
        valid=wrapped
        for index,tag in enumerate(tags):
            raw=text[tag.end():tags[index+1].start() if index+1<len(tags) else len(text)].strip()
            if raw.endswith('</parameter>'):raw=raw[:-len('</parameter>')].strip()
            try:value=json.loads(raw)
            except (ValueError,RecursionError):
                try:value=ast.literal_eval(raw)
                except (ValueError,SyntaxError,TypeError,RecursionError):valid=False;break
            name=tag[1]
            if name not in arguments or type(value) is not type(arguments[name]) or value!=arguments[name]:valid=False;break
        if not valid:return source,None
        text=prefix;removed.append('duplicate_tool_parameter_tail')
    literal=_string(text)
    if literal is not None:text=literal;removed.append('outer_python_string')
    fenced=_fence(text.strip())
    if fenced is not None:text=fenced;removed.append('markdown_code_fence')
    if not removed:return source,None
    return text,{'version':1,'removed':removed,'original_bytes':len(source.encode()),'prepared_bytes':len(text.encode())}
