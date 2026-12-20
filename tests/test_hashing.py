from pathlib import Path

from g3pp_benchmark.utils.hashing import sha256_file, stable_document_id


def test_sha256_and_document_id_are_stable(tmp_path: Path) -> None:
    source = tmp_path / "fixture.md"
    source.write_bytes(b"synthetic source")
    digest = sha256_file(source)

    assert digest == sha256_file(source)
    assert stable_document_id("Release 19", "38.999", "19.0.0", digest) == (
        stable_document_id("Release 19", "38.999", "19.0.0", digest)
    )
    assert stable_document_id("Release 19", "38.999", "19.0.0", digest).startswith("DOC-")
