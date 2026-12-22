"""Verify row-bound reviews against one pinned, local evidence release."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

from app.application.services.performance_reviews import (
    REVIEW_POLICY_VERSION, REVIEWABLE_CAUTIONS, review_binding, review_digest, approved_proxy, PROXY_BATCH_PATH,
)

ROOT = Path(__file__).resolve().parents[3]
BATCH_PATH = "data/reports/performance-identity-20261031"
MANIFEST_PATH = BATCH_PATH + "/prepared/review-allowlist.json"
# Filled only after the root task compiles and independently checks the release.
EXPECTED_MANIFEST_SHA256 = "fd4a34914c65b436c4320af251b7416ccebc10c99d9e44ac039aba7cb8164667"
PROXY_MANIFEST_SHA256 = "0475796f850e47c800f4ad356b33594603a9e4e96cc114bb5632c4c11137ee59"
HEX_SHA256 = re.compile(r"[0-9a-f]{64}")


class PerformanceReviewRegistry:
    def __init__(self, root=ROOT, *, manifest_sha256=None, batch_path=BATCH_PATH):
        self.root = Path(root).resolve()
        self.batch_path = batch_path
        self.batch = self.root / batch_path
        self._proxy_registry = None
        self.expected_sha256 = (EXPECTED_MANIFEST_SHA256 if manifest_sha256 is None
                                else manifest_sha256)
        self._manifest_cache = None
        self._file_hashes = {}

    def _path(self, name):
        if (not isinstance(name, str) or not name.startswith(self.batch_path + "/")
                or "\\" in name or ":" in name
                or any(part in ("", ".", "..") for part in name.split("/"))
                or PurePosixPath(name).is_absolute()):
            raise ValueError("Evidence path must stay in the fixed review batch")
        resolved = (self.root / name).resolve(strict=True)
        if not resolved.is_relative_to(self.batch) or not resolved.is_file():
            raise ValueError("Evidence cannot resolve outside the review batch")
        return resolved

    @staticmethod
    def _stamp(path):
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size

    def _bytes(self, path, stamp):
        data = path.read_bytes()
        if (self._stamp(path) != stamp or len(data) != stamp[1]
                or path.resolve(strict=True) != path):
            raise ValueError("Review evidence changed while being read")
        return data

    def _manifest(self):
        if (not isinstance(self.expected_sha256, str)
                or not HEX_SHA256.fullmatch(self.expected_sha256)):
            return None
        path = self._path(self.batch_path + "/prepared/review-allowlist.json")
        stamp = self._stamp(path)
        signature = path, stamp
        if self._manifest_cache and self._manifest_cache[0] == signature:
            return self._manifest_cache[1]
        data = self._bytes(path, stamp)
        manifest = None
        if hashlib.sha256(data).hexdigest() == self.expected_sha256:
            candidate = json.loads(data)
            if (isinstance(candidate, dict) and candidate.get("policy_version") == REVIEW_POLICY_VERSION
                    and isinstance(candidate.get("reviews"), dict)):
                manifest = candidate
        self._manifest_cache = signature, manifest
        return manifest

    def _evidence_matches(self, name, expected):
        path = self._path(name)
        stamp = self._stamp(path)
        cached = self._file_hashes.get(path)
        if cached is None or cached[0] != stamp:
            actual = hashlib.sha256(self._bytes(path, stamp)).hexdigest()
            cached = stamp, actual
            self._file_hashes[path] = cached
        return cached[1] == expected

    @staticmethod
    def _references(refs):
        if not isinstance(refs, list) or not refs:
            raise ValueError("Review needs evidence")
        pairs = []
        for ref in refs:
            if (not isinstance(ref, dict) or not isinstance(ref.get("file"), str)
                    or not isinstance(ref.get("sha256"), str)
                    or not HEX_SHA256.fullmatch(ref["sha256"])):
                raise ValueError("Invalid evidence reference")
            pairs.append((ref["file"], ref["sha256"]))
        return sorted(pairs)

    def verify(self, row, product):
        """Fail closed on missing/unapproved/tampered reviews without doing I/O elsewhere."""
        try:
            evidence = row.get("match_match_evidence") or {}
            review = evidence.get("identity_review")
            if isinstance(review, dict) and review.get("decision") == "approved_proxy" and self.batch_path == BATCH_PATH:
                if self._proxy_registry is None:
                    self._proxy_registry = PerformanceReviewRegistry(self.root, manifest_sha256=PROXY_MANIFEST_SHA256, batch_path=PROXY_BATCH_PATH)
                return self._proxy_registry.verify(row, product)
            if (not isinstance(review, dict) or review.get("policy_version") != REVIEW_POLICY_VERSION
                    or review.get("decision") not in ("approved", "hidden", "approved_proxy")
                    or review.get("binding") != review_binding(row, product)
                    or not isinstance(review.get("sha256"), str)
                    or not HEX_SHA256.fullmatch(review["sha256"])
                    or review["sha256"] != review_digest(review)):
                return False
            cleared = review.get("cleared_cautions")
            cautions = evidence.get("identity_cautions") or []
            checks = review.get("checks")
            if (not isinstance(cleared, list) or not all(isinstance(c, str) for c in cleared)
                    or not set(cleared) <= REVIEWABLE_CAUTIONS.intersection(cautions)
                    or not isinstance(checks, dict)):
                return False
            if review["decision"] == "approved" and not all(checks.get(k) is True for k in
                    ("model_confirmed", "capacity_confirmed", "configuration_confirmed", "source_confirmed")):
                return False
            if review["decision"] == "approved_proxy" and (not approved_proxy(review, row, product)
                    or not all(checks.get(k) is True for k in ("capacity_confirmed", "configuration_confirmed", "source_confirmed"))):
                return False
            manifest = self._manifest()
            if manifest is None:
                return False
            member = manifest["reviews"].get(review["sha256"])
            if (not isinstance(member, dict) or member.get("binding") != review["binding"]
                    or self._references(member.get("evidence_refs")) != self._references(review.get("evidence_refs"))):
                return False
            return all(self._evidence_matches(name, digest)
                       for name, digest in self._references(review["evidence_refs"]))
        except (OSError, RuntimeError, TypeError, ValueError, KeyError, AttributeError):
            return False
