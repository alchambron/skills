import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from split_patch import verify_split


class SplitPatchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name) / 'repo with spaces'
        self.repo.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.test')
        self.write('backend', 'before\n')
        self.write('frontend', 'before\n')
        self.base = self.commit('base')
        self.write('backend', 'independent fix\n')
        self.write('frontend', 'move this fix\n')
        self.original = self.commit('both changes')
        self.patch = self.git('diff', '--binary', self.base, self.original, '--', 'frontend')

    def git(self, *arguments, data=None):
        return subprocess.check_output(['git', '-C', str(self.repo), *arguments], input=data)

    def write(self, name, content):
        (self.repo / name).write_text(content)

    def sha(self, ref='HEAD'):
        return self.git('rev-parse', ref).decode().strip()

    def commit(self, message):
        self.git('add', '-A')
        self.git('commit', '-qm', message)
        return self.sha()

    def verify(self, patch=None, **commits):
        return verify_split(self.repo, self.base, self.original,
                            self.patch if patch is None else patch, **commits)

    def test_preflight_leaves_worktree_index_refs_and_objects_untouched(self):
        self.write('backend', 'local staged change\n')
        self.git('add', 'backend')
        self.write('frontend', 'local unstaged change\n')
        status = self.git('status', '--porcelain')
        index = (self.repo / '.git' / 'index').read_bytes()
        refs = self.git('show-ref')
        objects = sorted((self.repo / '.git' / 'objects').rglob('*'))
        trees = self.verify()
        self.assertEqual(set(trees), {'splitTree', 'remainingTree'})
        self.assertEqual(self.git('status', '--porcelain'), status)
        self.assertEqual((self.repo / '.git' / 'index').read_bytes(), index)
        self.assertEqual(self.git('show-ref'), refs)
        self.assertEqual(sorted((self.repo / '.git' / 'objects').rglob('*')), objects)
        self.assertEqual((self.repo / 'frontend').read_text(), 'local unstaged change\n')

    def test_verifies_exact_both_commits_and_cli_output(self):
        self.git('checkout', '-q', '--detach', self.base)
        self.write('frontend', 'move this fix\n')
        split = self.commit('only frontend')
        self.git('checkout', '-q', '--detach', self.original)
        self.write('frontend', 'before\n')
        remaining = self.commit('remove frontend')
        expected = {'splitTree': self.sha(split + '^{tree}'),
                    'remainingTree': self.sha(remaining + '^{tree}')}
        patch_file = self.repo.parent / 'move.patch'
        patch_file.write_bytes(self.patch)
        result = subprocess.check_output([
            sys.executable, '-B', str(Path(__file__).with_name('split_patch.py')),
            '--checkout', str(self.repo), '--base', self.base, '--original', self.original,
            '--split', split, '--remaining', remaining, '--patch', str(patch_file),
        ])
        self.assertEqual(json.loads(result), expected)

    def test_preflight_in_linked_worktree_can_use_an_advanced_base(self):
        self.git('checkout', '-q', '--detach', self.base)
        self.write('independent', 'changed upstream\n')
        advanced_base = self.commit('base advanced independently')
        worktree = self.repo.parent / 'linked worktree'
        self.git('worktree', 'add', '-q', '--detach', str(worktree), self.original)
        trees = verify_split(worktree, advanced_base, self.original, self.patch)
        self.git('apply', '--index', '-', data=self.patch)
        self.assertEqual(trees['splitTree'], self.git('write-tree').decode().strip())

    def test_rejects_patch_that_depends_on_other_head_changes(self):
        self.write('frontend', 'more changes on top of the move\n')
        dependent = self.commit('another change')
        patch = self.git('diff', self.original, dependent, '--', 'frontend')
        with self.assertRaisesRegex(ValueError, 'does not apply independently'):
            self.verify(patch)

    def test_rejects_patch_missing_from_original(self):
        self.git('checkout', '-q', '--detach', self.base)
        self.write('frontend', 'something else\n')
        unrelated = self.commit('an unrelated alternative')
        patch = self.git('diff', self.base, unrelated, '--', 'frontend')
        with self.assertRaisesRegex(ValueError, 'cannot be removed cleanly'):
            self.verify(patch)

    def test_rejects_wrong_parent_even_with_correct_tree(self):
        tree = self.verify()['splitTree']
        self.git('checkout', '-q', '--detach', self.base)
        self.write('frontend', 'move this fix\n')
        correct = self.commit('only frontend')
        wrong_parent = self.git('commit-tree', tree, '-p', correct, '-m', 'wrong parent').decode().strip()
        with self.assertRaisesRegex(ValueError, 'split commit must have exactly one parent'):
            self.verify(split=wrong_parent, remaining=self.original)

    def test_rejects_extra_changes_with_correct_parent(self):
        self.write('frontend', 'before\n')
        self.write('backend', 'modified too\n')
        wrong_remaining = self.commit('remove frontend and change backend')
        self.git('checkout', '-q', '--detach', self.base)
        self.write('frontend', 'move this fix\n')
        split = self.commit('only frontend')
        with self.assertRaisesRegex(ValueError, 'remaining commit tree differs'):
            self.verify(split=split, remaining=wrong_remaining)

    def test_handles_binary_add_and_executable_file_mode(self):
        (self.repo / 'binary').write_bytes(b'\x00\x04\x02' * 60)
        (self.repo / 'frontend').chmod(0o755)
        self.original = self.commit('both changes and add executable asset')
        patch = self.git('diff', '--binary', self.base, self.original, '--', 'frontend', 'binary')
        self.git('checkout', '-q', '--detach', self.base)
        self.git('apply', '--binary', '-', data=patch)
        split = self.commit('move frontend and binary')
        self.git('checkout', '-q', '--detach', self.original)
        self.git('apply', '--binary', '--reverse', '-', data=patch)
        remaining = self.commit('remove frontend and binary')
        self.verify(patch, split=split, remaining=remaining)

    def test_requires_pair_and_pinned_commit_ids(self):
        with self.assertRaisesRegex(ValueError, 'must be supplied together'):
            self.verify(split=self.original)
        with self.assertRaisesRegex(ValueError, 'expected a full commit SHA'):
            verify_split(self.repo, 'HEAD', self.original, self.patch)


if __name__ == '__main__':
    unittest.main()
