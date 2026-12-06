from __future__ import annotations

from pathlib import Path

import pytest

from dotman.engine import DotmanEngine
from dotman.errors import UsageError
from tests.helpers import write_single_repo_config

VALID_TARGET = '[targets.a]\nsource = "files/a"\npath = "~/a"\n'
PACKAGE = "packages/p/package.toml"


def load_repo(tmp_path: Path, files: dict[str, str]) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "profiles").mkdir(parents=True)
    (repo_root / "profiles" / "default.toml").write_text("", encoding="utf-8")
    for relative_path, text in {PACKAGE: VALID_TARGET, **files}.items():
        path = repo_root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    engine = DotmanEngine.from_config_path(write_single_repo_config(tmp_path, repo_name="fixture", repo_path=repo_root))
    repo = engine.get_repo("fixture")
    for package_id in repo.packages:
        repo.resolve_package(package_id)


# Every error names the file it came from and the field that is wrong.
@pytest.mark.parametrize(
    ("relative_path", "text", "expected"),
    [
        (PACKAGE, '[targets.a]\nsource = 42\npath = "~/a"\n', r"package\.toml target 'a' source must be a string"),
        (PACKAGE, '[targets.a]\nsource = "files/a"\npath = ["~/a"]\n', r"package\.toml target 'a' path must be a string"),
        (PACKAGE, "[targets]\na = 5\n", r"package\.toml target 'a' must be a table"),
        (PACKAGE, '[targets]\na = "x"\n', r"package\.toml target 'a' must be a table"),
        (PACKAGE, "targets = 5\n", r"package\.toml targets must be a table"),
        (PACKAGE, "hooks = 5\n" + VALID_TARGET, r"package\.toml hooks must be a table"),
        (PACKAGE, "vars = 5\n" + VALID_TARGET, r"package\.toml vars must be a table"),
        (PACKAGE, "append = 5\n" + VALID_TARGET, r"package\.toml append must be a table"),
        (PACKAGE, "description = 5\n" + VALID_TARGET, r"package\.toml description must be a string"),
        (PACKAGE, "depends = [1]\n" + VALID_TARGET, r"package\.toml depends\[0\] must be a string, got int"),
        (PACKAGE, "depends = 1\n" + VALID_TARGET, r"package\.toml depends must be a string or list of strings, got int"),
        (PACKAGE, 'sync_policy = "bogus"\n' + VALID_TARGET, r"package\.toml has unsupported sync_policy 'bogus'"),
        (PACKAGE, VALID_TARGET + 'render = ""\n', r"package\.toml target 'a' render must not be empty"),
        (PACKAGE, VALID_TARGET + 'type = "socket"\n', r"package\.toml target 'a' has unsupported type 'socket'"),
        (
            PACKAGE,
            VALID_TARGET + '[targets.a.path_rules.r]\npattern = "*"\nsync_policy = "bogus"\n',
            r"package\.toml target 'a' has unsupported path_rules\.r\.sync_policy 'bogus'",
        ),
        (
            PACKAGE,
            VALID_TARGET + '[targets.a.path_rules.r]\npattern = "*"\nrender = 5\n',
            r"package\.toml target 'a' path_rules\.r\.render must be a string",
        ),
        (PACKAGE, VALID_TARGET + '[targets.a.path_rules.r]\nrender = "jinja"\n', r'target "fixture:p\.a" path rule \'r\' must define pattern'),
        (
            PACKAGE,
            VALID_TARGET + '[targets.a.hooks.pre_push]\ncommands = [{ run = "true", io = "bogus" }]\n',
            r"package\.toml target 'a' hook 'pre_push' command object has unsupported io 'bogus'",
        ),
        (PACKAGE, VALID_TARGET + 'editor = { run = "vi", io = "bogus" }\n', r"package\.toml target 'a' has unsupported editor\.io 'bogus'"),
        ("repo.toml", 'default_command_elevation = "bogus"\n', r"repo config .*repo\.toml has unsupported default_command_elevation 'bogus'"),
        ("groups/g.toml", 'member = ["p"]\n', r"g\.toml has unsupported keys: member"),
        ("groups/g.toml", "members = [1]\n", r"g\.toml members\[0\] must be a string"),
        ("groups/g.toml", 'members = ["p"]\ndescription = 5\n', r"g\.toml description must be a string"),
        ("groups/dotted.name.toml", 'members = ["p"]\n', r"dotted\.name\.toml: invalid group id 'dotted\.name'"),
        ("groups/p.toml", "members = []\n", r"uses the same ID for a package and a group: p; rename one of them"),
        ("profiles/work.toml", 'include = ["default"]\n', r"work\.toml has unsupported keys: include"),
        ("profiles/work.toml", "[var]\nx = 1\n", r"work\.toml has unsupported keys: var"),
        ("profiles/work.toml", "vars = 5\n", r"work\.toml vars must be a table"),
        ("profiles/work.toml", "includes = [1]\n", r"work\.toml includes\[0\] must be a string"),
        ("profiles/we<ird>.toml", "", r"we<ird>\.toml: invalid profile id 'we<ird>'"),
        ("profiles/  .toml", "", r"profiles/  \.toml: profile id must not be empty"),
        ("profiles/work/  .toml", "", r"profiles/work/  \.toml: invalid profile id 'work/  '"),
    ],
)
def test_manifest_errors_name_file_and_field(tmp_path: Path, relative_path: str, text: str, expected: str) -> None:
    with pytest.raises(ValueError, match=expected):
        load_repo(tmp_path, {relative_path: text})


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("in/", r"path_rules\.r\.pattern.*'in/\*\*'"),
        ("in/**/", r"path_rules\.r\.pattern.*'in/\*\*'"),
        ("a//b", r"path_rules\.r\.pattern"),
        ("./x", r"path_rules\.r\.pattern"),
        ("a/./b", r"path_rules\.r\.pattern"),
        ("/abs", r"path_rules\.r\.pattern"),
        ("../x", r"path_rules\.r\.pattern"),
        ("a/../x", r"path_rules\.r\.pattern"),
    ],
)
def test_path_rule_pattern_rejects_unanchorable_forms(tmp_path: Path, pattern: str, expected: str) -> None:
    text = VALID_TARGET + f'[targets.a.path_rules.r]\npattern = "{pattern}"\n'
    with pytest.raises(UsageError, match=expected):
        load_repo(tmp_path, {PACKAGE: text})


