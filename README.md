# TCP Queue Management under Congestion

**Author:** Yavuz Selim Kucuk — University of Luxembourg (Bachelor Semester Project S3, 2026/27)

Experimental comparison of FIFO (DropTail), CoDel and FQ-CoDel in an emulated network using Mininet, Linux Traffic Control and iperf3.

## Experimental design

- Four hosts and two switches, with a shaped bottleneck at 5, 10 or 20 Mbit/s.
- 150 selected trials across separate fairness, capacity, latency and packet-loss campaigns; five repetitions per configuration.
- Metrics include receiver goodput, Jain's fairness index, ICMP RTT under load and queue drops.

## Findings

Active queue management substantially reduced congested RTT compared with FIFO. FQ-CoDel provided strong flow fairness. Throughput trade-offs depend on the configuration; no single discipline is universally optimal. Common-window results account for differences between nominal sender duration and receiver observation duration.

## Repository structure

- `experiments/`: all three original Python experiment drivers (unchanged): [fairness](experiments/bsp_fairness_experiment.py), [capacity and latency](experiments/bsp_capacity_latency_experiment.py), and [packet loss](experiments/bsp_packet_loss_experiment.py).
- `results/common_window/` (pending import): recalculated nominal-window receiver metrics used in the revised report.
- `results/verification/` (pending import): original full-receiver-window verified data; do not combine these metrics with the common-window metrics without accounting for the difference.

## Running the experiments

Use an isolated Linux test environment with Mininet, Open vSwitch, iperf3, iproute2 (`tc`) and ping installed. Root privileges are required. Inspect the scripts and parameters before running them; they modify emulated network queue configurations. The October packet-loss driver has a known drop-counter parsing limitation; archived counters were recalculated separately in the original analysis. Exact independent wire-rate validation was not performed.

## Results preview

![Congested RTT comparison](figures/congested-rtt.svg)

[Selected latency campaign metrics (CSV)](results/latency-preview.csv). RTT means and sample SDs are taken from the verified aggregates; receiver goodput is from the corresponding fixed-window aggregate table. This is a portfolio extract, not the full dataset.

## Repository status

Private academic portfolio repository. All three original experiment scripts are included. Full processed trial and aggregate CSV archives are pending import. The complete raw archive and final report remain excluded pending sharing review.
