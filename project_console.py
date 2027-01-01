#!/usr/bin/env python3
"""Chinese project settings and short manual entry points; science stays in nmrflow."""
import argparse
import os
import project_config_reader as reader
from contextlib import ExitStack, contextmanager
from datetime import datetime
import getpass
import json
import calibration_profiles
from pathlib import Path
import re
import shutil
import subprocess
import sys
import shlex
import tempfile
from cluster_config import EXTERNAL_WORKBOOKS, load_site, install_resources, runtime_text, missing_resources
from project_inputs import candidate_id
from v62_protocol import parse_cores, valid_cores
from project_render import (initialize, manifest, preview_inputs, publish_overview,
                            settings_text, write_module_selection)
from pbs_qstat import classify_job, job_record_exists
import pbs_scheduler
from project_staging import destination, local_project_at, require_pbs_project, staged_project
from runtime_files import _read_member, copy_runtime

from project_views import atomic_text, collect, link_file, load_config
from protocol_options import (apply_choices, coupling_mode, LAYOUT, NMR_PROFILES,
                              CLUSTERS, BUDGET_PROFILES, TASK_PRESETS)
from project_options import extend_methods, project_config, project_settings
from solvent_options import canonical_solvent, SOLVENTS
from nmrflow import CH2_PAIRING_MODES, format_locked_ch2_sites, parse_locked_ch2_carbons, resolve_ch2_pairing
import module_options as mo

ROOT=Path(__file__).resolve().parent
PY=sys.executable
HOME=Path.home()
ENTRIES={'01_submit.sh':'submit','02_status.sh':'status','03_compare.sh':'compare','04_collect.sh':'collect'}


def entry_scripts(python):
    """Render the complete PBS entry points for installation and static checks."""
    for name,action in ENTRIES.items():
        script='''#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\\n\\t'
PROJECT_DIR="$(cd -- "$(dirname -- "${{BASH_SOURCE[0]}}")" && pwd)"
readonly PROJECT_DIR
exec {python} -B "$PROJECT_DIR/workflow/project_console.py" {action} "$PROJECT_DIR" "$@"
'''.format(python=shlex.quote(python or PY),action=action)
        note = {'compare':'# 自动检查所有实验表后逐一比较；仅检查用：bash 03_compare.sh --check-only\n', 'collect':'# 收集所有已完成样品及历史比较结果，不提交计算。\n'}.get(action, '')
        script=script.replace('set -Eeuo pipefail',note+'set -Eeuo pipefail')
        yield name, script


def install_entries(project,workflow,python=None):
    for name, script in entry_scripts(python):
        atomic_text(project/name,script);(project/name).chmod(0o755)


def render_pbs(template: str, project: Path) -> str:
    """The scheduler may spool this script far from the published workflow."""
    if not project.is_absolute() or any(c in str(project) for c in "\r\n\0"):
        raise ValueError("Invalid PBS project path")
    job_name = re.sub(r'[^A-Za-z0-9_-]', '_', project.name)[:15]
    if not re.match(r'[A-Za-z]', job_name):
        job_name = ('V5_' + job_name)[:15]
    script, names = re.subn(r'(?m)^#PBS -N [^\n]+$', '#PBS -N ' + job_name, template)
    home = "readonly WORKFLOW_HOME=" + shlex.quote(str(project / "workflow"))
    script, homes = re.subn(r"(?m)^readonly WORKFLOW_HOME='__PROJECT_WORKFLOW__'$",
                            lambda _: home, script)
    if names != 1 or homes != 1:
        raise ValueError('PBS程序路径或作业名格式已改变，请检查 run_nmr.pbs')
    return script


