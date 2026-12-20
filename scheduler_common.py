"""Shared adapter interface and shell-free scheduler command primitives."""
import os
import re
import socket
import subprocess


class SchedulerBackend:
    """Common interface for submission and status evidence."""
    name = ''
    script_name = 'run_nmr_core.sh'

    def validate_config(self, scheduler_cfg):
        raise NotImplementedError

    def build_submit_command(self, site, cfg, script_path, env_vars, *, foreground=False):
        raise NotImplementedError

    def parse_job_id(self, stdout):
        raise NotImplementedError

    def job_state(self, job_id, meta=None):
        raise NotImplementedError

    def active_user_jobs(self, meta=None):
        """Return known active IDs, or None if the listing cannot be verified."""
        raise NotImplementedError

    def verify_queue(self, meta=None):
        return self.active_user_jobs(meta) is not None

    def cancel_job(self, job_id, meta=None):
        raise NotImplementedError

    def current_runtime_context(self):
        return {'scheduler': self.name, 'job_id': os.environ.get('CONFONMR_JOB_ID'),
                'workdir': os.environ.get('CONFONMR_WORKDIR'), 'host': socket.gethostname()}

    def check_allocation(self, cfg, site=None):
        raise NotImplementedError

    def describe_queue(self, job_id, meta=None):
        state = self.job_state(job_id, meta)
        return f'{self.name} 作业 {job_id}：{state or "状态暂不可核实"}'


def scheduler_text(value):
    return isinstance(value, str) and not any(c in value for c in '\r\n\x00')


def export_assignments(env_vars):
    for key, value in env_vars.items():
        if (not isinstance(key, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key)
                or not scheduler_text(value) or ',' in value):
            raise ValueError('调度器导出变量名无效，或变量值含逗号/换行/NUL')
        yield f'{key}={value}'


def run_scheduler(command, *, env=None):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=15, env=env)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
