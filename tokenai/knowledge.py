import asyncio
import hashlib
import io
import json
import re
from contextlib import suppress

from .security import DomainError, require_clean

FILE_LIMIT=1_000_000
CHUNK_COUNT=32
DOCUMENT_CHARS=34_000
PARSE_LIMIT=7


def lexical_terms(text):
    return list(dict.fromkeys(w.casefold() for w in re.findall(r"[^\W_]{3,30}",text, flags=re.UNICODE)))[:16]


def chunks(text):
    text=text.strip()
    if not text:
        raise DomainError("document_empty")
    if len(text)>DOCUMENT_CHARS:
        raise DomainError("document_large")
    return [text[i:i+1150] for i in range(0,len(text),1070)][:CHUNK_COUNT]


def _child_limits():
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (4,5))
    resource.setrlimit(resource.RLIMIT_AS, (256*1024*1024,256*1024*1024))
    resource.setrlimit(resource.RLIMIT_CORE, (0,0))


async def parse_file(name, data):
    if not 0<len(data)<=FILE_LIMIT:
        raise DomainError("document_large")
    ext=name.rsplit(".",1)[-1].lower()
    if ext not in {"pdf","txt","md","markdown","json"}:
        raise DomainError("document_format")
    try:
        if ext=="pdf":
            import sys
            proc=await asyncio.create_subprocess_exec(
                sys.executable,"-m","tokenai.pdf_worker",
                stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,preexec_fn=_child_limits,
            )
            try:
                output,_=await asyncio.wait_for(proc.communicate(data), timeout=PARSE_LIMIT)
                if proc.returncode:
                    raise DomainError("document_format")
                body=output.decode("utf-8")
            except (TimeoutError,asyncio.CancelledError):
                with suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
                raise
        else:
            body=data.decode("utf-8-sig")
            if ext=="json":
                body=json.dumps(json.loads(body),ensure_ascii=False,indent=2)
    except (ValueError,RecursionError,TimeoutError,OSError) as exc:
        raise DomainError("document_format") from None
    name=require_clean(name)[:180]
    return name, hashlib.sha256(data).hexdigest(),chunks(require_clean(body))
