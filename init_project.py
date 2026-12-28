#!/usr/bin/env python3
"""Create a project from explicitly supplied candidate structures."""
import argparse
import csv
import json
from pathlib import Path
import re
import shutil
from project_staging import destination, staged_project

ROOT = Path(__file__).resolve().parent


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('directory')
    p.add_argument('structures',nargs='+')
    p.add_argument('--charge',type=int,default=0)
    p.add_argument('--multiplicity',type=int,default=1)
    args = p.parse_args()
    structures = [Path(x).resolve() for x in args.structures]
    try:
        target = destination(args.directory, ROOT)
        with staged_project(target) as stage:
            initialize(stage, structures, args.charge, args.multiplicity)
    except (OSError, ValueError) as exc:
        p.error(str(exc))
    print('Project prepared: '+str(target/'job.json'))
    print('Use submit.sh with that configuration. Fill/rename experimental templates when assignments are available.')


def candidate_id(stem):
    return re.sub(r'[^A-Za-z0-9_-]', '_', stem)


def initialize(target, structures, charge, multiplicity):
    """Populate a newly reserved project directory."""
    if not all(x.is_file() for x in structures):
        raise ValueError('One or more structure files do not exist')
    ids = [candidate_id(x.stem) for x in structures]
    if len(set(ids)) != len(ids):
        raise ValueError('Candidate names are not unique after normalization')
    cfg = json.loads((ROOT/'job.example.json').read_text(encoding='utf-8'))
    (target/'inputs').mkdir()
    cfg.update(charge=charge,multiplicity=multiplicity,output='runs/run_001',candidates=[])
    for cid,source in zip(ids,structures):
        name = cid+source.suffix.lower()
        shutil.copy2(source,target/'inputs'/name)
        cfg['candidates'].append({'id':cid,'input':'inputs/'+name})
    (target/'job.json').write_text(json.dumps(cfg,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    write_table_templates(target)


def write_table_templates(target):
    for name,columns in [('experiment',['signal','nucleus','ppm']),
                         ('assignments',['candidate','signal','atoms','hybridization','carbon_type','heavy_atom'])]:
        # Templates remain separate until real assignments are supplied. Empty tables
        # must not be mistaken for a completed experimental comparison.
        with (target/(name+'.template.csv')).open('w',encoding='utf-8-sig',newline='') as f:
            csv.writer(f).writerow(columns)


if __name__ == '__main__':
    main()
