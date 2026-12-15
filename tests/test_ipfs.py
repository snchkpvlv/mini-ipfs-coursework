import hashlib
import json
import pytest
from ipfs_node.main import cid, split_chunks, manifest_bytes, assemble_file


def test_split_chunks():
    assert split_chunks(b"abcdef", 2) == [b"ab", b"cd", b"ef"]


def test_cid():
    assert cid(b"hello") == hashlib.sha256(b"hello").hexdigest()


def test_assemble_file(tmp_path, monkeypatch):
    import ipfs_node.main as node
    monkeypatch.setattr(node, "BLOCKS", tmp_path)
    data = b"firstsecond"
    first, second = b"first", b"second"
    first_cid, second_cid = cid(first), cid(second)
    (tmp_path / first_cid).write_bytes(first)
    (tmp_path / second_cid).write_bytes(second)
    manifest = {"chunks": [first_cid, second_cid]}
    assert assemble_file(manifest) == data
