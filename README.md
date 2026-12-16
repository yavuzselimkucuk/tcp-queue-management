# TCP Queue Management under Congestion

**Author:** Yavuz Selim Kucuk — University of Luxembourg (Bachelor Semester Project S3, 2026/27)

Experimental comparison of FIFO (DropTail), CoDel and FQ-CoDel in an emulated network using Mininet, Linux Traffic Control and iperf3.

## Experimental design

- Four hosts and two switches, with a shaped bottleneck at 5, 10 or 20 Mbit/s.
- 150 selected trials across separate fairness, capacity, latency and packet-loss campaigns; five repetitions per configuration.
- Metrics include receiver goodput, Jain's fairness index, ICMP RTT under load and queue drops.

## Findings

Active queue management substantially reduced congested RTT compared with FIFO. FQ-CoDel provided strong flow fairness. Throughput trade-offs depend on the configuration; no single discipline is universally optimal. Common-window results account for differences between nominal sender duration and receiver observation duration.

## Planned repository structure

- `experiments/`: original Python experiment drivers (unchanged).
- `results/common_window/`: recalculated nominal-window receiver metrics used in the revised report.
- `results/verification/`: original full-receiver-window verified data; do not combine these metrics with the common-window metrics without accounting for the difference.

## Running the experiments

Use an isolated Linux test environment with Mininet, Open vSwitch, iperf3, iproute2 (`tc`) and ping installed. Root privileges are required. Inspect the scripts and parameters before running them; they modify emulated network queue configurations. The October packet-loss driver has a known drop-counter parsing limitation; archived counters were recalculated separately in the original analysis. Exact independent wire-rate validation was not performed.

## Results preview

![Congested RTT comparison](figures/congested-rtt.svg)

[Selected latency campaign metrics (CSV)](results/latency-preview.csv). RTT means and sample SDs are taken from the verified aggregates; receiver goodput is from the corresponding fixed-window aggregate table. This is a portfolio extract, not the full dataset.

## Repository status

Private academic portfolio repository. Original experiment scripts and processed results are prepared separately for upload. The complete raw archive and final report remain excluded pending sharing review.
