"""Bounded subprocess for extracting text; never executes PDF actions or scripts."""
import io
import sys
from pypdf import PdfReader

def main():
    raw=sys.stdin.buffer.read(1_000_001)
    if len(raw)>1_000_000:
        return 2
    try:
        reader=PdfReader(io.BytesIO(raw))
        if reader.is_encrypted or len(reader.pages)>30:
            return 2
        parts=[]
        count=0
        for page in reader.pages:
            text=page.extract_text() or ""
            count+=len(text)
            if count>34_000:
                return 2
            parts.append(text)
        sys.stdout.buffer.write("\n".join(parts).encode("utf-8"))
        return 0
    except Exception:
        return 2

if __name__=="__main__":
    sys.exit(main())
