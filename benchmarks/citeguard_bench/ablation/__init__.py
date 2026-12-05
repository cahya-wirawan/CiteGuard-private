"""The ablation runs over the benchmark (EVALUATION.md, "Metrics" and "Ablations"; W3-09).

`scoring` turns a run's predictions into every metric of the protocol, without a
model; `runner` produces them, one profile per run, and writes the results file;
`compare` puts results files side by side.
"""