def prepare(project,structures,charge=0,multiplicity=1,cap=None,nmr_profile='orca7',clustering_profile='coarse',modules=None,module_analysis=None,solvent='chloroform',budget_profile='rigid',opt_engine='orca_b97_3c',opt_solvation='none',sampling_engine='crest_gff_gfn2',sampling_solvation='alpb',openconf_enabled=True,gfn2_energy_window_kcal=None,experiment=None,task_preset=None,nmr_methods=None,*,pdb_companions=(),assignments=None,studio_commands=None,
            hbond_profile='off',hbond_reserve_slots=None,sp_freq_window_kcal=None,calibration=calibration_profiles.DEFAULT,
            _pbs_target=None, v62=None, cores=None):
    if cores is not None:
        if _pbs_target is not None or not valid_cores(cores):
            raise ValueError('核数选项限个人命令行建项，受管工程请使用站点授权资源')
    if v62 is not None:
        if ((_pbs_target is not None and getattr(_pbs_target, 'v62_options', None) != v62)
                or task_preset not in (None, 'economy_nmr')
                or nmr_methods not in (None, ['NMR_fast']) or cap is not None or
                sampling_engine != 'crest_gff_gfn2' or sampling_solvation != 'alpb'
                or opt_engine != 'orca_b97_3c' or opt_solvation != 'none'
                or gfn2_energy_window_kcal is not None or sp_freq_window_kcal is not None):
            raise ValueError('V6.2 使用固定计算路线，请通过 --n-dft 和 --n-sph 调整预算')
        task_preset = 'economy_nmr'
    if nmr_profile not in NMR_PROFILES or clustering_profile not in CLUSTERS:raise ValueError('无效方案，尚未建立项目')
    final = destination(project, ROOT)
    structures=[Path(p).resolve() for p in structures]
    if not structures or not all(p.is_file() for p in structures):raise ValueError('未找到明确指定的输入结构')
    task = project_settings(
        cap=cap, nmr_profile=nmr_profile, clustering_profile=clustering_profile,
        modules=modules, module_analysis=module_analysis, solvent=solvent,
        budget_profile=budget_profile, opt_engine=opt_engine, opt_solvation=opt_solvation,
        sampling_engine=sampling_engine, sampling_solvation=sampling_solvation,
        openconf_enabled=openconf_enabled, gfn2_energy_window_kcal=gfn2_energy_window_kcal,
        task_preset=task_preset, nmr_methods=nmr_methods, hbond_profile=hbond_profile,
        hbond_reserve_slots=hbond_reserve_slots, sp_freq_window_kcal=sp_freq_window_kcal,
        calibration=calibration)
    if task['sampling_solvation'] != sampling_solvation:
        print('Pyridine: CREST ALPB unavailable, using gas sampling only. CPCM pyridine retained for NMR.')
    needs_workbooks = task['modules']['base'] == 'nmr'
    if len(structures)==1 and needs_workbooks:
        checks = [name for key, name in (('dp5', 'DP5'), ('ann_pra', 'ANN-PRA')) if task['modules'][key]]
        print('单候选报告会列出可用的位移误差。已选独立质检为 '+('、'.join(checks) or '无')+'。')
    v62_site = ROOT/'config/cluster.v62.json'
    if v62 is not None and _pbs_target is None and v62_site.is_file():
        site = load_site(v62_site)
    else:
        site = load_site() if _pbs_target is None else _pbs_target.configuration(final)
    missing=missing_resources(site,needs_workbooks)
    if missing:raise ValueError('外部资源缺少：'+', '.join(missing))
    reserved = (site.get('pbs_publication') == 'private_reserved' and
                (_pbs_target is None or getattr(_pbs_target, "private_reserved", False) is True))
    with staged_project(final, private_pbs=reserved) as project:
        wf = project / 'workflow'
        copy_runtime(ROOT, wf, pbs=True)
        initialize(project, structures, charge, multiplicity)
        for pdb in pdb_companions:
            shutil.copy2(pdb, project/'inputs'/(candidate_id(pdb.stem)+'.pdb'))
        install_resources(site,wf,needs_workbooks)
        atomic_text(wf/'config/cluster.json',json.dumps(site,ensure_ascii=False,indent=2)+'\n')
        atomic_text(wf/'cluster_runtime.sh',runtime_text(site))
        script = wf / 'run_nmr.pbs'
        atomic_text(script, render_pbs(script.read_text(encoding='utf-8'), final))
        script.chmod(0o755)
        cfg=json.loads((project/'job.json').read_text(encoding='utf-8'))
        cfg['software'] = dict(site['software'])
        cfg = project_config(cfg, task)
        if cores is not None:
            cfg['cores'] = cores
            # Retain the total memory budget. Only lower a new project's per-process
            # cap if the stock template would breach the strict 85% safety margin.
            if cores * cfg['orca_maxcore_mb'] * 100 >= cfg['memory_gb'] * 1024 * 85:
                cfg['orca_maxcore_mb'] = cfg['memory_gb'] * 1024 * 80 // (100 * cores)
                print(f"保留工程内存预算，每核 MaxCore 调整为 {cfg['orca_maxcore_mb']} MB，请复核。")
        if _pbs_target is not None:
            cfg.update(_pbs_target.budget())
        if v62 is not None:
            from v62_protocol import configure
            configure(cfg, **v62)
        if v62 is not None or cores is not None:
            from project_options import validate_config
            validate_config(cfg)
        atomic_text(project/'job.json',json.dumps(cfg,ensure_ascii=False,indent=2)+'\n')
        atomic_text(project/'project.ini',settings_text(cfg))
        publish_overview(project, cfg)
        if len(cfg['candidates']) > 1:
            try:
                from isomer_align import audit_input_hydrogens
                hydrogen_audit = audit_input_hydrogens(project, cfg['candidates'], cfg['charge'])
            except (ImportError, ValueError, RuntimeError) as exc:
                hydrogen_audit = {'status': 'unavailable', 'reason': str(exc)}
            if 'reason' in hydrogen_audit:
                hydrogen_audit['reason'] = hydrogen_audit['reason'].replace(str(project), str(final))
            atomic_text(project/'input_hydrogen_alignment.json',
                        json.dumps(hydrogen_audit, ensure_ascii=False, indent=2)+'\n')
            changed = sum(row['different_atom_ids'] and row['kind'] == 'H'
                          for row in hydrogen_audit.get('aligned_groups', []))
            if changed or hydrogen_audit['status'] == 'unavailable':
                print('候选氢编号需复核，详见 input_hydrogen_alignment.json。')
        preview_inputs(project,cfg,wf)
        install_entries(project,wf,site['python']);manifest(project,wf)
        try:
            guide = _read_member(ROOT, 'docs/V6.2-kernel.zh-CN.md' if v62 is not None else 'docs/V5_ORCA7.md')
        except ValueError as exc:
            if not isinstance(exc.__cause__, FileNotFoundError):
                raise
        else:
            (project / '使用说明.md').write_bytes(guide)
        collect(project, False, display_root=final)
        write_module_selection(project,cfg)
        templates={'experiment_j.template.csv':'signal,j_hz,mode,bond_count,du4_class\n',
                   'assignments_j.template.csv':'candidate,signal,atoms_a,atoms_b,du4_class\n',
                   'experiment_noe.template.csv':'signal,intensity,is_reference,ref_distance_angstrom\n',
                   'assignments_noe.template.csv':'candidate,signal,atoms_a,atoms_b\n',
                   'experiment_ecd.template.csv':'wavelength_nm,delta_epsilon\n'}
        for name,text in templates.items():atomic_text(project/name,text)
        if experiment is not None:
            shutil.copyfile(experiment, project/'experiment.csv')
        if assignments is not None:
            shutil.copyfile(assignments, project/'assignments.csv')
        if studio_commands is not None:
            atomic_text(project/'studio_cluster_steps.txt', studio_commands)
        version = (wf / 'VERSION').read_text(encoding='utf-8-sig').strip()
        if _pbs_target is not None:
            _pbs_target.seal(project, final)
    if v62 is not None:
        version += ' · 计算内核 V6.2'
    print(f'\nConfoNMR {version} 项目已建好：'+str(final)
          +'\n先核对 project.ini 和 计算方案.md，再运行 01_submit.sh 提交。'
          +'\n实验 CSV 可稍后补齐。操作步骤见 使用说明.md。')