@pytest.mark.parametrize(
    ("rule_lines", "expected"),
    [
        ('pattern = "x"\npatterns = ["y"]', r"path_rules\.r.*pattern.*patterns"),
        ("patterns = []", r"path_rules\.r\.patterns"),
        ('patterns = "x"', r"path_rules\.r\.patterns"),
        ("patterns = [1]", r"path_rules\.r\.patterns"),
        ('patterns = ["a", "!"]', r"path_rules\.r\.patterns"),
        ('patterns = ["a", "!in/"]', r"path_rules\.r\.patterns.*'!in/\*\*'"),
        ('patterns = ["a", "!../x"]', r"path_rules\.r\.patterns"),
        ('pattern = "!x"', r"path rule 'r' has only '!' entries"),
        ('patterns = ["!a", "!b"]', r"path rule 'r' has only '!' entries"),
    ],
)
def test_path_rule_pattern_lists_reject_invalid_forms(tmp_path: Path, rule_lines: str, expected: str) -> None:
    text = VALID_TARGET + f"[targets.a.path_rules.r]\n{rule_lines}\n"
    with pytest.raises(UsageError, match=expected):
        load_repo(tmp_path, {PACKAGE: text})


@pytest.mark.parametrize("rule_lines", ['pattern = "x"', 'patterns = ["x"]', 'patterns = ["a/**", "!a/b", "a/b/c"]'])
def test_path_rule_pattern_lists_accept_valid_forms(tmp_path: Path, rule_lines: str) -> None:
    load_repo(tmp_path, {PACKAGE: VALID_TARGET + f"[targets.a.path_rules.r]\n{rule_lines}\n"})


def test_profile_ids_may_contain_dots_and_spaces(tmp_path: Path) -> None:
    load_repo(tmp_path, {"profiles/work.v2.toml": '[vars]\nname = "work"\n', "profiles/my laptop.toml": "", "groups/g.toml": 'members = ["p"]\ndescription = "all"\n'})
