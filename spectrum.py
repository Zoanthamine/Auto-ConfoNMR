"""Simulated 1H/13C NMR spectra from this workflow's own weighted results.

Pure Python: the SVG is written directly so the base runtime still needs only
numpy and openpyxl (matplotlib stays exclusive to the ECD module).

Model and its limits
--------------------
* delta = TMS(element) - sigma, i.e. the DP4+ "unscaled" convention of the
  calibration entry that this NMR branch already uses.  No fit to the supplied
  experimental shifts is applied, so the trace is a prediction, not a fit.
* 1H multiplets use first-order Bally–Rablen (u+1s) couplings above the J cutoff;
  CH2 geminal pairs are reserved for the separate DU4 analysis in V4.2,
  with binomial (Pascal) intensities.  Second-order AA'BB' patterns, chemical
  exchange and relaxation are not modelled.
* 13C peaks are singlets of equal intensity: NOE differences and 13C-1H
  long-range splittings are not modelled.
* Line shape is a pure Lorentzian with the configured FWHM; the intensity axis
  is in arbitrary units and every trace is normalised to its own maximum.
* An external ANMR/autohnmr ``anmr.dat`` can be handed in through
  ``anmr_files`` and is drawn beside our own trace of the same nucleus; the
  file is a sampled (ppm, intensity) spectrum, i.e. what ``anmr -plain`` writes
  and what nmrplot.py consumes, not a peak list.
"""
import csv
import json
import calibration_profiles
import math
import tempfile
import time
from pathlib import Path

from nmrflow import ROOT, require, gaussian_read, rms

SVG_WIDTH = 1240
SVG_HEIGHT = 430
SVG_HEIGHT_STACK = 150


class UnavailableCalibration(ValueError):
    """An optional branch cannot be drawn without classification inputs."""

LIMITATIONS = [
    'delta uses experimental linear fit when available; otherwise standalone linear scaling (spectrum_scaling.json / STS) or TMS fallback',
    '1H multiplets are first order with binomial intensities; second-order patterns are not modelled',
    '13C peaks are singlets of equal intensity; NOE and long-range C-H splitting are not modelled',
    'Lorentzian FWHM is the configured physical width; adaptive samples retain narrow peaks',
    'intensity axis is arbitrary and every trace is normalised to its own maximum',
    'an ANMR/autohnmr trace is plotted exactly as supplied; its level of theory is not verified here',
]
J_MODEL = 'Bally–Rablen (u+1s) for H–H; CH₂ geminal pairs are reserved for DU4 comparison.'


def branches(cfg):
    return {branch['method']: branch for branch in cfg['postprocessing']}


def reference(cfg, method):
    """TMS reference and calibration key of the NMR branch feeding the plot."""
    require(method in branches(cfg), 'Spectrum method is not a postprocessing branch: '+method)
    branch = branches(cfg)[method]
    parameters = calibration_profiles.parameters(cfg, ROOT)
    group = {'dp4':'dp4_classic','dp4plus':'dp4','sts':'sts'}[branch['kind']]
    params = parameters[group].get(branch['parameter_key'])
    require(params is not None, 'Unknown calibration key '+branch['parameter_key'])
    must = params.get('TMS') or (params.get('reference') or {}).get('TMS')
    require(isinstance(must, dict) and {'H','C'} <= set(must),
            'This calibration entry carries no C/H TMS reference; choose a branch that has one')
    return {'kind': branch['kind'], 'parameter_key': branch['parameter_key'],
            'TMS': {'H': float(must['H']), 'C': float(must['C'])}}


def weighted_shielding(cfg, output, method):
    """Weighted isotropic shielding per atom, with the same receipts as the NMR export."""
    from postprocess import verify_nmr_source
    shifts = {}
    for candidate in cfg['candidates']:
        cid = candidate['id']
        manifest = output/cid/'conformers.json'
        require(manifest.is_file(), 'Missing conformer manifest for '+cid+'; finish pending calculations')
        state = json.loads(manifest.read_text(encoding='utf-8'))
        chosen = [row for row in state['records'] if row['id'] in state['nmr_ids']]
        require(bool(chosen), 'No NMR conformer for '+cid)
        require(abs(sum(row['nmr_weight'] for row in chosen)-1) < 1e-8, 'Invalid NMR weights for '+cid)
        totals, identity = {}, None
        for row in chosen:
            log = (row.get('nmr') or {}).get(method)
            require(log, 'Missing NMR method '+method+' for '+cid+'/'+row['id']+'; finish pending calculations')
            verify_nmr_source(log, method)
            parsed = gaussian_read(Path(log), 'nmr')
            require(rms(parsed['geometry'], row['geometry']) < 1e-4, 'NMR geometry mismatch for '+cid)
            current = {atom: element for atom, (element, _) in parsed['shielding'].items()}
            if identity is None:
                identity = current
            require(current == identity, 'NMR atom set mismatch for '+cid)
            for atom, (element, value) in parsed['shielding'].items():
                totals[atom] = totals.get(atom, 0.0)+row['nmr_weight']*value
        shifts[cid] = {atom: (identity[atom], totals[atom]) for atom in totals}
    return shifts


