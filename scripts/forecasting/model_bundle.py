from __future__ import annotations

import hashlib
import os
import shutil
import stat
import zipfile
from pathlib import Path, PurePosixPath
from typing import Iterable


class ModelBundleError(RuntimeError):
    pass


TRUSTED_BUNDLE_SHA256 = frozenset(
    {
        # assets/models/load_model.zip
        "76bb2efab4fb3d22b32f749a8ba4dc4736644372ff4f76b08d432c319c9a0cf3",
        # assets/models/PV_model.zip
        "a247d818cbd1d87f2aa0d4741267e08ba9636cc50e7bc0a9dc0996da85d4f5e8",
    }
)
PICKLE_SUFFIXES = frozenset({".pkl", ".pickle", ".joblib", ".save"})
UNSAFE_PICKLE_ENV = "HEMS_ALLOW_UNSAFE_MODEL_PICKLE"


def _archive_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _stream_digest(stream) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _safe_member_path(name: str) -> PurePosixPath:
    normalized = PurePosixPath(name.replace("\\", "/"))
    if normalized.is_absolute() or ".." in normalized.parts:
        raise ModelBundleError(f"Model bundle contains unsafe path: {name}")
    return normalized


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK((info.external_attr >> 16) & 0xFFFF)


def _unsafe_pickle_allowed(explicit: bool) -> bool:
    if explicit:
        return True
    return os.getenv(UNSAFE_PICKLE_ENV, "").strip().lower() in {"1", "true", "yes"}


def _validate_expected_digest(digest: str, expected: str | None) -> bool:
    if expected is None:
        return digest in TRUSTED_BUNDLE_SHA256
    normalized = expected.strip().lower()
    if len(normalized) != 64 or any(char not in "0123456789abcdef" for char in normalized):
        raise ModelBundleError("expected_sha256 must be a 64-character hexadecimal SHA-256")
    if digest != normalized:
        raise ModelBundleError(
            f"Model bundle SHA-256 mismatch: expected {normalized}, got {digest}"
        )
    return True


def _common_root(names: Iterable[PurePosixPath]) -> str | None:
    first_parts = {path.parts[0] for path in names if len(path.parts) > 1}
    return next(iter(first_parts)) if len(first_parts) == 1 else None


def _extracted_member_path(member: PurePosixPath, root_name: str | None) -> PurePosixPath:
    if root_name and member.parts and member.parts[0] == root_name:
        return PurePosixPath(*member.parts[1:])
    return member


def _cache_matches(
    destination: Path,
    ready_marker: Path,
    archive_digest: str,
    member_digests: dict[PurePosixPath, str],
) -> bool:
    try:
        if ready_marker.read_text(encoding="ascii") != archive_digest:
            return False
        for member, expected in member_digests.items():
            target = destination / Path(*member.parts)
            if not target.is_file() or _archive_digest(target) != expected:
                return False
    except OSError:
        return False
    return True


def extract_model_bundle(
    archive_path: str | Path,
    cache_root: str | Path,
    *,
    required_files: Iterable[str] = (),
    expected_sha256: str | None = None,
    allow_unsafe_pickle: bool = False,
) -> Path:
    archive = Path(archive_path).resolve()
    if not archive.is_file():
        raise ModelBundleError(f"Model bundle does not exist: {archive}")

    digest = _archive_digest(archive)
    trusted = _validate_expected_digest(digest, expected_sha256)

    try:
        with zipfile.ZipFile(archive) as bundle:
            infos = bundle.infolist()
            members = [_safe_member_path(info.filename) for info in infos]
            root_name = _common_root(members)
            serialized = [
                info.filename
                for info in infos
                if PurePosixPath(info.filename.replace("\\", "/")).suffix.lower()
                in PICKLE_SUFFIXES
            ]
            if serialized and not trusted and not _unsafe_pickle_allowed(allow_unsafe_pickle):
                raise ModelBundleError(
                    "Untrusted model bundle contains pickle-compatible files "
                    f"({', '.join(serialized)}); supply expected_sha256 or explicitly set "
                    f"allow_unsafe_pickle=True/{UNSAFE_PICKLE_ENV}=1 only for a trusted source"
                )
            member_digests = {}
            for info, member in zip(infos, members):
                if _is_symlink(info):
                    raise ModelBundleError(
                        f"Model bundle contains unsupported symbolic link: {info.filename}"
                    )
                if info.is_dir():
                    continue
                extracted_member = _extracted_member_path(member, root_name)
                if extracted_member in member_digests:
                    raise ModelBundleError(
                        f"Model bundle contains duplicate file path: {info.filename}"
                    )
                with bundle.open(info) as source:
                    member_digests[extracted_member] = _stream_digest(source)
    except zipfile.BadZipFile as exc:
        raise ModelBundleError(f"Failed to inspect model bundle: {exc}") from exc

    destination = Path(cache_root).resolve() / f"{archive.stem}-{digest[:16]}"
    ready_marker = destination / ".ready"
    if not _cache_matches(destination, ready_marker, digest, member_digests):
        if destination.exists():
            shutil.rmtree(destination)
        destination.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(archive) as bundle:
                for info in bundle.infolist():
                    member = _safe_member_path(info.filename)
                    target = (destination / Path(*member.parts)).resolve()
                    if destination not in target.parents and target != destination:
                        raise ModelBundleError(
                            f"Model bundle contains unsafe path: {info.filename}"
                        )
                    if info.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(info) as source, target.open("wb") as output:
                        shutil.copyfileobj(source, output)
        except (zipfile.BadZipFile, OSError) as exc:
            shutil.rmtree(destination, ignore_errors=True)
            raise ModelBundleError(f"Failed to extract model bundle: {exc}") from exc

        if root_name:
            nested_root = destination / root_name
            for child in list(nested_root.iterdir()):
                shutil.move(str(child), destination / child.name)
            nested_root.rmdir()
        ready_marker.write_text(digest, encoding="ascii")
        if not _cache_matches(destination, ready_marker, digest, member_digests):
            shutil.rmtree(destination, ignore_errors=True)
            raise ModelBundleError("Extracted model bundle failed content verification")

    missing = [name for name in required_files if not (destination / name).is_file()]
    if missing:
        raise ModelBundleError(
            f"Model bundle {archive.name} is missing required files: {', '.join(missing)}"
        )
    return destination
