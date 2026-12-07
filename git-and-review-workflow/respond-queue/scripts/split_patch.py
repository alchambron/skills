#!/usr/bin/env python3
"""Prove that a reviewer-requested patch can move between two pinned Git trees."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


COMMIT_ID = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', re.IGNORECASE)


def verify_split(checkout, base, original, patch, *, split=None, remaining=None):
    """Compute both trees in isolation and optionally compare them to prepared commits."""
    if (split is None) != (remaining is None):
        raise ValueError('--split and --remaining must be supplied together')
    env = os.environ.copy()
    for name in (
        'GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE',
        'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES',
    ):
        env.pop(name, None)
    env['GIT_NO_REPLACE_OBJECTS'] = '1'
    env['GIT_OPTIONAL_LOCKS'] = '0'

    def git(*arguments, data=None):
        result = subprocess.run(
            ['git', '-C', str(checkout), '-c', 'apply.ignoreWhitespace=no', *arguments],
            input=data, env=env, capture_output=True, check=False,
        )
        if result.returncode:
            raise ValueError(result.stderr.decode(errors='replace').strip() or
                             f'git {arguments[0]} exited with status {result.returncode}')
        return result.stdout.decode().strip()

    objects = git('rev-parse', '--path-format=absolute', '--git-path', 'objects')
    for commit in (base, original, split, remaining):
        if commit is not None and (
            not COMMIT_ID.fullmatch(commit) or git('rev-parse', '--verify', commit + '^{commit}') != commit.lower()
        ):
            raise ValueError(f'expected a full commit SHA, got {commit}')

    def apply(*direction):
        git('apply', '--cached', '--whitespace=nowarn', *direction, '-', data=patch)
        return git('write-tree')

    with tempfile.TemporaryDirectory(prefix='respond-queue-split-') as directory:
        temporary = Path(directory)
        (temporary / 'objects').mkdir()
        env['GIT_INDEX_FILE'] = str(temporary / 'index')
        env['GIT_OBJECT_DIRECTORY'] = str(temporary / 'objects')
        env['GIT_ALTERNATE_OBJECT_DIRECTORIES'] = json.dumps(objects, ensure_ascii=False)

        base_tree = git('rev-parse', base + '^{tree}')
        original_tree = git('rev-parse', original + '^{tree}')
        git('read-tree', base)
        try:
            split_tree = apply()
        except ValueError as error:
            raise ValueError(f'patch does not apply independently to the base: {error}') from error
        if split_tree == base_tree or apply('--reverse') != base_tree:
            raise ValueError('split patch must change the base and reverse to its exact tree')

        git('read-tree', original)
        try:
            remaining_tree = apply('--reverse')
        except ValueError as error:
            raise ValueError(f'patch cannot be removed cleanly from the original head: {error}') from error
        if remaining_tree == original_tree or apply() != original_tree:
            raise ValueError('removing and reapplying the patch must recreate the exact original tree')

        if split is not None:
            for label, commit, parent, tree in (
                ('split', split, base, split_tree),
                ('remaining', remaining, original, remaining_tree),
            ):
                if git('show', '-s', '--format=%P', commit) != parent.lower():
                    raise ValueError(f'{label} commit must have exactly one parent, {parent}')
                if git('rev-parse', commit + '^{tree}') != tree:
                    raise ValueError(f'{label} commit tree differs from the exact isolated patch result')

    return {'splitTree': split_tree, 'remainingTree': remaining_tree}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkout', type=Path, required=True)
    parser.add_argument('--base', required=True)
    parser.add_argument('--original', required=True)
    parser.add_argument('--patch', type=Path, required=True)
    parser.add_argument('--split')
    parser.add_argument('--remaining')
    args = parser.parse_args()
    try:
        result = verify_split(args.checkout, args.base, args.original, args.patch.read_bytes(),
                              split=args.split, remaining=args.remaining)
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
