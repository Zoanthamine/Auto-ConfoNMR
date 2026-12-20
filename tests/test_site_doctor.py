"""Site diagnostics are tested without starting Bash or external software."""
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import site_doctor as doctor


@pytest.mark.parametrize(('package', 'failure', 'status', 'detail'), [
    ('openconf', ModuleNotFoundError('private path', name='openconf'), 'warn', '未安装'),
    ('matplotlib', ImportError('private path'), 'warn', '导入失败'),
    ('numpy', ModuleNotFoundError('private path', name='private_dependency'),
     'fail', '导入失败（依赖模块缺失）'),
    ('rdkit', RuntimeError('private path'), 'fail', '导入失败'),
])
def test_python_dependency_severity_and_redaction(monkeypatch, package, failure, status, detail):
    def import_package(name):
        if name == package:
            raise failure
        return SimpleNamespace(__version__='1.2.3 (private build)')

    monkeypatch.setattr(doctor.importlib, 'import_module', import_package)
    report = doctor._python()
    assert report['status'] == status
    assert package in report['detail'] and detail in report['detail']
    assert 'private' not in json.dumps(report)


@pytest.mark.parametrize(('returncode', 'summary'), [
    (80, '生成的环境脚本（runtime.sh）加载失败'),
    (126, '无法启动目标 Python'),
    (127, '无法启动目标 Python'),
    (1, '目标 Python 或诊断子进程未能完成'),
])
def test_runtime_errors_have_distinct_redacted_reports(monkeypatch, returncode, summary):
    monkeypatch.setattr(doctor.shutil, 'which', lambda command: '/private/bash')
    monkeypatch.setenv('BASH_ENV', '/private/startup.sh')
    run = Mock(return_value=SimpleNamespace(returncode=returncode))
    monkeypatch.setattr(doctor.subprocess, 'run', run)

    report = doctor.run_doctor({'secret': '/private/site.json'}, 'private-content')
    assert report['runtime']['status'] == 'fail'
    assert report['runtime']['summary'] == summary
    assert all(row['status'] == 'warn' for key, row in report.items() if key != 'runtime')
    assert 'private' not in json.dumps(report)
    assert 'source "$1" || exit 80' in run.call_args.args[0][5]
    assert 'BASH_ENV' not in run.call_args.kwargs['env']
    assert run.call_args.kwargs['stdout'] == run.call_args.kwargs['stderr'] == subprocess.DEVNULL


@pytest.mark.parametrize(('backend_name', 'queue_ok', 'required', 'status'), [
    ('pbs', True, ('qsub', 'qstat'), 'pass'),
    ('pbs', False, ('qsub', 'qstat'), 'fail'),
    ('slurm', True, ('sbatch', 'squeue', 'sacct', 'scancel'), 'pass'),
    ('local', None, ('env', 'bash', 'flock'), 'pass'),
])
def test_scheduler_checks_availability_and_only_queries_queue(monkeypatch, backend_name, queue_ok, required, status):
    queue = Mock(return_value=queue_ok)
    backend = SimpleNamespace(name=backend_name, verify_queue=queue)
    monkeypatch.setattr(doctor, 'get_backend', lambda site: backend)
    lookup = Mock(side_effect=lambda name: '/private/'+name if name in required else None)
    monkeypatch.setattr(doctor, '_lookup', lookup)
    monkeypatch.setattr(doctor, '_pbs_qstat', Mock(return_value='/private/fallback/qstat'))
    run = Mock(return_value=(0, 'UTF-8\n'))
    monkeypatch.setattr(doctor, '_run', run)

    report = doctor._scheduler({})
    assert report['status'] == status
    assert all(f'{name}：已找到' in report['detail'] for name in required)
    assert {'nohup', 'setsid'}.isdisjoint(call.args[0] for call in lookup.call_args_list)
    run.assert_called_once_with(['locale', 'charmap'])
    assert queue.call_count == int(queue_ok is not None)
    assert 'private' not in json.dumps(report)


@pytest.mark.parametrize(('binary_failure', 'xtbpath', 'status'), [
    ('crest', '/private/data', 'fail'),
    ('obabel', '/private/data', 'fail'),
    (None, None, 'warn'),
    (None, '/private/data', 'pass'),
])
def test_sampling_checks_all_binaries_and_xtbpath(monkeypatch, binary_failure, xtbpath, status):
    if xtbpath is None:
        monkeypatch.delenv('XTBPATH', raising=False)
    else:
        monkeypatch.setenv('XTBPATH', xtbpath)
    monkeypatch.setattr(doctor, '_lookup', lambda command: '/private/'+command)
    binary = Mock(side_effect=lambda path:
                  ('fail', '缺库：libexample.so.1') if path == f'/private/{binary_failure}'
                  else ('pass', '架构和动态库检查通过'))
    monkeypatch.setattr(doctor, '_binary_check', binary)
    version = Mock(return_value=('pass', '1.2.3'))
    monkeypatch.setattr(doctor, '_version_probe', version)

    report = doctor._sampling({'crest': 'crest', 'obabel': 'obabel'})
    assert [call.args[0] for call in binary.call_args_list] == ['/private/crest', '/private/xtb', '/private/obabel']
    assert version.call_count == (2 if binary_failure else 3)
    assert report['status'] == status
    assert 'XTBPATH：'+('已设置' if xtbpath else '未设置') in report['detail']
    assert 'private' not in json.dumps(report)


def test_wrapper_version_does_not_confirm_linkage(monkeypatch, tmp_path):
    wrapper = tmp_path/'wrapper'
    wrapper.write_text('#!/bin/sh\nexec /private/real-tool "$@"\n', encoding='utf-8')
    monkeypatch.setattr(doctor, '_lookup', lambda command: str(wrapper))
    monkeypatch.setattr(doctor, '_version_probe', lambda *args: ('pass', '1.2.3'))
    monkeypatch.setenv('XTBPATH', '/private/data')

    report = doctor._sampling({'crest': 'crest', 'obabel': 'obabel'})
    assert report['status'] == 'warn'
    assert 'CREST 二进制：非 ELF 文件，未做 ldd 检查' in report['detail']
    assert 'OpenBabel 版本：1.2.3' in report['detail']
    assert 'private' not in json.dumps(report)


@pytest.mark.parametrize(('code', 'output', 'expected'), [
    (0, 'libexample.so.1 => not found\n/private/path => /private/path', ('fail', '缺库：libexample.so.1')),
    (1, "/private/path: version `GLIBC_2.34' not found", ('fail', '缺 GLIBC 版本：GLIBC_2.34')),
    (1, '\tnot a dynamic executable\n', ('warn', 'ldd 无法判断是静态 ELF 还是动态加载器不可用')),
    (None, '', ('warn', 'ldd 未能验证')),
])
def test_binary_check_reports_only_normalized_ldd_evidence(monkeypatch, tmp_path, code, output, expected):
    path = tmp_path/'crest'
    header = b'\x7fELF\x02\x01'+bytes(12)+bytes((62, 0))
    path.write_bytes(header)
    monkeypatch.setattr(doctor.platform, 'machine', lambda: 'x86_64')
    monkeypatch.setattr(doctor, '_lookup', lambda command, env: '/private/ldd')
    monkeypatch.setattr(doctor, '_run', lambda *args: (code, output))

    assert doctor._binary_check(path) == expected
