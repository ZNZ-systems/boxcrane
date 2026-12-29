#!/usr/bin/env python3
"""Sums up results/gitpnpm-*.json: the medians of each MicroVM, and what its CPUs and disk did meanwhile."""
import json, pathlib, re, statistics as st

for f in sorted((pathlib.Path(__file__).parent / 'results').glob('gitpnpm-*.json')):
    d = json.loads(f.read_text()); about = d['summary']['about']
    runs = [(float(a), float(b)) for a, b in re.findall(r'Clean \(s\): ([\d.]+)\s+Install \(s\): ([\d.]+)', d['rows']['log'])]
    whole = [a + b for a, b in runs]
    cpu, disk, wait, mbs, looks = [], [], [], [], []
    for l in d['rows']['load']:
        p = l.split('\n')
        if len(p) < 4 or not p[3].startswith('Clean'): continue
        c, k = [int(x) for x in p[1].split()[1:9]], p[2].split()
        looks.append((float(p[0].split()[0]), sum(c) - c[3] - c[4], c[4], int(k[12]), (int(k[5]) + int(k[9])) * 512))
    if len(looks) > 1:
        a, b = looks[0], looks[-1]; s = b[0] - a[0]
        used = f'busy CPUs {(b[1] - a[1]) / 100 / s:4.1f}  waiting for the disk {(b[2] - a[2]) / 100 / s:4.1f}  disk in use {(b[3] - a[3]) / 10 / s:3.0f}%  {(b[4] - a[4]) / 1e6 / s:4.0f} MB/s'
    else: used = ''
    print(f'{f.stem:<26} {len(runs)} runs  exit {d["summary"]["exit"]}  clean {st.median(a for a, _ in runs):5.2f}  install {st.median(b for _, b in runs):5.2f}  cycle {st.median(whole):5.2f} s ({min(whole):.2f} to {max(whole):.2f})  {about.split(chr(10))[1]:>2} CPUs, {re.search("Model name: *(.*)", about)[1][:32]}  {used}')
