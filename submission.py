"""Submit a frozen job and retain evidence before letting a caller retry."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys

from cluster_config import load_site, submit_command
from progress_status import SUBMISSION_UNCERTAIN, SUBMISSION_WARNING, submission_ledger, valid_job_token
from scheduler_backend import get_backend


ROOT = Path(__file__).resolve().parent


def _sync_file(handle):
    handle.flush()
    os.fsync(handle.fileno())


def _begin(path, scheduler, config):
    try:
        with path.open('x', encoding='utf-8', newline='\n') as out:
            json.dump({'scheduler': scheduler, 'config': config.name,
                       'started': datetime.now().astimezone().isoformat(timespec='seconds')}, out)
            out.write('\n')
            _sync_file(out)
    except FileExistsError as exc:
        raise ValueError(SUBMISSION_WARNING) from exc


class _SubmitterNotStarted(ValueError):
    """Process creation itself failed before the scheduler could receive work."""


def _record(backend, output, config, marker):
    job_id = backend.parse_job_id(output)
    if not valid_job_token(job_id):
        raise ValueError('调度器回执不是单一作业号')
    if any(row[1] == job_id for row in submission_ledger(config.parent)):
        raise ValueError('调度器返回与台账重复的作业号，需人工核对')
    with (marker.parent/'submissions.tsv').open('a', encoding='utf-8', newline='\n') as out:
        out.write(f'{datetime.now().astimezone().isoformat(timespec="seconds")}\t{job_id}\t{config}\n')
        _sync_file(out)
    marker.unlink()
    print(f'Submitted {job_id}.', flush=True)
    return job_id


def _submit_background(argv, backend, config, marker):
    env = None
    if backend.name == 'slurm':
        # With Slurm --export=ALL, existing submit-side variable values can
        # override the explicitly exported values. Discard incidental ones.
        env = {k: v for k, v in os.environ.items()
               if k not in ('JOB_CONFIG', 'CANDIDATE_SUBSET', 'BATCH_TAG', 'SLURM_CLUSTERS')
               and not k.startswith(('CONFONMR_', 'SBATCH_'))}
    try:
        result = subprocess.run(argv, cwd=config.parent, capture_output=True, text=True, encoding='utf-8',
                                timeout=60, env=env, check=False)
    except FileNotFoundError as exc:
        raise _SubmitterNotStarted('未能启动提交命令；检查可执行文件与工作目录') from exc
    if result.stderr:
        print(result.stderr.rstrip(), file=sys.stderr, flush=True)
    if result.returncode:
        raise ValueError('调度器提交未得到成功回执')
    _record(backend, result.stdout, config, marker)
    return 0


def _submit_foreground(argv, backend, config, marker):
    # The local supervisor reports durable registration before emitting logs.
    # Read and persist its receipt while the worker is still running.
    try:
        process = subprocess.Popen(argv, cwd=config.parent, stdout=subprocess.PIPE, text=True,
                                   encoding='utf-8', errors='replace', bufsize=1)
    except FileNotFoundError as exc:
        raise _SubmitterNotStarted('未能启动前台提交器；检查可执行文件与工作目录') from exc
    with process as proc:
        evidence_error = None
        try:
            receipt = next((line for line in proc.stdout if line.strip()), '')
            _record(backend, receipt, config, marker)
        except (OSError, ValueError, UnicodeError) as exc:
            # Keep draining logs rather than interrupting an accepted worker.
            evidence_error = exc
            print(SUBMISSION_WARNING, file=sys.stderr, flush=True)
        for line in proc.stdout:
            print(line, end='', flush=True)
        if evidence_error is not None:
            raise evidence_error
        return proc.wait()


def submit(config, subset=None, *, foreground=False):
    config = Path(config).resolve(strict=True)
    if (config.parent/'workflow').resolve() != ROOT or not config.is_file():
        raise ValueError('请从该项目的冻结 workflow 提交已存在的 job.json')
    if any(c in str(config) for c in '\r\n\t\x00'):
        raise ValueError('作业路径不能含控制字符')
    site = load_site(ROOT/'config/cluster.json')
    backend = get_backend(site)
    if backend.name == 'pbs' and any(c in str(config) for c in ', '):
        raise ValueError('PBS configuration path must not contain spaces, commas or newlines.')
    if foreground and backend.name != 'local':
        raise ValueError('--foreground 仅支持 local 调度器')
    argv = submit_command(site, config, subset, foreground=foreground)
    marker = ROOT/SUBMISSION_UNCERTAIN
    if marker.exists() or marker.is_symlink():
        raise ValueError(SUBMISSION_WARNING)
    # A bad preflight cannot create a scheduler job and does not write a marker.
    subprocess.run([sys.executable, str(ROOT/'nmrflow.py'), 'check', str(config)],
                   cwd=config.parent, check=True)
    submission_ledger(config.parent)  # Never append to a malformed ledger.
    _begin(marker, backend.name, config)
    try:
        if foreground:
            return _submit_foreground(argv, backend, config, marker)
        return _submit_background(argv, backend, config, marker)
    except _SubmitterNotStarted:
        # Only the launch call can raise this sentinel. In particular, a
        # missing file while persisting an accepted receipt cannot clear it.
        marker.unlink()
        raise
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError(f'{exc}；{SUBMISSION_WARNING}') from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config')
    parser.add_argument('subset', nargs='?')
    parser.add_argument('--foreground', action='store_true')
    args = parser.parse_args(argv)
    try:
        return submit(args.config, args.subset, foreground=args.foreground)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f'停止：{exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
