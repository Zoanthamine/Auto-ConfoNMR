"""The same shared-directory gate must serialize kernel-capable and ENOLCK clients."""
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import nmrflow as nf


@unittest.skipIf(os.name=='nt','POSIX NFS kernel-lock regression')
class SharedLockChecks(unittest.TestCase):
    def test_enolck_still_has_cross_process_exclusion(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            with patch.object(fcntl,'flock',side_effect=OSError(errno.ENOLCK,'No locks available')):
                with nf.output_lock(out):
                    owner=json.loads((out/'.workflow.guard/owner.json').read_text())
                    self.assertEqual(owner['pid'],os.getpid())
                    self.assertEqual(owner['kernel_lock_errno'],errno.ENOLCK)
                    code="import sys;from pathlib import Path;sys.path.insert(0,"+repr(str(nf.ROOT))+");import nmrflow as nf\ntry:\n with nf.output_lock(Path("+repr(tmp)+")):print('UNSAFE_ENTRY')\nexcept ValueError:print('BUSY')"
                    r=subprocess.run([sys.executable,'-c',code],capture_output=True,text=True)
                    self.assertEqual(r.returncode,0,r.stderr)
                    self.assertEqual(r.stdout.strip(),'BUSY')
            self.assertFalse((out/'.workflow.guard').exists())

    def test_existing_guard_is_not_removed_or_stolen(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp);guard=out/'.workflow.guard';guard.mkdir()
            owner=guard/'owner.json';owner.write_text('{"token":"another-process"}')
            with patch.object(fcntl,'flock') as kernel:
                with self.assertRaisesRegex(ValueError,'Another workflow'):
                    with nf.output_lock(out):self.fail('Entered an existing guard')
                kernel.assert_not_called()
            self.assertEqual(owner.read_text(),'{"token":"another-process"}')

    def test_kernel_contention_cleans_only_own_gate(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            with patch.object(fcntl,'flock',side_effect=BlockingIOError(errno.EAGAIN,'busy')):
                with self.assertRaisesRegex(ValueError,'Another workflow'):
                    with nf.output_lock(out):self.fail('Entered a busy kernel lock')
            self.assertFalse((out/'.workflow.guard').exists())

    def test_unexpected_kernel_error_is_not_treated_as_contention(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            with patch.object(fcntl,'flock',side_effect=OSError(errno.EIO,'IO failed')):
                with self.assertRaisesRegex(ValueError,'lock service failed') as caught:
                    with nf.output_lock(out):self.fail('Ignored unknown kernel error')
            self.assertEqual(caught.exception.__cause__.errno,errno.EIO)
            self.assertFalse((out/'.workflow.guard').exists())


class StaleGuardChecks(unittest.TestCase):
    """A crashed run must not lock the project out forever."""

    def _guard(self, out, owner):
        guard=out/'.workflow.guard'
        guard.mkdir(parents=True)
        (guard/'owner.json').write_text(json.dumps(owner),encoding='utf-8')
        return guard

    def test_dead_owner_on_this_host_is_reclaimed(self):
        import socket
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            self._guard(out,{'token':'dead','pid':999999,'host':socket.gethostname(),
                             'pbs_job_id':None})
            with nf.output_lock(out):
                owner=json.loads((out/'.workflow.guard/owner.json').read_text())
                self.assertEqual(owner['pid'],os.getpid())
            self.assertFalse((out/'.workflow.guard').exists())

    def test_live_owner_on_this_host_is_kept(self):
        import socket
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            self._guard(out,{'token':'alive','pid':os.getpid(),'host':socket.gethostname(),
                             'pbs_job_id':None})
            with self.assertRaisesRegex(ValueError,'Another workflow'):
                with nf.output_lock(out):self.fail('Stole a live gate')
            self.assertTrue((out/'.workflow.guard/owner.json').is_file())

    def test_unknown_scheduler_answer_keeps_the_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            self._guard(out,{'token':'remote','pid':4242,'host':'some-other-node',
                             'pbs_job_id':'11595074.node1'})
            with patch.object(nf,'_pbs_job_state',return_value=None):
                with self.assertRaisesRegex(ValueError,'Another workflow'):
                    with nf.output_lock(out):self.fail('Guessed that an unreachable job had finished')
            self.assertTrue((out/'.workflow.guard/owner.json').is_file())

    def test_unlock_releases_foreign_gate_and_refuses_live_owner(self):
        import socket
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            self._guard(out,{'token':'alive','pid':os.getpid(),'host':socket.gethostname(),
                             'pbs_job_id':None})
            with self.assertRaisesRegex(ValueError,'still owned by a live run'):
                nf.unlock_project(out)
            nf.unlock_project(out,force=True)
            self.assertFalse((out/'.workflow.guard').exists())
            nf.unlock_project(out)


class CandidateGuardChecks(unittest.TestCase):
    def test_overlapping_and_whole_project_runs_conflict_across_processes(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            cfg = {'candidates': [{'id': cid} for cid in ('A', 'B', 'C', 'D')],
                   'allow_local_compute': True}
            code = """
import os, sys
from pathlib import Path
import nmrflow as nf
os.environ.pop('PBS_JOBID', None)
out = Path(sys.argv[1])
cfg = {'candidates': [{'id': cid} for cid in ('A', 'B', 'C', 'D')], 'allow_local_compute': True}
def run(candidate, *args):
    print('ready', flush=True)
    sys.stdin.readline()
    nf.save(out/candidate['id']/'conformers.json', {})
    nf.complete_candidate(out/candidate['id'], {})
nf.run_candidate = run
nf._export_results = lambda *args: None
nf.execute('run', cfg, out, out, candidate_ids=sys.argv[2:] or None)
"""
            for held in (('B', 'C'), ()):
                with self.subTest(held=held), subprocess.Popen(
                        [sys.executable, '-c', code, tmp, *held], cwd=nf.ROOT,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, encoding='utf-8') as process:
                    try:
                        self.assertEqual(process.stdout.readline().strip(), 'ready')
                        with patch.dict(os.environ), patch.object(nf, 'run_candidate') as run:
                            os.environ.pop('PBS_JOBID', None)
                            with self.assertRaisesRegex(ValueError, 'Another workflow'):
                                nf.execute('run', cfg, out, out)
                            with self.assertRaisesRegex(ValueError, 'Another workflow'):
                                nf.execute('run', cfg, out, out, candidate_ids=['A', 'B'])
                            run.assert_not_called()
                            if held:
                                nf.execute('run', cfg, out, out, candidate_ids=['D', 'A'])
                                self.assertEqual([call.args[0]['id'] for call in run.call_args_list], ['A', 'D'])
                    finally:
                        _, stderr = process.communicate(input='\n', timeout=10)
                    self.assertEqual(process.returncode, 0, stderr)
                self.assertFalse(any(path.is_dir() for path in out.glob('.workflow.guard_cand_*')))

    def test_post_lock_and_manual_unlock_cover_modern_and_legacy_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            cfg = {'candidates': [{'id': 'A', 'input': 'A.xyz'}], 'output': str(out)}
            config = out/'job.json'
            nf.save(config, cfg)
            nf.save(out/'A/conformers.json', {})
            nf.complete_candidate(out/'A', {})
            with nf.postprocess_lock(out, cfg['candidates']):
                self.assertTrue((out/'.workflow.guard_post').is_dir())
                with self.assertRaisesRegex(ValueError, 'Another workflow'):
                    nf.execute('post', cfg, out, out)
                with patch.object(sys, 'argv', ['nmrflow.py', 'unlock', str(config), '--candidate', 'post', '--force']):
                    nf.main()
                self.assertTrue((out/'.workflow.guard_post').is_dir())
            names = ['.workflow.guard', '.workflow.guard_A', '.workflow.guard_cand_A',
                     '.workflow.guard_post', '.workflow.guard_batch_abcd']
            for name in names:
                nf.save(out/name/'owner.json', {'token': 'dead', 'pid': 999999, 'host': nf.socket.gethostname()})
            with patch.object(sys, 'argv', ['nmrflow.py', 'unlock', str(config), '--candidate', 'A']):
                nf.main()
            self.assertEqual({path.name for path in out.glob('.workflow.guard*') if path.is_dir()},
                             {names[0], names[3], names[4]})
            with patch.object(sys, 'argv', ['nmrflow.py', 'unlock', str(config)]):
                nf.main()
            self.assertFalse(any(path.is_dir() for path in out.glob('.workflow.guard*')))


if __name__=='__main__':unittest.main()