def weighted_coupling(cfg, output):
    """Weighted, Bally-scaled J matrix per candidate; empty when the J stage is off."""
    from module_options import options
    if not options(cfg)['coupling']:
        return {}
    from coupling import BALLY_REFERENCE, graph_from_mol2, pair_key
    from nmrflow import digest, manifest_matches_config
    from postprocess import bonded_neighbors
    from protocol_options import coupling_mode
    factor = BALLY_REFERENCE['factor']
    matrices = {}
    for candidate in cfg['candidates']:
        cid = candidate['id']
        state = json.loads((output/cid/'conformers.json').read_text(encoding='utf-8'))
        require(manifest_matches_config(state, cfg),
                'J manifest/config mismatch for '+cid+'; finish pending calculations')
        chosen = [row for row in state['records'] if row['id'] in state['nmr_ids']]
        require(chosen and all(math.isfinite(row['nmr_weight']) and row['nmr_weight']>=0 for row in chosen)
                and abs(sum(row['nmr_weight'] for row in chosen)-1.)<1e-8,'Invalid J ensemble weights')
        geminal = set()
        geometry = chosen[0]['geometry']
        mol2 = output/cid/'sampling/molecule.mol2'
        graph = graph_from_mol2(mol2) if mol2.is_file() else bonded_neighbors(geometry)
        is_bally = coupling_mode(cfg) == 'bally_du4'
        from itertools import combinations
        for i, atom in enumerate(geometry, 1):
            if atom[0] == 'C':
                hydrogens = [j for j in graph.get(i, ()) if geometry[j-1][0] == 'H']
                if len(hydrogens) == 3 or (is_bally and len(hydrogens) == 2):
                    for h1, h2 in combinations(hydrogens, 2):
                        geminal.add(pair_key(h1, h2))
        matrix = {}
        for row in chosen:
            log = (row.get('coupling') or {}).get('coupling')
            require(log, 'Missing coupling output for '+cid+'/'+row['id'])
            log=Path(log)
            receipt=json.loads((log.parent/'receipt.json').read_text(encoding='utf-8'))
            require(receipt.get('stage')=='coupling' and receipt.get('output_sha256')==digest(log)
                    and receipt.get('input_sha256')==digest(log.with_suffix('.gjf')),
                    'J receipt/input/output hash mismatch')
            parsed = gaussian_read(Path(log), 'coupling')
            require(rms(parsed['geometry'], row['geometry']) < 1e-4, 'J geometry mismatch for '+cid)
            for pair, value in parsed['fc_hz'].items():
                if pair not in geminal:
                    matrix[pair] = matrix.get(pair, 0.0)+row['nmr_weight']*factor*value
        matrices[cid] = matrix
    return matrices


def multiplet(center_ppm, couplings_hz, field_mhz, cutoff_hz):
    """First-order multiplet as (ppm positions, relative intensities)."""
    require(field_mhz > 0, 'Field must be positive')
    lines = {0.0:1.0}
    for value in couplings_hz:
        if abs(value) < cutoff_hz:
            continue
        half = value/(2.0*field_mhz)
        next_lines = {}
        for position, weight in lines.items():
            for offset in (half,-half):
                key = round(position+offset,10)
                next_lines[key] = next_lines.get(key,0.0)+weight/2.0
        require(len(next_lines)<=32768, 'Too many distinct first-order lines; increase the J cutoff or use a spin simulator')
        lines = next_lines
    positions = sorted(lines)
    return [center_ppm+p for p in positions], [lines[p] for p in positions]


def lorentzian(grid, lines, fwhm_ppm):
    """Lorentzians on an adaptive ppm grid; each input intensity is its area weight."""
    import numpy as np
    half = fwhm_ppm/2.0
    require(len(grid)*len(lines)<=100000000, 'Spectrum exceeds the rendering budget; increase the J cutoff or use a spin simulator')
    xs = np.asarray(grid,dtype=float)
    values = np.zeros(len(xs),dtype=float)
    for center, intensity in lines:
        values += intensity*half/(math.pi*((xs-center)**2+half*half))
    return values.tolist()


def nucleus_field(field_mhz, nucleus):
    """The configuration gives the proton frequency of the spectrometer."""
    # IUPAC 2001/2008: Xi(13C, TMS in CDCl3) = 25.145020 percent.
    return field_mhz*0.25145020 if nucleus=='13C' else field_mhz


def spectrum_grid(lines, padding, step):
    low = min(position for position, _ in lines)-padding
    high = max(position for position, _ in lines)+padding
    count = max(2, int(math.ceil((high-low)/step))+1)
    return [low+index*(high-low)/(count-1) for index in range(count)], low, high


def _anmr_nucleus(name):
    """Guess the nucleus from the file name; ANMR data itself carries no label."""
    lowered = name.lower()
    carbon = ('13c', 'c13', 'carbon', 'c-13', '_c_')
    return '13C' if any(mark in lowered for mark in carbon) else '1H'