def prepare_from_export(project, export_path, *, calibration=None, _pbs_target=None):
    """Prepare from the exact files validated by the Studio importer."""
    from portable_archive import read_directory
    from studio_export import STUDIO_EXPORT_OPTIONS, read_export

    files = read_directory(export_path)
    data, assignments = read_export(files)
    with tempfile.TemporaryDirectory(prefix='confonmr_import_') as tmp:
        folder = Path(tmp)
        (folder/'inputs').mkdir()
        for name, content in files.items():
            if name != 'studio_export.json':
                (folder/name).write_bytes(content.encode('utf-8'))
        structures = [folder/item.get('sdf', item['input']) for item in data['candidates']]
        companions = [folder/item['input'] for item in data['candidates'] if 'sdf' in item]
        if data['experiment'] and data['experiment']['rows'] and not assignments:
            print('实验峰待配对：未提供 assignments.csv')
        return prepare(project, structures, pdb_companions=companions,
                       _pbs_target=_pbs_target,
                       experiment=folder/'experiment.csv' if data['experiment'] else None,
                       assignments=folder/'assignments.csv' if assignments else None,
                       calibration=calibration or data.get('calibration', calibration_profiles.DEFAULT),
                       **{key: data[key] for key in STUDIO_EXPORT_OPTIONS if key in data})


def update_ini_task_details(ini, cfg):
    """Keep user comments and comparison settings when syncing a direct job edit."""
    modules = mo.options(cfg)
    values = {**modules, 'ecd_methods': ','.join(modules['ecd_methods']),
              'task_preset': cfg['task_preset'], 'nmr_methods': ','.join(cfg['methods'])}
    text = ini.read_text(encoding='utf-8-sig')
    pattern = r'(?ms)^[ \t]*\[模块\][^\n]*\n.*?(?=^[ \t]*\[[^\n]+\]|\Z)'
    def update(match):
        section = match.group()
        for key, value in values.items():
            section, count = re.subn(r'(?m)^([ \t]*'+key+r'[ \t]*=[ \t]*)[^\n]*',
                                     lambda m: m[1]+str(value), section)
            if not count:
                section += key+' = '+str(value)+'\n'
        return section
    revised, sections = re.subn(pattern, update, text, count=1)
    atomic_text(ini, revised if sections else text.rstrip()+'\n\n'+mo.settings_text(cfg))


def install_missing_workbooks(workflow):
    site_path = workflow/'config/cluster.json'
    if not site_path.is_file():
        return
    names = [name for name in EXTERNAL_WORKBOOKS if not (workflow/'upstream'/name).is_file()]
    if not names:
        return
    bundle = Path(load_site(site_path)['resource_bundle'])/'upstream'
    missing = [name for name in names if not (bundle/name).is_file()]
    if missing:
        raise ValueError('外部资源缺少：'+', '.join(missing))
    for name in names:
        link_file(bundle/name, workflow/'upstream'/name, copy=True)


def sync(project,write=True,*,submission_locked=False,append_methods=(),dp5=None):
    if local_project_at(project):
        return _sync(project,write,append_methods,dp5,frozen=True)
    if write and not submission_locked:
        with _submission_gate(project):
            return _sync(project,write,append_methods,dp5)
    if write:
        pbs_scheduler.require_gate(Path(project))
    return _sync(project,write,append_methods,dp5,queue_checked=submission_locked)


