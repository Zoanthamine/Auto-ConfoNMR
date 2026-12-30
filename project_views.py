#!/usr/bin/env python3
"""Publish readable, non-destructive views of a project's original calculation files."""
import argparse
import json
import os
from pathlib import Path
import time
import project_overview
from project_overview import geometry
from project_config_reader import load_config
from project_files import atomic_text, link_file, publish_directory
from progress_status import snapshot, read_json


def event(project,kind,**values):
    try:
        p=Path(project)/'运行日志'/'software_events.jsonl';p.parent.mkdir(parents=True,exist_ok=True)
        with p.open('a',encoding='utf-8') as f:
            f.write(json.dumps(dict(time=time.strftime('%Y-%m-%d %H:%M:%S'),event=kind,**values),ensure_ascii=False)+'\n')
    except OSError as exc:
        print('软件事件索引写入失败，独立原始日志仍保留：'+str(exc),flush=True)


def collect(project, copy_logs=False, *, display_root=None):
    from experiment_batch import collect_comparisons
    from workflow_log import build as build_workflow_log
    return project_overview.collect(
        project, copy_logs, display_root=display_root, snapshot=snapshot,
        read_json=read_json, collect_comparisons=collect_comparisons,
        build_workflow_log=build_workflow_log)


def refresh_from_env():
    project=os.environ.get('NMR_PROJECT_DIR')
    if not project:return
    try:collect(project,False)
    except Exception as exc:print('查看目录更新未完成（原始计算日志仍保留）：'+str(exc),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('project');p.add_argument('--copy',action='store_true')
    a=p.parse_args();print(json.dumps(collect(a.project,a.copy),ensure_ascii=False))
