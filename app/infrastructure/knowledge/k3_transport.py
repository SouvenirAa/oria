"""Explicit bounded gzip overlay; the compressed original remains the source identity."""
from __future__ import annotations

from copy import deepcopy
import gzip
import json
from pathlib import Path
import time
from typing import Any
import zlib

from .contracts import SourceRegion, file_sha256, identity, source_path
from .k3_parsing import _document, parse_document

DECODER_VERSION = "oria.knowledge.k3.gzip.v1"
MAX_DECODED_BYTES = 32 * 1024 * 1024
_IDS = {"element_id", "table_id", "logical_table_id", "cell_id", "note_id", "figure_id", "span_id", "queue_id"}
_SOURCE_VALUES = {"original_value", "original_rows", "source_query_context", "catalog_metadata"}


def decode_gzip_bounded(path: Path, max_decoded_bytes: int = MAX_DECODED_BYTES) -> bytes:
    """CRC-checked streaming decode; never allocate an unbounded decoded payload."""
    if type(max_decoded_bytes) is not int or not 0 < max_decoded_bytes <= MAX_DECODED_BYTES:
        raise ValueError("Invalid decoded byte limit")
    pieces = []
    total = 0
    try:
        with path.open("rb") as raw:
            if raw.read(3) != b"\x1f\x8b\x08":
                raise ValueError("Source is not a gzip stream")
            raw.seek(0)
            with gzip.GzipFile(fileobj=raw, mode="rb") as stream:
                while True:
                    block = stream.read(min(65536, max_decoded_bytes - total + 1))
                    if not block:
                        break
                    total += len(block)
                    if total > max_decoded_bytes:
                        raise ValueError("Decoded gzip exceeds byte limit")
                    pieces.append(block)
    except (gzip.BadGzipFile, EOFError, zlib.error) as error:
        raise ValueError("Invalid or truncated gzip stream") from error
    return b"".join(pieces)


def _collect_ids(value: Any, original_document: dict, decoded_sha: str, result: dict) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key in _SOURCE_VALUES:
                continue
            if key in _IDS and isinstance(child,str):
                result.setdefault(child, identity(child.partition(":")[0], original_document["document_id"],
                                                  original_document["source_sha256"], decoded_sha, child))
            else:
                _collect_ids(child, original_document, decoded_sha, result)
    elif isinstance(value,list):
        for child in value:
            _collect_ids(child, original_document, decoded_sha, result)


def _remap(value: Any, original: dict, decoded_sha: str, decoded_path: str, transform: dict, ids: dict) -> Any:
    if isinstance(value,list):
        return [_remap(v,original,decoded_sha,decoded_path,transform,ids) for v in value]
    if isinstance(value,dict):
        if "coordinate_space" in value and "source_sha256" in value:
            region = {**value,"source_sha256":original["source_sha256"],
                      "transform":{**value.get("transform",{}),**transform}}
            return SourceRegion.model_validate(region).model_dump(exclude_none=True)
        result={}
        for key, child in value.items():
            if key in _SOURCE_VALUES:
                result[key]=deepcopy(child)
            elif key=="source_sha256" and child==decoded_sha:
                result[key]=original["source_sha256"]
            elif key=="document_version" and child=="sha256:"+decoded_sha:
                result[key]=original["document_version"]
            elif key=="source_path" and child==decoded_path:
                result[key]=original["source_path"]
            else:
                result[key]=_remap(child,original,decoded_sha,decoded_path,transform,ids)
        return result
    if isinstance(value,str) and value in ids:
        return ids[value]
    return value


def repair_gzip_source(root: Path, task: dict, artifact_dir: Path, *, max_decoded_bytes: int = MAX_DECODED_BYTES) -> dict:
    """Produce a separate parse overlay; never overwrite raw or a native checkpoint."""
    started=time.perf_counter()
    root=Path(root).resolve()
    original=_document(task)
    source=source_path(root,task["source_path"])
    if not source.is_file() or file_sha256(source)!=original["source_sha256"]:
        raise ValueError("Missing or changed gzip source")
    if task["format"] not in {"html","json","rendered_dom_json"}:
        raise ValueError("Unsupported decoded gzip format")
    artifact_dir=Path(artifact_dir).resolve()
    knowledge=(root/"data/knowledge").resolve()
    if not artifact_dir.is_relative_to(knowledge) or "raw" in artifact_dir.relative_to(knowledge).parts:
        raise ValueError("Gzip artifacts must be inside non-raw knowledge output")
    decoded=decode_gzip_bounded(source,max_decoded_bytes)
    if file_sha256(source)!=original["source_sha256"]:
        raise ValueError("Gzip source changed while decoding")
    if task["format"]=="html":
        content=decoded[3:] if decoded.startswith(b"\xef\xbb\xbf") else decoded
        if not content.lstrip().startswith(b"<"):
            raise ValueError("Decoded payload is not HTML")
        extension="html"
    else:
        try:
            json.loads(decoded.decode("utf-8-sig"))
        except (UnicodeError,ValueError) as error:
            raise ValueError("Decoded payload is not UTF-8 JSON") from error
        extension="json"
    import hashlib
    decoded_sha=hashlib.sha256(decoded).hexdigest()
    artifact_dir.mkdir(parents=True,exist_ok=True)
    artifact=artifact_dir/(original["source_sha256"]+"-decoded-"+decoded_sha[:16]+"."+extension)
    if artifact.exists():
        if file_sha256(artifact)!=decoded_sha:
            raise ValueError("Existing decoded artifact conflicts with gzip source")
    else:
        with artifact.open("xb") as stream:
            stream.write(decoded)
    decoded_path=artifact.relative_to(root).as_posix()
    decoded_task={**task,"source_path":decoded_path,"source_sha256":decoded_sha,
                  "document_id":original["document_id"],"document_version":"sha256:"+decoded_sha}
    native=parse_document(root,decoded_task,artifact_dir/"parsed")
    decoder_sha=file_sha256(Path(__file__))
    transform={"source_content_encoding":"gzip","decoded_content_sha256":decoded_sha,
               "decoded_artifact_path":decoded_path,"decoder_version":DECODER_VERSION,
               "decoder_source_sha256":decoder_sha,"max_decoded_bytes":max_decoded_bytes}
    ids={}
    _collect_ids(native,original,decoded_sha,ids)
    result=_remap(native,original,decoded_sha,decoded_path,transform,ids)
    result["representation"]="gzip_encoded_"+task["format"]
    result["transport_repair"]={**transform,"original_source_sha256":original["source_sha256"],
        "original_source_path":original["source_path"],"decoded_bytes":len(decoded),
        "native_parser_version":native["document"]["parser_version"],
        "native_parse_seconds":native["elapsed_seconds"],"raw_file_unchanged":True}
    result["document"].update(source_content_encoding="gzip",decoded_content_sha256=decoded_sha,
                              decoded_artifact_path=decoded_path,transport_decoder_version=DECODER_VERSION)
    result["elapsed_seconds"]=round(time.perf_counter()-started,6)
    return result