def read_anmr(path):
    """Read an ANMR / autohnmr ``anmr.dat`` trace: two columns, ppm and intensity.

    autohnmr runs ``anmr -plain`` and hands the resulting anmr.dat to
    nmrplot.py, whose reader takes exactly one (ppm, intensity) pair per line;
    the driver only trims near-baseline rows, so the file is a sampled
    spectrum, not a peak list.  Rows that are not two parseable numbers are
    skipped, which tolerates the banner some ANMR builds print.  The trace is
    returned with its own maximum set to 1 so it can share a plot with the
    traces this workflow simulates.
    """
    path = Path(path)
    require(path.is_file(), 'No ANMR trace at '+str(path))
    shifts, heights = [], []
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        fields = line.replace(',', ' ').replace(';', ' ').split()
        if len(fields) < 2:
            continue
        try:
            position, height = float(fields[0]), float(fields[1])
        except ValueError:
            continue
        if not (math.isfinite(position) and math.isfinite(height)):
            continue
        shifts.append(position)
        heights.append(height)
    require(len(shifts) >= 8, 'ANMR trace has fewer than 8 usable rows: '+str(path))
    order = sorted(range(len(shifts)), key=lambda index: shifts[index])
    shifts = [shifts[index] for index in order]
    heights = [heights[index] for index in order]
    peak = max(abs(value) for value in heights) or 1.0
    return {'path': str(path), 'ppm': shifts, 'intensity': [value/peak for value in heights]}


def peak_pick(trace, threshold=0.05, separation_ppm=0.0):
    """Local maxima of a sampled trace, as (ppm, relative intensity), tallest first."""
    require(0.0 < threshold <= 1.0, 'ANMR peak threshold must be inside (0, 1]')
    require(math.isfinite(separation_ppm) and separation_ppm >= 0.0, 'ANMR peak separation must be >= 0')
    shifts, heights = trace['ppm'], trace['intensity']
    found = [(shifts[index], heights[index]) for index in range(1, len(heights)-1)
             if heights[index] >= heights[index-1] and heights[index] >= heights[index+1]
             and heights[index] >= threshold]
    found.sort(key=lambda item: -item[1])
    kept = []
    for position, height in found:
        if all(abs(position-other) >= separation_ppm for other, _ in kept):
            kept.append((position, height))
    return kept


def _polyline(xs, ys, left, top, width, height, xmax, xmin, ymax):
    points = []
    for x, y in zip(xs, ys):
        px = left+(xmax-x)/(xmax-xmin)*width
        py = top+height-(y/ymax*height if ymax else 0.0)
        points.append('{:.2f},{:.2f}'.format(px, py))
    return ' '.join(points)


