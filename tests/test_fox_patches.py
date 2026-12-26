import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.fox_source import diff_hash, digest, git


class PatchTests(unittest.TestCase):
    def test_series(self):
        root = Path('patches/fox-14.1')
        self.assertTrue((root/'series.json').is_file())
        for row in json.loads((root/'series.json').read_text())['patches']:
            self.assertEqual(digest((root/row['file']).read_bytes()),row['sha256'])
    def test_patch_states(self):
        from tools.fox_patches import run
        with tempfile.TemporaryDirectory() as folder:
            top = Path(folder).resolve()
            repo = top/'project'
            repo.mkdir()
            git(repo,'init','-q')
            file = repo/'input'
            file.write_text('old\n')
            git(repo,'add','input')
            git(repo,'-c','user.name=Test','-c','user.email=t@example.org','commit','-qm','base')
            head = git(repo,'rev-parse','HEAD').decode().strip()
            baseline = {'project': (head,diff_hash(repo))}
            records = []
            for text in ('middle','final'):
                before = diff_hash(repo)
                old = file.read_text().strip()
                file.write_text(text+'\n')
                patch = top/(text+'.patch')
                patch.write_text(f'--- a/input\n+++ b/input\n@@ -1 +1 @@\n-{old}\n+{text}\n')
                records.append(dict(project='project',base_head=head,before_diff=before,
                                    after_diff=diff_hash(repo),file=patch.name,
                                    sha256=digest(patch.read_bytes()),purpose=text))
            file.write_text('old\n')
            series = top/'series.json'
            def execute(mode, rows=records):
                series.write_text(json.dumps({'patches':rows}))
                run(mode,top,series,baseline)
            for bad in [records[::-1],records*2,[dict(records[0],base_head='0'*40)],
                        [dict(records[0],sha256='0'*64)]]:
                with self.assertRaises(ValueError):
                    execute('apply',bad)
                self.assertEqual(file.read_text(),'old\n')
            execute('check')
            self.assertEqual(file.read_text(),'old\n')
            for text in ('middle','other'):
                file.write_text(text+'\n')
                for mode in ('check','apply','verify'):
                    with self.assertRaises(ValueError):
                        execute(mode)
            file.write_text('old\n')
            execute('apply')
            execute('verify')
            self.assertEqual(file.read_text(),'final\n')
            with self.assertRaises(ValueError):
                execute('apply')

    def test_native_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder)/'policy'
            subprocess.run(['c++','-std=c++17','-Wall','-Wextra','-Werror','-Iinit',
                            'tests/fox_policy_test.cpp','-o',binary],check=True)
            subprocess.run([binary],check=True)