def _sync(project,write,append_methods=(),dp5=None,*,frozen=False,queue_checked=False):
    from nmrflow import project_rules
    from workflow_lock import candidate_locks, output_lock
    if frozen and write:
        raise ValueError("Frozen local settings are read-only")
    if not write:
        return reader.read_project(project, rules=project_rules(), frozen=frozen,
                                   append_methods=append_methods, dp5=dp5, extend=extend_methods)

    project = Path(project).resolve()
    proposal = reader.parse(project, rules=project_rules(), append_methods=append_methods,
                            dp5=dp5, extend=extend_methods)
    path, ini, prior = proposal.path, proposal.ini, proposal.prior
    cfg, p, out = proposal.cfg, proposal.settings, proposal.output
    changed, direct_edit = proposal.changed, proposal.direct_edit
    extending = proposal.check_extensions()
    with ExitStack() as locks:
        if (extending or changed or direct_edit) and out.is_dir():
            locks.enter_context(candidate_locks(out, proposal.candidate_ids))
            locks.enter_context(output_lock(out, guard_name='.workflow.guard_post'))
            locks.enter_context(output_lock(out))
            extending = proposal.check_extensions()
        proposal.recheck()
        pbs_scheduler.check_clear(project)
        if not queue_checked and (extending or changed) and any((project/name).is_file() for name in
                ('提交记录.json', 'SUBMISSION.json', 'workflow/submissions.tsv', 'pbs-requests.json')):
            queue_guard(project)
        if mo.options(cfg)['base'] == 'nmr' and (extending or mo.options(prior)['base'] == 'conformers'):
            install_missing_workbooks(project/'workflow')
        atomic_text(path,json.dumps(cfg,ensure_ascii=False,indent=2)+'\n')
        if direct_edit or append_methods or dp5 is not None:
            update_ini_task_details(ini,cfg)
            p.read(ini,encoding='utf-8-sig')
        publish_overview(project, cfg)
        write_module_selection(project,cfg)
        workflow = project / 'workflow'
        preview_inputs(project, cfg, workflow if workflow.is_dir() else ROOT)
    return path,cfg,p


def queue_guard(project):
    require_pbs_project(project)
    pbs_scheduler.guard(project)


@contextmanager
def _submission_gate(project):
    from workflow_lock import output_lock, GateBusy, _guard_owner
    gate = Path(project) / '运行日志/提交互斥'
    with ExitStack() as stack:
        try:
            stack.enter_context(output_lock(gate, reclaim=False))
        except GateBusy as busy:
            owner = _guard_owner(gate / '.workflow.guard/owner.json')
            pbs_scheduler.inspect_owner(owner)
            raise GateBusy('Another workflow/postprocessor holds the submission gate. '
                           'Check the owner and original receipts manually.') from busy
        yield


def submit(project, batch_size=4, *, append_methods=(), dp5=None, confirmation=None, _pbs_target=None):
    require_pbs_project(project)
    with _submission_gate(project):
        return submit_once(project, batch_size, submission_locked=True, append_methods=append_methods,
                           dp5=dp5, confirmation=confirmation, _pbs_target=_pbs_target)


def reconcile(project, request, batch, result, evidence, *, job=None, authority=None):
    """Trusted site operator records a finding. This operation cannot submit."""
    require_pbs_project(project)
    with _submission_gate(project):
        return pbs_scheduler.reconcile(Path(project).resolve(), request, batch, result, evidence,
                                       job=job, authority=authority)


def cancel_batch(project, request, batch, job, confirmed_candidates):
    require_pbs_project(project)
    with _submission_gate(project):
        return pbs_scheduler.cancel(Path(project).resolve(), request, batch, job, confirmed_candidates)


def _pending_candidates(project, cfg, out):
    from nmrflow import candidate_complete, resolve_calculation_paths
    expected = {'config': resolve_calculation_paths(cfg, project)}
    pending = []
    for candidate in cfg['candidates']:
        cid = candidate['id']
        run = out/cid
        if candidate_complete(run, expected, for_reuse=True):
            continue
        if 'task_preset' not in cfg and candidate_complete(run):
            old = json.loads((run/'state.json').read_text(encoding='utf-8'))
            if 'config' not in old.get('identity', {}):
                continue  # Earliest records only reported completion.
        pending.append(cid)
    return pending


def _submission_plan(project, cfg, batch_size):
    from nmrflow import calculation_config
    _, _, out = load_config(project)
    pending = _pending_candidates(project, cfg, out)
    if not pending:
        raise ValueError('本项目已经计算完成。复看用02，改实验数据用03，不重新提交。')
    return pbs_scheduler.plan(project, cfg, pending, batch_size, calculation_config(cfg))


def preview_submission(project, batch_size=4):
    require_pbs_project(project)
    _, cfg, _ = sync(project, write=False)
    return _submission_plan(project, cfg, batch_size)