def render(path, nucleus, traces, xmin, xmax, field_mhz, title):
    """Write one SVG; traces are (label, xs, ys, colour, offset) tuples."""
    require(bool(traces), 'Nothing to plot')
    # Height follows the largest baseline offset, not the number of traces: an
    # overlay (every offset 0) needs one canvas, a stacked comparison needs room
    # for each offset, and the old count-based height wasted space on overlays.
    top_offset = max(offset for _, _, _, _, offset in traces)
    height = SVG_HEIGHT+int(round(SVG_HEIGHT_STACK/1.15*top_offset)) if top_offset else SVG_HEIGHT
    left, right, top, bottom = 78, 28, 42, 52
    width = SVG_WIDTH-left-right
    plot_height = height-top-bottom
    ymax = max(max(ys)+offset for _, _, ys, _, offset in traces) or 1.0
    ymax *= 1.05
    span = max(xmax-xmin, 1e-9)
    if nucleus == '1H':
        major_step = 1.0 if span > 6.5 else 0.5
        minor_step = major_step/5.0
    else:
        major_step = 10.0 if span <= 80.0 else 20.0
        minor_step = major_step/4.0
    ticks = []
    start = math.floor(xmin/major_step)*major_step
    while start <= xmax+1e-9:
        if start >= xmin-1e-9:
            ticks.append(round(start, 6))
        start += major_step
    minor_ticks = []
    m_start = math.floor(xmin/minor_step)*minor_step
    while m_start <= xmax+1e-9:
        if m_start >= xmin-1e-9 and all(abs(m_start-t) > minor_step*0.1 for t in ticks):
            minor_ticks.append(round(m_start, 6))
        m_start += minor_step
    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<svg xmlns="http://www.w3.org/2000/svg" width="{}" height="{}" viewBox="0 0 {} {}">'.format(
                 SVG_WIDTH, height, SVG_WIDTH, height),
             '<rect width="100%" height="100%" fill="#ffffff"/>',
             '<text x="{}" y="24" font-family="Arial" font-size="17" fill="#111111">{}</text>'.format(
                 left, _escape(title))]
    parts.append('<rect x="{}" y="{}" width="{}" height="{}" fill="none" stroke="#333333" stroke-width="1.2"/>'.format(
        left, top, width, plot_height))
    for tick in minor_ticks:
        px = left+(xmax-tick)/(xmax-xmin)*width
        parts.append('<line class="x-tick-minor" x1="{:.2f}" y1="{}" x2="{:.2f}" y2="{:.1f}" '
                     'stroke="#64748b" stroke-width="0.8"/>'.format(
                         px, top+plot_height, px, top+plot_height+3.5))
    for tick in ticks:
        px = left+(xmax-tick)/(xmax-xmin)*width
        parts.append('<line x1="{:.2f}" y1="{}" x2="{:.2f}" y2="{}" stroke="#e2e8f0" stroke-width="0.8"/>'.format(
            px, top, px, top+plot_height))
        parts.append('<line class="x-tick-major" x1="{:.2f}" y1="{}" x2="{:.2f}" y2="{:.1f}" '
                     'stroke="#333333" stroke-width="1.1"/>'.format(
                         px, top+plot_height, px, top+plot_height+6.0))
        parts.append('<text x="{:.2f}" y="{}" font-family="Arial" font-size="12" fill="#333333" '
                     'text-anchor="middle">{}</text>'.format(px, top+plot_height+22, _number(tick)))
    # Y-axis scale marks and subtle horizontal guides
    y_marks = []
    if top_offset == 0:
        for val in (0.0, 0.5, 1.0):
            if val <= ymax+1e-9:
                y_marks.append((val, _number(val), val > 0.0))
    else:
        for offset in sorted({round(o, 6) for _, _, _, _, o in traces}):
            y_marks.append((offset, '0', False))
        top_peak = top_offset+1.0
        if top_peak <= ymax+1e-9:
            y_marks.append((top_peak, '1', True))
    for yval, ylabel, draw_grid in y_marks:
        py = top+plot_height-(yval/ymax*plot_height if ymax else 0.0)
        if draw_grid:
            parts.append('<line x1="{}" y1="{:.2f}" x2="{}" y2="{:.2f}" stroke="#eef2f6" stroke-width="0.8"/>'.format(
                left, py, left+width, py))
        parts.append('<line class="y-tick" x1="{:.1f}" y1="{:.2f}" x2="{}" y2="{:.2f}" '
                     'stroke="#333333" stroke-width="1.0"/>'.format(left-5.0, py, left, py))
        parts.append('<text x="{}" y="{:.2f}" font-family="Arial" font-size="11" fill="#475569" '
                     'text-anchor="end">{}</text>'.format(left-8, py+4.0, ylabel))
    for label, xs, ys, colour, offset in traces:
        points = _polyline(xs, [y+offset for y in ys], left, top, width, plot_height, xmax, xmin, ymax)
        parts.append('<polyline points="{}" fill="none" stroke="{}" stroke-width="1.6" '
                     'stroke-linejoin="round"/>'.format(points, colour))
    # Legend lives inside the frame, above every trace, so it never sits on a baseline.
    for index, (label, _, _, colour, _) in enumerate(traces):
        y = top+18+index*17
        parts.append('<rect x="{}" y="{}" width="12" height="3" fill="{}"/>'.format(left+12, y-4, colour))
        parts.append('<text x="{}" y="{}" font-family="Arial" font-size="13" fill="{}">{}</text>'.format(
            left+30, y, colour, _escape(label)))
    parts.append('<text x="{}" y="{}" font-family="Arial" font-size="14" fill="#111111" '
                 'text-anchor="middle">&#948; / ppm ({} MHz)</text>'.format(
                     left+width/2, height-12, _number(nucleus_field(field_mhz,nucleus))))
    parts.append('<text x="18" y="{}" font-family="Arial" font-size="14" fill="#111111" '
                 'transform="rotate(-90 18 {})">intensity (a.u.)</text>'.format(
                     top+plot_height/2, top+plot_height/2))
    parts.append('</svg>')
    Path(path).write_text('\n'.join(parts)+'\n', encoding='utf-8')


def _escape(text):
    return (str(text).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))


def _number(value):
    text = '{:.2f}'.format(value)
    return text.rstrip('0').rstrip('.') if '.' in text else text


def experimental_lines(cfg, config_dir, candidate_id, nucleus, *, evidence=None):
    """First-order experimental multiplet positions when the tables are present."""
    def read_table(path):
        with Path(path).open(encoding='utf-8-sig', newline='') as handle:
            return list(csv.DictReader(handle))
    experiment, assignment = Path(config_dir)/cfg['experiment'], Path(config_dir)/cfg['assignments']
    if not (experiment.is_file() and assignment.is_file()):
        return []
    element = {'1H':'H','13C':'C'}[nucleus]
    signals = [row for row in read_table(experiment) if row['nucleus'] in (nucleus,element)]
    if not signals:
        return []
    from module_options import experimental_evidence
    from protocol_options import coupling_mode
    j_files = experimental_evidence(cfg, config_dir, 'j', evidence)['files']
    measured, partners = {}, {}
    atom_signals = {}
    for row in read_table(assignment):
        if row['candidate']==candidate_id:
            for atom in row['atoms'].split(';'):
                atom_signals[int(atom)] = row['signal']
    if j_files and nucleus == '1H':
        measured = {row['signal']: row for row in read_table(j_files['j_experiment'])}
        for row in read_table(j_files['j_assignments']):
            if row['candidate'] != candidate_id:
                continue
            if row['signal'] not in measured:
                continue
            observed = measured[row['signal']]
            if coupling_mode(cfg) == 'bally_du4' and (observed.get('bond_count') == '2'
                                                       or row.get('du4_class', '').strip()):
                continue
            value = float(observed['j_hz'])
            left = {int(a) for a in row['atoms_a'].split(';')}
            right = {int(a) for a in row['atoms_b'].split(';')}
            for source, other in ((left,right),(right,left)):
                labels = {atom_signals[a] for a in source if a in atom_signals}
                for label in labels:
                    if any(atom_signals.get(a)==label for a in other):
                        continue
                    partners.setdefault(label,[]).extend([value]*len(other))
    lines = []
    for signal in signals:
        couplings = []
        if nucleus == '1H':
            couplings = partners.get(signal['signal'],[])
        lines.append((float(signal['ppm']), couplings))
    return lines


