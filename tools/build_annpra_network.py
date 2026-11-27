"""Turn the published ANN-PRA calculator workbooks into network files.

ANN-PRA (Sarotti, Org. Biomol. Chem. 2013, 11, 4847) never shipped its weights
as a table in the ESI; they are distributed as Excel calculators inside
chemicalchange/EasyCalcNMR_for_OrgSynLab (ANN_PRA_13/tool/ANN_PRA_13_calculator.xls
and ANN_PRA_15/tool/ANN_PRA_15_calculator.xlsm).  This script reads a decoded
dump of those workbooks and writes the network JSON this workflow consumes, so
the numbers can be traced back to a specific sheet instead of being retyped.

Usage::

    python tools/build_annpra_network.py decoded.json resources/

`decoded.json` is the per-sheet dump (see --help)::

    {"ANN-HF-18": {"reference_shifts": {"AL2": ..., "AL3": ..., "AL4": ...},
                   "descriptor_labels": [18 names],
                   "descriptor_min": [18], "descriptor_max": [18],
                   "b1": [20], "b2": [2],
                   "W1": [[18 ...] x 20], "W2": [[20 ...] x 2]}}

Every number is written as text in the dump, so nothing is lost to binary
rounding; the sheet name is kept in the output so a reader can open the
workbook and check any single weight.
"""
import argparse
import json
from pathlib import Path

SOURCE = ('https://doi.org/10.1039/c3ob40843d (ESI calculator, '
          'chemicalchange/EasyCalcNMR_for_OrgSynLab ANN_PRA_13/tool/'
          'ANN_PRA_13_calculator.xls)')

# The dumps name the columns AL2/AL3/AL4; the calculator's own layout is
# documented in the sheet: AL2 = TMS shielding, AL3 = benzene (sp2) shielding,
# AL4 = methanol (sp3) shielding at the geometry level of that sheet.
REFERENCES = {'AL2': 'TMS', 'AL3': 'sp2', 'AL4': 'sp3'}
DELTA_REFERENCE = {'delta_benzene_C': 128.37, 'delta_methanol_C': 50.41}

STATISTIC_NAMES = ['MAE', 's', 'MaxErr', 'R2', 'm', 'b', 'CMAE', 'Cs', 'CMaxErr']
STANDARD_SUFFIX = ['_MSTD', '_TMS']


def descriptor_names(geometry):
    """The 18 inputs in the calculator's own order: nine MSTD, then nine TMS."""
    return [name+suffix for suffix in STANDARD_SUFFIX for name in STATISTIC_NAMES]


def convert(sheet, geometry):
    numbers = lambda values: [float(value) for value in values]
    labels = list(sheet['descriptor_labels'])
    expected = ['MAE', 's', 'MaxErr', 'R2', 'm', 'b', 'CMAE', 'Cs', 'CMaxErr']*2
    if labels != expected:
        raise SystemExit('Unexpected descriptor labels in '+geometry+': '+repr(labels))
    weights1, weights2 = numbers(sheet['b1']), numbers(sheet['b2'])
    first = [[float(value) for value in row] for row in sheet['W1']]
    second = [[float(value) for value in row] for row in sheet['W2']]
    if len(first) != len(weights1) or any(len(row) != 18 for row in first):
        raise SystemExit('W1 is not 20x18 in '+geometry)
    if len(second) != len(weights2) or any(len(row) != 20 for row in second):
        raise SystemExit('W2 is not 2x20 in '+geometry)
    references = {REFERENCES[key]: float(sheet['reference_shifts'][key])
                  for key in REFERENCES}
    references.update(DELTA_REFERENCE)
    return {
        'format': 'annpra_network',
        'version': 1,
        'source': SOURCE+' sheet '+sheet['sheet']+' ('+geometry+' geometry)',
        'geometry_level': geometry,
        'input': {'kind': 'annpra_descriptors', 'names': descriptor_names(geometry)},
        'references': references,
        'normalization': {'min': numbers(sheet['descriptor_min']),
                          'max': numbers(sheet['descriptor_max'])},
        'hidden': [{'weights': first, 'bias': weights1, 'activation': 'tanh'}],
        'output': {'weights': second, 'bias': weights2, 'activation': 'tanh'},
        'classes': ['correct', 'incorrect'],
        'output_mapping': 'p = (tanh(z)+1)/2 per output node; the larger value wins. '
                          'The two nodes are independent, not a softmax.',
        'limitations': [
            'the reference shieldings (TMS/benzene/methanol) belong to the geometry '
            'level of this sheet; they are reused as published even when the geometry '
            'comes from another level, so the descriptors carry that offset',
            'nine statistics are computed twice (MSTD then TMS); both halves are needed',
            'the corrected statistics use the descriptor set own regression, not a fit '
            'to the measured shifts of any particular molecule',
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dump', type=Path, help='decoded calculator dump (JSON)')
    parser.add_argument('output', type=Path, help='directory for the network files')
    parser.add_argument('--map', default='ANN-MM-18=mm,ANN-AM1-18=am1,ANN-HF-18=hf',
                        help='sheet=geometry pairs, comma separated')
    parser.add_argument('--prefix', default='annpra_13')
    arguments = parser.parse_args()
    dump = json.loads(arguments.dump.read_text(encoding='utf-8'))
    arguments.output.mkdir(parents=True, exist_ok=True)
    for pair in arguments.map.split(','):
        sheet_name, geometry = pair.split('=')
        sheet = dict(dump[sheet_name])
        sheet['sheet'] = sheet_name
        network = convert(sheet, geometry)
        target = arguments.output/(arguments.prefix+'_'+geometry+'_18.json')
        target.write_text(json.dumps(network, indent=1)+'\n', encoding='utf-8')
        print('wrote', target, 'hidden', len(network['hidden'][0]['bias']))


if __name__ == '__main__':
    main()