def submit_once(project, batch_size=4, *, submission_locked=False, append_methods=(), dp5=None,
                confirmation=None, _pbs_target=None):
    project = Path(project)
    require_pbs_project(project)
    if not submission_locked:
        return submit(project, batch_size, append_methods=append_methods, dp5=dp5,
                      confirmation=confirmation, _pbs_target=_pbs_target)
    pbs_scheduler.require_gate(project)
    if _pbs_target is not None and (confirmation is None or _pbs_target.project != project):
        raise ValueError('请核对已冻结的工程及提交计划')
    queue_guard(project)
    options = {'append_methods': append_methods, 'dp5': dp5} if append_methods or dp5 is not None else {}
    if confirmation is not None:
        if options or preview_submission(project, batch_size) != confirmation:
            raise ValueError('提交计划已改变，请重新确认')
    if _pbs_target is None:
        _, cfg, _ = sync(project, submission_locked=True, **options)
    else:
        # The frozen host never edits settings. Serializing the INI projection
        # again can reorder JSON members and invalidate the exact file receipt.
        _, cfg, _ = sync(project, write=False)
    plan = _submission_plan(project, cfg, batch_size)
    if confirmation is not None and plan != confirmation:
        raise ValueError('实际提交计划已改变，请重新确认')
    print('检查配置、软件和输入，通过后提交{}批……'.format(len(plan['groups'])), flush=True)
    script = ROOT / 'submit.sh'
    if _pbs_target is not None:
        # The live host imports this module from the installation. The helper
        # must use its own frozen cluster_runtime.sh, checked inside the gate.
        _pbs_target.verify()
        script = project / 'workflow/submit.sh'
    submitted, rows = pbs_scheduler.dispatch(project, script, plan, atomic_text)
    atomic_text(project/'提交记录.json', json.dumps(rows, ensure_ascii=False, indent=2)+'\n')
    print('以后运行02_status.sh查看；总日志在运行日志/run_*.log，量化正文在过程文件内独立软件日志。')
    return submitted


def status(project):
    require_pbs_project(project)
    collect(project,False)
    from progress_status import main as live_status
    live_status([str(project),'--html'])
    print('打开计算总览.html，或进入过程文件查看；这不会提交计算。')


def compare(project,check_only=False,annpra_only=False,experiment=None,assignments=None,annpra_method='04',auto_assign=False,*,dp5=None,calibration=None,prediction=False):
    if not check_only:queue_guard(project)
    if annpra_only or annpra_method!='04':
        raise ValueError('ANN-PRA is unavailable in V5.')
    if experiment or assignments:
        raise ValueError('Use the project experiment and assignment files for V5 batch comparison.')
    _,cfg,p=sync(project,write=False) if check_only else sync(project)
    if calibration:
        cfg['calibration']=calibration
    if dp5 is not None:
        if dp5 and ('02' not in cfg['methods'] or mo.options(cfg)['base'] != 'nmr'):
            raise ValueError('DP5 需要已有方法 02。缺少 02 时请用 01_submit.sh --append-methods 02 --dp5。')
        cfg['modules'] = dict(mo.options(cfg), dp5=dp5)
    return compare_ready(project, cfg, p, check_only=check_only, auto_assign=auto_assign,
                         prediction=prediction)


def compare_ready(project, cfg, p, *, check_only=False, auto_assign=False, automatic=False, prediction=False):
    """Check-only is nonpublishing. All committed reports use the same full-project gate."""
    from experiment_batch import discover, run_batch
    if auto_assign:
        cfg = dict(cfg, auto_assign_unassigned=True)
    if check_only:
        if mo.options(cfg)['base'] == 'conformers' or not discover(
                project, p, allow_empty=True, require_assignments=not cfg.get('auto_assign_unassigned')):
            print('没有核磁位移实验表；未执行比较或模块重新导出。')
            return {'status': 'no_nmr_experiment', 'samples': []}
        return run_batch(project, cfg, p, check_only=True)
    from report_publication import publish_pbs
    result = publish_pbs(project, cfg, prediction=prediction, callback=automatic)
    for row in result['samples']:
        print(row['sample']+' 诊断报告：'+str(Path(project)/row['result']/'诊断报告.html'), flush=True)
    return result


def export_unpaired_report(project, cfg, waiting=None):
    """Explicit prediction never consults experiments, even if they exist."""
    from report_publication import publish_pbs
    return publish_pbs(project, cfg, prediction=True)


