#!/usr/bin/env python3
"""Create a project from explicitly supplied candidate structures."""
import argparse
from pathlib import Path

from project_inputs import candidate_id
from project_render import initialize, write_table_templates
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


if __name__ == '__main__':
    main()
