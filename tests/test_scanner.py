import os
import subprocess

from docbot.config import DEFAULT_EXCLUDE
from docbot.scanner import ROOT_MODULE, Module, SourceFile, module_name, scan


def test_groups_by_top_level_folder_and_skips_noise(sample_repo):
    modules = scan(sample_repo, [], DEFAULT_EXCLUDE)
    names = [m.name for m in modules]
    assert names == [ROOT_MODULE, "lib", "src"]
    src = next(m for m in modules if m.name == "src")
    assert [f.path for f in src.files] == ["src/app.py", "src/util/strings.py"]
    all_paths = {f.path for m in modules for f in m.files}
    assert "package-lock.json" not in all_paths
    assert not any(p.startswith("node_modules/") for p in all_paths)
    assert "logo.png" not in all_paths


def test_module_depth_two(sample_repo):
    names = [m.name for m in scan(sample_repo, [], DEFAULT_EXCLUDE, module_depth=2)]
    assert "src/util" in names and "src" in names


def test_include_filter(sample_repo):
    names = [m.name for m in scan(sample_repo, ["lib/**"], DEFAULT_EXCLUDE)]
    assert names == ["lib"]


def test_max_file_size(sample_repo):
    (sample_repo / "lib" / "big.py").write_text("x = 1\n" * 50_000)
    lib = next(m for m in scan(sample_repo, [], DEFAULT_EXCLUDE, max_file_kb=10) if m.name == "lib")
    assert [f.path for f in lib.files] == ["lib/math.py"]


def test_module_name():
    assert module_name("a.py", 1) == ROOT_MODULE
    assert module_name("a/b/c.py", 1) == "a"
    assert module_name("a/b/c.py", 2) == "a/b"


def test_hash_changes_with_content_and_salt():
    m1 = Module("m", [SourceFile("a.py", "x")])
    m2 = Module("m", [SourceFile("a.py", "y")])
    assert m1.content_hash() != m2.content_hash()
    assert m1.content_hash("v1") != m1.content_hash("v2")
    assert m1.content_hash("v1") == Module("m", [SourceFile("a.py", "x")]).content_hash("v1")


def test_symlinks_are_not_followed(sample_repo, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "secret.txt"
    outside.write_text("TOP SECRET\n")
    os.symlink(outside, sample_repo / "lib" / "leak.txt")
    os.symlink(sample_repo / "lib" / "math.py", sample_repo / "lib" / "alias.py")
    subprocess.run(["git", "add", "-A"], cwd=sample_repo, check=False)  # tracked, if a checkout
    paths = {f.path for m in scan(sample_repo, [], DEFAULT_EXCLUDE) for f in m.files}
    assert "lib/leak.txt" not in paths
    assert "lib/alias.py" not in paths
    assert "lib/math.py" in paths


def test_default_exclude_skips_keys_and_credentials(tmp_path):
    (tmp_path / "app.py").write_text("x = 1\n")
    (tmp_path / "deploy").mkdir()
    names = [
        "server.pem", "tls.key", "store.jks", "id_rsa", "id_ed25519.pub",
        ".npmrc", "credentials.json", "terraform.tfstate", "terraform.tfstate.backup",
    ]
    for n in names:
        (tmp_path / n).write_text("SECRET\n")
        (tmp_path / "deploy" / n).write_text("SECRET\n")
    paths = {f.path for m in scan(tmp_path, [], DEFAULT_EXCLUDE) for f in m.files}
    assert paths == {"app.py"}


def test_default_exclude_keeps_similar_source_names(tmp_path):
    (tmp_path / "keys.py").write_text("x = 1\n")
    (tmp_path / "pem_utils.py").write_text("y = 2\n")
    paths = {f.path for m in scan(tmp_path, [], DEFAULT_EXCLUDE) for f in m.files}
    assert paths == {"keys.py", "pem_utils.py"}
