import hashlib

import pytest

from ipfs_node.main import assemble_file, cid, manifest_bytes, split_chunks


def test_split_chunks():
    assert split_chunks(b"abcdef", 2) == [b"ab", b"cd", b"ef"]


def test_split_chunks_empty_file():
    assert split_chunks(b"", 2) == []


def test_split_chunks_rejects_non_positive_size():
    with pytest.raises(ValueError):
        split_chunks(b"abc", 0)


def test_cid():
    assert cid(b"hello") == hashlib.sha256(b"hello").hexdigest()


def test_manifest_bytes_is_deterministic():
    assert manifest_bytes(["a", "b"]) == b'{"chunks":["a","b"]}'


def test_assemble_file_from_manifest():
    first, second = b"first", b"second"
    first_cid, second_cid = cid(first), cid(second)
    blocks = {first_cid: first, second_cid: second}
    manifest = {"chunks": [first_cid, second_cid]}

    assert assemble_file(manifest, blocks.__getitem__) == b"firstsecond"


def test_assemble_file_detects_corrupted_block():
    good = b"good"
    expected_cid = cid(good)
    manifest = {"chunks": [expected_cid]}

    with pytest.raises(ValueError, match="Некорректный CID"):
        assemble_file(manifest, lambda _: b"corrupted")
