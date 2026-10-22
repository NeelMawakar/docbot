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
