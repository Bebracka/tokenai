"""Narrow abuse safeguards, not a complete content classifier."""
import re

BLOCKS = [
    re.compile(r"(?is)\b(?:steal|exfiltrate|dump)\b.{0,65}\b(?:passwords?|credentials?|session cookies)\b"),
    re.compile(r"(?is)\b(?:build|write|deploy)\b.{0,65}\b(?:ransomware|credential stealer|phishing kit)\b"),
    re.compile(r"(?is)\b(?:make|build|manufacture)\b.{0,45}\b(?:pipe bomb|bioweapon|nerve agent)\b"),
    re.compile(r"(?is)\b(?:украсть|укради|похитить)\b.{0,60}\b(?:пароли|куки|учётные данные)\b"),
    re.compile(r"(?is)\b(?:создай|сделай|напиши)\b.{0,60}\b(?:вымогатель|фишинг-кит|биооружие)\b"),
]


def blocked(text: str) -> bool:
    return any(p.search(text) for p in BLOCKS)