def automatic_post(project, cfg, output):
    """The last PBS batch may publish. The marker is a receipt, never cache authority."""
    from nmrflow import candidate_complete, resolve_calculation_paths
    expected = {'config': resolve_calculation_paths(cfg, project)}
    if not all(candidate_complete(output/c['id'], expected, for_reuse=True) for c in cfg['candidates']):
        return
    try:
        return compare_ready(project, cfg, None, automatic=True)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print('自动后处理待重试。可用 03_compare.sh 使用现有产物更新：'+str(exc), file=sys.stderr)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['prepare','submit','status','compare','collect','preview','observe','receipts','reconcile']);p.add_argument('project',nargs='?');p.add_argument('--inputs',nargs='+');p.add_argument('--charge',type=int,default=0);p.add_argument('--multiplicity',type=int,default=1);p.add_argument('--cap',type=int,default=None)
    p.add_argument('--request', help='待核实请求的完整编号')
    p.add_argument('--batch', type=int, help='批次序号，从 1 开始')
    p.add_argument('--finding', choices=['accepted', 'rejected', 'unknown'])
    p.add_argument('--evidence', help='站点核对回执或工单索引')
    p.add_argument('--job-id', help='含服务器名的完整作业号')
    p.add_argument('--from-export', type=Path, help='prepare：从 Studio 的 studio_export.json 导入建项参数')
    p.add_argument('--budget-profile',choices=list(BUDGET_PROFILES)+['custom'],default='rigid',help='构象预算档位：ultra_rigid(4.0,6) / rigid(5.0,10) / flexible(5.0,15) / very_flexible(6.0,25) / custom')
    p.add_argument('--gfn2-window',type=float,default=None,help='自定义GFN2能量窗口(kcal/mol)，留空按档位')
    p.add_argument('--opt-engine',choices=['orca_b97_3c','orca_r2scan_svp','orca_r2scan3c'],default='orca_b97_3c',help='几何优化与频率引擎：默认orca_b97_3c')
    p.add_argument('--opt-solvation',choices=['none','cpcm'],default='none',help='几何优化溶剂化：none(气相)或cpcm')
    p.add_argument('--hbond-profile', choices=['off', 'polyol'], default='off', help='启用多氢键分层选帧及 CPCM 几何配置')
    p.add_argument('--hbond-slots', type=int, help='多氢键构象的补充名额，默认上限的三分之一')
    p.add_argument('--sp-freq-window', type=float, help='CPCM 单点能到频率的相对能量窗，多氢键默认 4.0 kcal/mol')
    p.add_argument('--nmr-profile',choices=list(NMR_PROFILES),default='orca7')
    p.add_argument('--solvent',default='chloroform',help='屏蔽使用实际溶剂 CPCM，JHH_fast 使用气相')
    p.add_argument('--sampling-engine',choices=['crest_gff_gfn2','crest_gfn2_quick'],default='crest_gff_gfn2',help='构象采样引擎：默认crest_gff_gfn2')
    p.add_argument('--sampling-solvation',choices=['alpb','none'],default='alpb',help='CREST采样隐式溶剂：alpb(默认)或none(气相)')
    p.add_argument('--no-openconf',action='store_true',help='关闭OpenConf <=50帧轻量并池补漏')
    p.add_argument('--clustering-profile',choices=list(CLUSTERS),default='coarse')
    p.add_argument('--task-preset',choices=[*TASK_PRESETS,'custom'])
    p.add_argument('--nmr-methods',help='NMR方法编号，逗号分隔，例如 NMR_fast,NMR_acc')
    p.add_argument('--append-methods',help='submit 时保留旧方法并追加指定方法，例如 NMR_acc（NMR_ctrl 为可选备用档）')
    p.add_argument('--base',choices=['nmr','conformers'])
    p.add_argument('--conformer-weight',choices=['free_energy','gfn2_energy'])
    p.add_argument('--coupling',action='store_true',default=None);p.add_argument('--ecd',action='store_true',default=None)
    p.add_argument('--ecd-methods',type=lambda s:[i.strip() for i in s.split(',')])
    p.add_argument('--ecd-states',type=int)
    p.add_argument('--ecd-solvent')
    p.add_argument('--ann-pra',action='store_true',default=None,help=argparse.SUPPRESS)
    dp5_flags = p.add_mutually_exclusive_group()
    dp5_flags.add_argument('--dp5', dest='dp5', action='store_true', default=None, help=argparse.SUPPRESS)
    dp5_flags.add_argument('--no-dp5', dest='dp5', action='store_false', help='关闭 DP5，即使预设默认启用')
    p.add_argument('--top-n',type=int,default=6)
    p.add_argument('--prediction-only', action='store_true', help='compare：隔离全部实验资料，仅发布理论结果')
    p.add_argument('--check-only',action='store_true',help='仅检查核磁实验表和原子归属，用于compare')
    p.add_argument('--annpra-only',action='store_true',help='只用已有屏蔽做ANN-PRA后期比较，不提交计算')
    p.add_argument('--experiment',help='ANN-PRA后期比较的实验CSV；不填则扫描现有实验表')
    p.add_argument('--assignments',help='与--experiment配套的原子归属CSV')
    p.add_argument('--annpra-method',choices=['01','02','04'],default='04',help='ANN-PRA已有屏蔽分支，默认04；01/02为显式外推')
    p.add_argument('--auto-assign',action='store_true',dest='auto_assign',help='缺assignments.csv时按SELF-02单调排序自动归属后比较')
    p.add_argument('--batch-size',type=int,default=4,dest='batch_size',help='提交时每批候选数，默认4；候选更多时拆成多作业并发')
    p.add_argument('--calibration', choices=calibration_profiles.PROFILES, help='建项标定档，或本次比较临时覆盖 INI')
    p.add_argument('--cores', type=parse_cores, metavar='N', help='个人 PBS 新建工程核数，默认 8，至少 2')
    p.add_argument('--protocol', choices=['v5', 'v6.2'], help='prepare --inputs 的计算内核，默认 v5')
    p.add_argument('--n-dft', type=int, help='V6.2 DFT 数量，普通 15，多氢键 20')
    p.add_argument('--n-sph', type=int, help='V6.2 代理 SPH 数量')
    p.add_argument('--loose-opt-window-kcal', type=float)
    p.add_argument('--lowe-imag-rescue-kcal', type=float)
    p.add_argument('--sp-solvation', choices=['smd', 'cosmors'], help='COSMO-RS 保留接口，尚未开放计算')
    a=p.parse_args()
    overrides = dict(N_dft=a.n_dft, N_sph=a.n_sph, loose_opt_window_kcal=a.loose_opt_window_kcal,
                     lowE_imag_rescue_kcal=a.lowe_imag_rescue_kcal, sp_solvation=a.sp_solvation)
    overrides = {k: v for k, v in overrides.items() if v is not None}
    if overrides and a.protocol != 'v6.2':
        p.error('V6.2 参数需要 --protocol v6.2')
    if (a.protocol or a.cores is not None) and (a.action != 'prepare' or not a.project or not a.inputs or a.from_export):
        p.error('--protocol 与 --cores 仅用于 prepare 新项目 --inputs ...')
    v62 = overrides if a.protocol == 'v6.2' else None
    if a.action!='reconcile' and any(x is not None for x in (a.request,a.batch,a.finding,a.evidence,a.job_id)):
        p.error('核实参数仅限 reconcile')
    if a.prediction_only and (a.action != 'compare' or a.check_only or a.auto_assign):
        p.error('--prediction-only 仅用于 compare，不能同时检查或自动归属实验表')
    if a.ann_pra or a.annpra_only or a.dp5:
        p.error('V5 暂无匹配的 ANN-PRA / DP5 标定。请使用 DP4+ 和 STS C。')
    if a.calibration and a.action not in ('prepare', 'compare'):
        p.error('--calibration 仅用于 prepare / compare')
    if a.append_methods is not None and (a.action != 'submit' or not a.append_methods.strip()):
        p.error('--append-methods 仅用于 submit，需指定至少一个方法编号')
    if a.from_export:
        if a.action != 'prepare' or not a.project or a.inputs:
            p.error('--from-export 需要 prepare 和新项目目录，且与 --inputs 互斥')
        return prepare_from_export(a.project, a.from_export, calibration=a.calibration)
    if a.action=='prepare':
        if a.project and a.inputs:
            m = {key: getattr(a, key) for key in ('base','conformer_weight','coupling','ecd','ann_pra','dp5','ecd_methods','ecd_states','ecd_solvent')
                 if getattr(a, key) is not None}
            methods = ([mid.strip() for mid in a.nmr_methods.split(',')] if a.nmr_methods else []
                       ) if a.nmr_methods is not None else None
            return prepare(a.project,a.inputs,a.charge,a.multiplicity,a.cap,a.nmr_profile,a.clustering_profile,m,{'top_n':a.top_n},solvent=a.solvent,budget_profile=a.budget_profile,opt_engine=a.opt_engine,opt_solvation=a.opt_solvation,sampling_engine=a.sampling_engine,sampling_solvation=a.sampling_solvation,openconf_enabled=(not a.no_openconf),gfn2_energy_window_kcal=a.gfn2_window,task_preset=a.task_preset,nmr_methods=methods,hbond_profile=a.hbond_profile,hbond_reserve_slots=a.hbond_slots,sp_freq_window_kcal=a.sp_freq_window,calibration=a.calibration or calibration_profiles.DEFAULT,v62=v62,cores=a.cores)
        project=input('新项目英文名称（例如NMR_Molecule_20261013）：').strip()
        if not re.fullmatch(r'[A-Za-z0-9_-]+',project):raise ValueError('项目名称只能含英文、数字、下划线或短横线')
        folder=Path(input('已上传PDB所在目录：').strip()).expanduser();files=sorted(folder.glob('*.pdb'))
        if not files:raise ValueError('目录中没有.pdb文件')
        print('将只使用以下结构：\n'+'\n'.join(str(x) for x in files))
        if input('确认这些是全部候选？输入yes：').strip().lower()!='yes':raise ValueError('未确认，不建立项目')
        charge=int(input('总电荷[默认0]：') or 0);multi=int(input('自旋多重度[默认1]：') or 1)
        base=input('基础模块：0现有核磁（默认）；1单独构象：').strip() or '0'
        if base not in ('0','1'):raise ValueError('基础模块应为0或1')
        weight='free_energy'
        if base=='1':
            value=input('构象布居：1快速GFN2电子能；2精修自由能（默认）：').strip() or '2'
            if value not in ('1','2'):raise ValueError('布居选项应为1或2')
            weight={'1':'gfn2_energy','2':'free_energy'}[value]
        budget_choice=input('构象预算档位：1极刚性(4.0 kcal/mol, 上限6)；2刚性(5.0 kcal/mol, 上限10，默认)；3柔性(5.0 kcal/mol, 上限15)；4高柔性(6.0 kcal/mol, 上限25)：').strip() or '2'
        if budget_choice not in ('1','2','3','4'):raise ValueError('构象预算选项应为1–4')
        budget_profile={'1':'ultra_rigid','2':'rigid','3':'flexible','4':'very_flexible'}[budget_choice]
        cap_raw=input('自定义最大优化构象数[直接回车按档位，0全部；快速档不使用]：').strip()
        cap=int(cap_raw) if cap_raw else None
        top_n=int(input('导出前几个构象坐标与比例[默认6]：') or 6)
        coupling=ecd=ann_pra=dp5=False
        def yes_no(prompt, default='n'):
            value=input(prompt).strip().lower() or default
            if value not in ('y','n'):raise ValueError('附加模块选项应为y或n')
            return value=='y'
        if weight=='free_energy':
            coupling=yes_no('增加 JHH_fast 气相 FC 模块？y/n[默认n]：')
            ecd=yes_no('增加3圆二色谱ECD模块？y/n[默认n]：')
        solvent='chloroform'
        opt_engine='orca_b97_3c'
        opt_solvation='none'
        if weight=='free_energy':
            menu=list(SOLVENTS)
            print('共用溶剂（ORCA 7 CPCM）：'+ '；'.join(str(i)+' '+SOLVENTS[name][0] for i,name in enumerate(menu,1)))
            choice_solvent=input('选择编号或名称[回车默认1 氯仿]：').strip() or '1'
            if choice_solvent.isdigit():
                if not 1<=int(choice_solvent)<=len(menu):raise ValueError('溶剂编号超出范围')
                solvent=menu[int(choice_solvent)-1]
            else:solvent=canonical_solvent(choice_solvent)
        choice=input('聚类档位：1粗分类（旧标准，默认）；2细分类：').strip() or '1'
        if choice not in ('1','2'):raise ValueError('聚类选项应为1或2')
        samp_choice=input('构象采样引擎：1 CREST GFN-FF + GFN2（自动分档，默认）；2 CREST 纯GFN2快筛：').strip() or '1'
        if samp_choice not in ('1','2'):raise ValueError('采样引擎选项应为1或2')
        sampling_engine={'1':'crest_gff_gfn2','2':'crest_gfn2_quick'}[samp_choice]
        solv_choice=input('CREST采样溶剂化：1 ALPB跟随共用溶剂（默认）；2 气相：').strip() or '1'
        if solv_choice not in ('1','2'):raise ValueError('采样溶剂选项应为1或2')
        sampling_solvation={'1':'alpb','2':'none'}[solv_choice]
        openconf_enabled=yes_no('开启OpenConf<=50帧轻量并池补漏？y/n[默认y]：', default='y')
        modules=dict(mo.DEFAULT_MODULES,base={'0':'nmr','1':'conformers'}[base],conformer_weight=weight,coupling=coupling,ecd=ecd,ann_pra=ann_pra,dp5=dp5)
        prepare(Path(load_site()['projects_root'])/project,files,charge,multi,cap,'orca7',{'1':'coarse','2':'fine'}[choice],modules,dict(mo.DEFAULT_ANALYSIS,top_n=top_n),solvent=solvent,budget_profile=budget_profile,opt_engine=opt_engine,opt_solvation=opt_solvation,sampling_engine=sampling_engine,sampling_solvation=sampling_solvation,openconf_enabled=openconf_enabled,calibration=a.calibration or calibration_profiles.DEFAULT)
    else:
        if not a.project:p.error('需要项目目录')
        project=Path(a.project).resolve()
        # Even read-like commands may regenerate views. Preserve a failed
        # publication before dispatch, including compare --check-only.
        if os.path.lexists(project / reader.PBS_PENDING):
            require_pbs_project(project)
        if a.action=='submit':
            appended = tuple(item.strip() for item in a.append_methods.split(',')) if a.append_methods else ()
            if appended or a.dp5 is not None:
                submit(project,a.batch_size,append_methods=appended,dp5=a.dp5)
            else:
                submit(project,a.batch_size)
        elif a.action=='preview':
            print(json.dumps(preview_submission(project, a.batch_size), ensure_ascii=False))
        elif a.action in ('observe', 'receipts'):
            require_pbs_project(project)
            print(pbs_scheduler.observe(project, offline=a.action=='receipts'))
        elif a.action=='reconcile':
            if not (a.request and a.batch and a.finding and a.evidence):
                p.error('核实要求 --request --batch --finding --evidence')
            reconcile(project, a.request, a.batch, a.finding, a.evidence, job=a.job_id)
            print(pbs_scheduler.observe(project, offline=True))
        elif a.action=='status':status(project)
        elif a.action=='compare':compare(project,a.check_only,a.annpra_only,a.experiment,a.assignments,a.annpra_method,a.auto_assign,dp5=a.dp5,calibration=a.calibration,prediction=a.prediction_only)
        else:print(json.dumps(collect(project,True),ensure_ascii=False))


if __name__=='__main__':
    try:main()
    except (ValueError,OSError,subprocess.SubprocessError) as exc:sys.exit('停止：'+str(exc))