def drawn_width(span, fwhm_hz, field_mhz):
    """Physical linewidth, independent of the plot span and pixel count."""
    return fwhm_hz/field_mhz


def _trace(builders, field_mhz, cutoff, fwhm, nucleus):
    lines = []
    for center, couplings in builders:
        positions, intensities = multiplet(center, couplings, field_mhz, cutoff)
        lines.extend(zip(positions, intensities))
    require(bool(lines), 'No peak to draw')
    padding = 0.25 if nucleus == '1H' else 6.0
    span = max(position for position, _ in lines)-min(position for position, _ in lines)+2*padding
    width_ppm = drawn_width(span, fwhm, nucleus_field(field_mhz,nucleus))
    step = max(width_ppm/8.0, span/20000.0)
    grid, low, high = spectrum_grid(lines, padding, step)
    samples = set(grid)
    for center, _ in lines:
        for offset in (0,0.125,-0.125,0.25,-0.25,0.5,-0.5,1,-1,2,-2,4,-4):
            point = center+offset*width_ppm
            if low<=point<=high:
                samples.add(point)
    require(len(samples)<=250000, 'Too many spectrum samples; increase the J cutoff or use a spin simulator')
    grid = sorted(samples)
    if len(grid) * len(lines) > 100000000:
        max_grid = max(500, 100000000 // max(1, len(lines)))
        if len(grid) > max_grid:
            step_idx = (len(grid) - 1) / (max_grid - 1)
            grid = [grid[int(round(i * step_idx))] for i in range(max_grid)]
    values = lorentzian(grid, lines, width_ppm)
    peak = max(values) or 1.0
    return grid, [value/peak for value in values], low, high, lines


def _safe_stem(text):
    cleaned = ''.join(char if char.isalnum() or char in '-_.' else '_' for char in text)
    return cleaned or 'anmr'


def _external_traces(cfg, config_dir, pending, peaks, simulated, field_mhz):
    """Plot ANMR/autohnmr traces handed to us, beside this workflow's own trace.

    anmr.dat is whatever ``anmr -plain`` wrote, so its level of theory is the
    caller's business, not ours; we only normalise it and, when we have a trace
    of the same nucleus, draw both so the two predictions can be compared.  The
    measured shifts are not used here, so the overlay stays a prediction-vs-
    prediction comparison.
    """
    from module_options import analysis
    settings = analysis(cfg)
    entries = settings.get('anmr_files') or []
    if isinstance(entries, str):
        entries = [item.strip() for item in entries.split(',') if item.strip()]
    threshold = settings.get('anmr_peak_threshold', 0.05)
    separation = settings.get('anmr_peak_separation_ppm', 0.0)
    detail = []
    for entry in entries:
        record = entry if isinstance(entry, dict) else {'path': entry}
        path = Path(record['path'])
        if not path.is_absolute():
            path = Path(config_dir)/path
        trace = read_anmr(path)
        nucleus = record.get('nucleus') or _anmr_nucleus(path.name)
        require(nucleus in ('1H', '13C'), 'ANMR nucleus must be 1H or 13C')
        found = peak_pick(trace, threshold, separation)
        label = record.get('label') or path.stem
        low, high = min(trace['ppm']), max(trace['ppm'])
        traces = [(label+' (ANMR)', trace['ppm'], trace['intensity'], '#111111', 0.0)]
        overlay = ''
        if nucleus in simulated:
            cid, grid, values, low_simulated, high_simulated, method = simulated[nucleus]
            low, high = min(low, low_simulated), max(high, high_simulated)
            traces.append((cid+' / '+method+' (this workflow)', grid, values, '#1f5fa8', 0.0))
            overlay = cid+' / '+method
        target = pending/(_safe_stem(path.stem)+'_anmr.svg')
        render(target, nucleus, traces, low, high, field_mhz,
               '{} {} ANMR trace vs this workflow simulated spectrum'.format(label, nucleus))
        for position, height in found:
            peaks.append({'candidate': '', 'method': '', 'nucleus': nucleus, 'atom': '',
                          'delta_ppm': round(position, 4), 'source': 'anmr_peak',
                          'note': '{}|{:.3f}'.format(path.name, height)})
        from nmrflow import digest
        detail.append({'file': str(path), 'sha256':digest(path), 'nucleus': nucleus, 'points': len(trace['ppm']),
                       'peaks': len(found), 'overlaid_with': overlay, 'image': target.name})
    return detail


def selected_methods(cfg, value):
    """Branches to plot: 'all', one method id, or a comma separated subset."""
    from module_options import spectrum_methods
    return spectrum_methods(value, cfg['methods'])


def _carbon_types(cfg, config_dir):
    """Carbon classes from the assignments table, keyed by (candidate, atom)."""
    from postprocess import table
    path = Path(config_dir)/cfg['assignments']
    if not path.is_file():
        return None
    kinds = {}
    for row in table(path):
        for item in str(row['atoms']).split(';'):
            item = item.strip()
            if item:
                kinds[(row['candidate'], int(item))] = (row['carbon_type'],
                                                        (row.get('heavy_atom') or 'None'))
    return kinds


def _load_literature_scaling():
    """Load optional standalone linear scaling factors for experiment-free spectra."""
    path = ROOT / 'spectrum_scaling.json'
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        methods = data.get('methods')
        return methods if isinstance(methods, dict) else {}
    except (OSError, ValueError):
        return {}


def _apply_literature_scaling(entry, sigma, element):
    """Apply delta = (intercept - sigma) / divisor if configured."""
    params = (entry or {}).get(element)
    if not isinstance(params, dict):
        return None
    intercept = params.get('intercept')
    divisor = params.get('divisor')
    if (isinstance(intercept, (int, float)) and isinstance(divisor, (int, float))
            and math.isfinite(intercept) and math.isfinite(divisor) and divisor != 0):
        return (float(intercept) - sigma) / float(divisor)
    return None


def _load_descriptive_fits(output, final):
    """Load per-(method, candidate, element) linear regression fits if exported."""
    for candidate_path in (final.parent.parent / 'comparison_results.json',
                           Path(output) / 'exports' / 'comparison_results.json'):
        if candidate_path.is_file():
            try:
                data = json.loads(candidate_path.read_text(encoding='utf-8-sig'))
                fits = data.get('descriptive_fits')
                if isinstance(fits, dict):
                    return fits
            except (OSError, ValueError):
                continue
    return {}


def _delta_table(cfg, output, method, carbon_types=None, fits=None, literature_scaling=None):
    """Shifts per atom for one branch, plus its reference label and nuclei.

    DP4+/DP4 branches carry a TMS reference for both nuclei, so delta is the
    plain difference.  The STS branch is a 13C-only segmented calibration: it
    needs a carbon class per atom (taken from the assignments table, the same
    source the STS comparison uses) and defines no 1H shift at all.
    """
    branch = branches(cfg)[method]
    shifts = weighted_shielding(cfg, output, method)
    method_fits = (fits or {}).get(method) or {}
    lit_entry = (literature_scaling or {}).get(method) or {}
    if branch['kind'] == 'sts':
        parameters = calibration_profiles.parameters(cfg, ROOT)
        params = parameters['sts'][branch['parameter_key']]
        if not carbon_types:
            raise UnavailableCalibration('The STS branch '+method+' needs an assignments table to classify carbons')
        table_out = {}
        skipped_carbons = []
        for cid, atoms in shifts.items():
            entry = {}
            for atom, (element, sigma) in atoms.items():
                if element != 'C':
                    continue
                key = (cid, int(atom))
                if key not in carbon_types:
                    skipped_carbons.append('{}:C{}'.format(cid, atom))
                    continue
                kind, heavy = carbon_types[key]
                require(kind in params['scale'], 'Unknown STS carbon type '+kind)
                value = sigma
                if heavy != 'None':
                    pair = kind+'|'+heavy
                    require(pair in params['heavy'], 'Unsupported STS heavy-atom correction '+pair)
                    first, second = params['heavy'][pair]
                    value = first*value+second
                first, second = params['scale'][kind]
                fit = (method_fits.get(cid) or {}).get('C') or {}
                if isinstance(fit.get('slope'), (int, float)) and isinstance(fit.get('intercept'), (int, float)):
                    entry[atom] = ('C', float(fit['slope']) * sigma + float(fit['intercept']))
                else:
                    entry[atom] = ('C', first*value+second)
            table_out[cid] = entry
        if not any(table_out.values()):
            raise UnavailableCalibration('The STS branch '+method+' has no classified carbons in the assignments table')
        if skipped_carbons:
            print('Spectra STS warning: omitted unassigned carbons from plot: ' + ', '.join(skipped_carbons), flush=True)
        return table_out, 'STS '+branch['parameter_key'], ('13C',)
    ref = reference(cfg, method)
    # Gaussian reports every element; this exporter only draws 1H and 13C.
    # Keep heteroatom shieldings in the source data, without inventing references.
    table_out = {}
    for cid, atoms in shifts.items():
        cand_fits = method_fits.get(cid) or {}
        entry = {}
        for atom, (element, sigma) in atoms.items():
            if element not in ('H', 'C'):
                continue
            fit = cand_fits.get(element) or {}
            if isinstance(fit.get('slope'), (int, float)) and isinstance(fit.get('intercept'), (int, float)):
                entry[atom] = (element, float(fit['slope']) * sigma + float(fit['intercept']))
            else:
                scaled = _apply_literature_scaling(lit_entry, sigma, element)
                entry[atom] = (element, scaled if scaled is not None else ref['TMS'][element] - sigma)
        table_out[cid] = entry
    return table_out, ref['parameter_key'], ('1H', '13C')


def proton_builders(atoms, matrix, assigned_groups=()):
    """Average declared equivalent protons; never split a group by its own J."""
    from coupling import pair_key
    hydrogens = {i for i,(element,_) in atoms.items() if element=='H'}
    groups, used = [], set()
    for declared in assigned_groups:
        group = set(declared)
        if not group & hydrogens:
            continue
        require(group<=hydrogens and not group & used, 'Invalid/overlapping equivalent proton group')
        groups.append(sorted(group));used.update(group)
    # Only automatically merge exactly coincident, magnetically equivalent atoms.
    for atom in sorted(hydrogens-used):
        for group in groups:
            if any(member in used for member in group):
                continue
            if all(abs(atoms[atom][1]-atoms[member][1])<=1e-8
                   and all(abs(matrix.get(pair_key(atom,k),0)-matrix.get(pair_key(member,k),0))<=1e-8
                           for k in hydrogens-{atom,member}) for member in group):
                group.append(atom)
                break
        else:
            groups.append([atom])
    builders, warnings = [], []
    centers = [sum(atoms[i][1] for i in group)/len(group) for group in groups]
    for index, group in enumerate(groups):
        couplings = []
        for other_index, other in enumerate(groups):
            if index==other_index:
                continue
            values = [matrix[pair_key(a,b)] for a in group for b in other if pair_key(a,b) in matrix]
            if not values:
                continue
            require(len(values)==len(group)*len(other), 'Incomplete H-H coupling matrix')
            value = sum(values)/len(values)
            couplings.extend([value]*len(other))
            if index<other_index and abs(value)>0:
                warnings.append((centers[index],centers[other_index],value))
        builders.extend([(centers[index],couplings)]*len(group))
    return builders, warnings


def assigned_proton_groups(cfg, config_dir, cid):
    from postprocess import table
    path = Path(config_dir)/cfg['assignments']
    if not path.is_file():
        return []
    return [[int(a) for a in row['atoms'].split(';')]
            for row in table(path) if row['candidate']==cid]


def export_all(cfg, output, config_dir, destination=None, *, evidence=None):
    """Write one simulated 1H/13C set per NMR branch under module_exports/spectra.

    Every enabled branch that can be drawn gets its own figure, so the same
    molecule can be looked at level by level.  A branch is skipped only when its
    calibration cannot define the shift (the STS branch needs carbon classes for
    13C and defines no 1H at all); skips are named in the protocol and on stdout.
    """
    from module_options import analysis, experimental_evidence, options
    from postprocess import table, write_csv
    from protocol_options import coupling_mode
    if not options(cfg)['spectra']:
        return
    output, config_dir = Path(output), Path(config_dir)
    evidence = experimental_evidence(cfg, config_dir, 'j', evidence)
    j_path = evidence['files'].get('j_experiment')
    if j_path is not None and not table(j_path):
        evidence = {'status': 'theory_only', 'files': {}}
    unpaired = evidence['status'] == 'unpaired_for_sample'
    theory_trace_only = unpaired and options(cfg)['coupling']
    j_model = J_MODEL if coupling_mode(cfg) == 'bally_du4' else 'Bally-scaled legacy H–H couplings.'
    settings = analysis(cfg)
    wanted = selected_methods(cfg, settings['spectrum_method'])
    explicit = str(settings['spectrum_method']).strip().lower() != 'all'
    field_mhz = settings['spectrum_field_mhz']
    cutoff = settings['spectrum_j_cutoff_hz']
    fwhm = settings['spectrum_linewidth_hz']
    matrices = weighted_coupling(cfg, output)
    carbon_types = _carbon_types(cfg, config_dir)
    final = Path(destination) if destination is not None else output/'module_exports/spectra'
    descriptive_fits = _load_descriptive_fits(output, final)
    literature_scaling = _load_literature_scaling()
    parent = final.parent
    parent.mkdir(parents=True,exist_ok=True)
    pending = Path(tempfile.mkdtemp(prefix='.spectra_pending_', dir=str(parent)))
    peaks, traces_meta, drawn, skipped, simulated, warnings = [], [], [], [], {}, []
    colours = ['#1f5fa8', '#b03a2e', '#117a65', '#7d3c98', '#b9770e', '#4d5656']
    exp_data = {}
    # An explicitly unpaired multi-sample bundle must not borrow shared traces.
    # A standalone shift file is usable without any J experiment.
    batch_unpaired = theory_trace_only and evidence.get('origin') in ('sample', 'shared')
    for nucleus in (() if batch_unpaired else ('1H', '13C')):
        measured = []
        for candidate in cfg['candidates'][:1]:
            for center, couplings in experimental_lines(cfg, config_dir, candidate['id'], nucleus, evidence=evidence):
                measured.append((center, couplings))
        if measured:
            exp_data[nucleus] = _trace(measured, field_mhz, cutoff, fwhm, nucleus)
    for method in wanted:
        try:
            deltas, label, nuclei = _delta_table(
                cfg, output, method, carbon_types, fits=descriptive_fits, literature_scaling=literature_scaling)
        except UnavailableCalibration as problem:
            if explicit:
                raise
            skipped.append({'method': method, 'reason': str(problem)})
            print('Skipping spectra for branch '+method+': '+str(problem))
            continue
        widths = {}
        for nucleus in nuclei:
            wanted_element = 'H' if nucleus == '1H' else 'C'
            require(any(element == wanted_element for atoms in deltas.values() for element, _ in atoms.values()),
                    'No '+nucleus+' atom to plot for branch '+method)
            has_exp = nucleus in exp_data
            if has_exp:
                exp_grid, exp_values, exp_low, exp_high, _ = exp_data[nucleus]
                stacked = [('experimental (first order)', exp_grid, exp_values, '#111111', 0.0)]
                positions = [(exp_low, exp_high)]
            else:
                stacked, positions = [], []
            for index, candidate in enumerate(cfg['candidates']):
                cid = candidate['id']
                atoms = deltas[cid]
                matrix = matrices.get(cid, {})
                builders = []
                if wanted_element=='H':
                    builders, pairs = proton_builders(atoms,matrix,assigned_proton_groups(cfg,config_dir,cid))
                    strong = [pair for pair in pairs if abs(pair[2])>=cutoff and abs(pair[0]-pair[1])*field_mhz/abs(pair[2])<10]
                    if strong:
                        warnings.append({'candidate':cid,'method':method,'kind':'strong_coupling_possible',
                                         'pairs_delta_delta_J':strong,'note':'First-order trace may be inaccurate (delta_nu/|J| < 10).'})
                for atom in sorted(atoms):
                    element, delta = atoms[atom]
                    if element != wanted_element:
                        continue
                    if element == 'C':
                        builders.append((delta, []))
                    peaks.append({'candidate': cid, 'method': method, 'nucleus': nucleus,
                                  'atom': atom, 'delta_ppm': round(delta, 4),
                                  'source': 'computed', 'note': label})
                grid, values, low, high, lines = _trace(builders, field_mhz, cutoff, fwhm, nucleus)
                if nucleus not in simulated:
                    simulated[nucleus] = (cid, grid, values, low, high, method)
                for position, intensity in lines:
                    peaks.append({'candidate': cid, 'method': method, 'nucleus': nucleus,
                                  'atom': '', 'delta_ppm': round(position, 4),
                                  'source': 'computed_line', 'note': label})
                image = '{}_{}_{}_simulated.svg'.format(cid, method, nucleus)
                render(pending/image, nucleus,
                       [(cid, grid, values, colours[index % len(colours)], 0.0)],
                       low, high, field_mhz,
                       '{} simulated {} NMR (branch {} / {}){}'.format(cid, nucleus, method, label,
                           (' ['+(j_model if matrices else 'shift-only; J disabled')+']') if nucleus=='1H' else ''))
                offset = (index + 1) * 1.15 if has_exp else index * 1.15
                stacked.append((cid, grid, values, colours[index % len(colours)], offset))
                traces_meta.append({'candidate': cid, 'nucleus': nucleus, 'method': method,
                                    'reference': label, 'image': image})
                positions.append((low, high))
            low = min(item[0] for item in positions)
            high = max(item[1] for item in positions)
            comparison = '{}_{}_comparison.svg'.format(method, nucleus)
            title_prefix = 'Simulated {} NMR comparison vs experiment'.format(nucleus) if has_exp else 'Simulated {} NMR comparison'.format(nucleus)
            render(pending/comparison, nucleus, stacked, low, high, field_mhz,
                   '{} (branch {} / {})'.format(title_prefix, method, label))
            widths[nucleus] = drawn_width(high-low, fwhm, nucleus_field(field_mhz,nucleus))
            drawn.append({'method': method, 'reference': label, 'nucleus': nucleus,
                          'drawn_width_ppm': widths[nucleus], 'comparison': comparison})
    require(bool(drawn), 'No spectrum could be drawn for the selected branches')
    experimental = []
    for nucleus, (grid, values, low, high, lines) in exp_data.items():
        image = '{}_experimental.svg'.format(nucleus)
        render(pending/image, nucleus,
               [('experimental (first order)', grid, values, '#111111', 0.0)], low, high, field_mhz,
               'Measured {} shifts as first-order multiplets ({} MHz)'.format(nucleus, field_mhz))
        for position, _ in lines:
            peaks.append({'candidate': '', 'method': '', 'nucleus': nucleus, 'atom': '',
                          'delta_ppm': round(position, 4), 'source': 'experimental_line', 'note': ''})
        experimental.append({'nucleus': nucleus, 'image': image})
    external = [] if theory_trace_only else _external_traces(cfg, config_dir, pending, peaks, simulated, field_mhz)
    write_csv(pending/'spectrum_peaks.csv', list(peaks[0]), peaks)
    metadata = {'protocol': 'simulated_spectra', 'calibration': cfg.get('calibration', 'official'), 'field_mhz': field_mhz,
                'status': 'unpaired_for_sample' if unpaired else 'spectra_exports_complete',
                'j_experiment_status': evidence['status'], 'j_model': j_model,
                'nmr_solvent_01_03':cfg.get('solvent','chloroform'),'method04_solvent':'gas phase',
                'linewidth_fwhm_hz': fwhm, 'j_cutoff_hz': cutoff,
                'drawn': drawn, 'skipped': skipped, 'experimental': experimental,
                'warnings':warnings,
                'coupling_module': bool(matrices),
                'external_anmr': external,
                'limitations': list(LIMITATIONS),
                'traces': traces_meta}
    with (pending/'spectrum_protocol.json').open('w', encoding='utf-8') as handle:
        json.dump(metadata, handle, indent=2, ensure_ascii=False)
    if final.exists():
        final.rename(parent/(final.name+'_previous_'+time.strftime('%Y%m%d_%H%M%S')+'_'+pending.name[-6:]))
    from project_views import publish_directory
    publish_directory(pending, final)
    print('Simulated spectra written: '+str(final))

