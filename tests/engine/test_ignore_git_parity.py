"""Differential test: dotman's directory census keeps exactly the files real git keeps (issue #185)."""
import os
import shutil
import subprocess

import pytest

from tests.engine.test_sync_directory_observation import directory_engine, open_directory, put

# (id, ignore rules, repository files)
CASES = [
    ('allowlist-star-dirs', ['*', '!*/', '!keep.txt'],
     ['keep.txt', 'x', 'sub/keep.txt', 'sub/x', 'sub/deeper/keep.txt']),
    ('globstar-negation', ['secrets/**', '!secrets/public.conf'],
     ['secrets/public.conf', 'secrets/key', 'secrets/sub/x']),
    ('dir-excluded-parent', ['secrets/', '!secrets/public.conf'],
     ['secrets/public.conf', 'secrets/key']),
    ('star-reinclude-subdirs', ['in/*', '!in/*/'], ['in/x', 'in/d/y', 'in/d/e/z']),
    ('logs-globstar-reinclude', ['logs/**', '!logs/**/', '!logs/**/keep'],
     ['logs/a', 'logs/keep', 'logs/d/keep', 'logs/d/a']),
    ('trailing-globstar-dir-only', ['d/**/'], ['d/f', 'd/e/f']),
    ('middle-globstar', ['a/**/b'], ['a/b', 'a/x/b', 'a/x/y/b', 'a/x/y/c']),
    ('negated-glob', ['*.log', '!important.log'],
     ['a.log', 'important.log', 'd/important.log', 'd/b.log']),
    ('anchored', ['/root.txt'], ['root.txt', 'd/root.txt']),
    ('slash-in-middle', ['doc/*.txt'], ['doc/a.txt', 'doc/sub/a.txt']),
    ('dir-only-any-depth', ['build/'], ['build', 'x/build/f']),
    ('allowlist-subtree', ['*', '!sub/', '!sub/**'], ['sub/x', 'sub/deeper/y', 'top']),
    ('allowlist-named-dir', ['*', '!sub/', '!*.txt'], ['sub/a.txt', 'sub/x', 'top.txt', 'x']),
    ('escapes-and-comments', [r'\#hash', r'\!bang', '# comment', 'trail '],
     ['#hash', '!bang', 'trail', 'other']),
    ('bracket-expressions', ['[!a]*.txt', '[^b]x', '[[:digit:]]*'],
     ['a.txt', 'b.txt', 'bx', 'cx', '1n', 'n1']),
]
# pathspec 1.x disagrees with git on these; its unreleased 2.0 fixes them
# (pathspec #128, #133, #137/#138). Strict, so bumping to 2.0 flags the stale marks.
PATHSPEC_2 = {'allowlist-star-dirs', 'allowlist-named-dir', 'globstar-negation', 'logs-globstar-reinclude',
              'trailing-globstar-dir-only', 'bracket-expressions'}
# Literal TOML strings keep backslashes intact, as a user writing `'\#hash'` would.
VARIANTS = ['static-patterns', 'gitignore-file']


def git_kept(tmp_path, rules, files):
    if shutil.which('git') is None:
        pytest.skip('git is not on PATH')
    scratch = tmp_path / 'git-scratch'
    scratch.mkdir()
    env = {
        **os.environ,
        'GIT_CONFIG_GLOBAL': '/dev/null',
        'GIT_CONFIG_NOSYSTEM': '1',
        'HOME': str(tmp_path),
    }
    for name in ('XDG_CONFIG_HOME', 'GIT_DIR', 'GIT_WORK_TREE'):
        env.pop(name, None)
    (scratch / '.gitignore').write_text('\n'.join(rules) + '\n')
    for name in files:
        put(scratch, name)
    run = lambda *args: subprocess.run(['git', *args], cwd=scratch, env=env, check=True, capture_output=True, text=True).stdout
    run('init', '-q')
    listed = run('ls-files', '--others', '--exclude-standard', '-z').split('\0')
    return {path for path in listed if path and path != '.gitignore'}


@pytest.mark.parametrize('variant', VARIANTS)
@pytest.mark.parametrize('rules,files', [
    pytest.param(r, f, id=i, marks=[pytest.mark.xfail(strict=True, reason='needs pathspec 2.0 (#185)')] if i in PATHSPEC_2 else [])
    for i, r, f in CASES])
def test_directory_census_keeps_the_files_git_keeps(tmp_path, monkeypatch, variant, rules, files):
    expected = git_kept(tmp_path, rules, files)
    static = variant == 'static-patterns'
    extra = ''
    if static:
        extra = '[targets.tree.ignore]\npatterns = [' + ', '.join(f"'{rule}'" for rule in rules) + ']\n'
    engine = directory_engine(tmp_path, monkeypatch, extra=extra)
    repo = tmp_path / 'repo/packages/app/tree'
    if not static:
        put(repo, '.gitignore', ('\n'.join(rules) + '\n').encode())
    for name in files:
        put(repo, name)
    with open_directory(engine) as session:
        census = {unit.identity.child_path for unit in session.view.observations}
    assert census == expected
