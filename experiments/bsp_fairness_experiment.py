#!/usr/bin/env python3
"""BSP fairness comparison: FIFO, CoDel, FQ-CoDel; 2/4/8 TCP flows.

Ubuntu / Mininet: sudo python3 bsp_fairness_experiment.py --runs 1
After validating: sudo python3 bsp_fairness_experiment.py --runs 5

Raw data are kept in uniquely timestamped folders. Existing experiments are not modified.
"""
import argparse
import csv
import json
import re
import statistics
import subprocess
import time
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

from mininet.link import TCLink
from mininet.log import setLogLevel
from mininet.net import Mininet
from mininet.node import OVSBridge
from mininet.topo import Topo

KINDS = {'fifo': 'pfifo', 'codel': 'codel', 'fq_codel': 'fq_codel'}


class BSPTopology(Topo):
    def build(self):
        s1, s2 = self.addSwitch('s1'), self.addSwitch('s2')
        for i, switch in ((1, s1), (2, s1), (3, s2), (4, s2)):
            h = self.addHost(f'h{i}', ip=f'10.0.0.{i}/24')
            self.addLink(h, switch, delay='11ms')
        self.addLink(s1, s2)


def command(node, argv, timeout=15):
    p = node.popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = p.communicate(timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f'{node.name} failed: {argv}\n{err or out}')
    return out


def tc_snapshot(node, interface):
    return {
        'qdisc_text': command(node, ['tc', '-s', 'qdisc', 'show', 'dev', interface]),
        'class_text': command(node, ['tc', '-s', 'class', 'show', 'dev', interface]),
        'qdisc_json': json.loads(command(node, ['tc', '-j', '-s', 'qdisc', 'show', 'dev', interface])),
    }


def child_qdisc(snapshot):
    matches = [item for item in snapshot['qdisc_json']
               if item.get('handle') == '10:' and item.get('parent') == '1:1']
    if len(matches) != 1:
        raise RuntimeError('Expected exactly one child qdisc with handle 10:, parent 1:1')
    return matches[0]


def numeric_stat(item, key):
    value = item.get(key)
    if value is None:
        value = item.get('stats', {}).get(key)
    return value


def configure(node, interface, algorithm, rate_mbit):
    # Fresh HTB hierarchy, with explicit per-class quantum to avoid warnings.
    node.cmd(f'tc qdisc del dev {interface} root 2>/dev/null')
    command(node, ['tc', 'qdisc', 'add', 'dev', interface, 'root', 'handle', '1:',
                   'htb', 'default', '1'])
    command(node, ['tc', 'class', 'add', 'dev', interface, 'parent', '1:',
                   'classid', '1:1', 'htb', 'rate', f'{rate_mbit}mbit',
                   'ceil', f'{rate_mbit}mbit', 'burst', '32k',
                   'cburst', '32k', 'quantum', '1514'])
    command(node, ['tc', 'qdisc', 'add', 'dev', interface, 'parent', '1:1',
                   'handle', '10:', KINDS[algorithm], 'limit', '1000'])
    config = tc_snapshot(node, interface)
    child = child_qdisc(config)
    if child.get('kind') != KINDS[algorithm]:
        raise RuntimeError(f'Wrong qdisc on {interface}: {child.get("kind")}')
    if child.get('options', {}).get('limit') != 1000:
        raise RuntimeError(f'Queue limit not 1000 on {interface}')
    class_text = config['class_text']
    if not re.search(r'rate\s+' + str(rate_mbit) + r'M(?:bit)?\b', class_text):
        raise RuntimeError(f'Unexpected HTB class rate on {interface}: {class_text}')
    if not re.search(r'ceil\s+' + str(rate_mbit) + r'M(?:bit)?\b', class_text):
        raise RuntimeError(f'Unexpected HTB class ceil on {interface}: {class_text}')
    return config


def get_iperf_result(filename):
    data = json.loads(filename.read_text())
    if data.get('error'):
        raise RuntimeError(f'{filename.name}: {data["error"]}')
    endpoint = data.get('end', {})
    received = endpoint.get('sum_received') or endpoint.get('sum')
    if not received or 'bits_per_second' not in received:
        raise RuntimeError(f'{filename.name}: receiver throughput missing')
    return {
        'throughput_mbps': received['bits_per_second'] / 1e6,
        'retransmits': (endpoint.get('sum_sent') or {}).get('retransmits'),
        'seconds': received.get('seconds'),
    }


def jain(values):
    denominator = len(values) * sum(x*x for x in values)
    if denominator <= 0:
        raise RuntimeError('Jain fairness undefined for zero total throughput')
    return sum(values)**2 / denominator


def trial(algorithm, flow_count, trial_dir, rate_mbit, duration):
    net = Mininet(topo=BSPTopology(), switch=OVSBridge,
                  controller=None, link=TCLink, autoSetMacs=True)
    try:
        net.start()
        s1, s2 = net.get('s1'), net.get('s2')
        link = net.linksBetween(s1, s2)[0]
        ends = [(link.intf1.node, link.intf1.name),
                (link.intf2.node, link.intf2.name)]
        config = {node.name: configure(node, iface, algorithm, rate_mbit)
                  for node, iface in ends}
        (trial_dir / 'configuration.json').write_text(json.dumps(config, indent=2))

        # Each TCP connection has its own iperf3 server port. Alternate source/destination
        # pairs: h1->h3, h2->h4. This avoids iperf3's single-client-per-server contention.
        flows = []
        for i in range(flow_count):
            pair = ('h1', 'h3', '10.0.0.3') if i % 2 == 0 else ('h2', 'h4', '10.0.0.4')
            flows.append({'id': i + 1, 'source': pair[0], 'sink': pair[1],
                          'address': pair[2], 'port': 5201 + i})
        (trial_dir / 'flows.json').write_text(json.dumps(flows, indent=2))

        with ExitStack() as files:
            servers = []
            for flow in flows:
                log = files.enter_context((trial_dir / f'server_{flow["id"]:02d}.log').open('w'))
                servers.append(net.get(flow['sink']).popen(
                    ['iperf3', '-s', '-1', '-p', str(flow['port'])],
                    stdout=log, stderr=subprocess.STDOUT))
            time.sleep(1)
            for flow, process in zip(flows, servers):
                if process.poll() is not None:
                    raise RuntimeError(f'iperf3 server for flow {flow["id"]} stopped early')

            before = {node.name: tc_snapshot(node, iface) for node, iface in ends}
            (trial_dir / 'before.json').write_text(json.dumps(before, indent=2))
            start_utc = datetime.now(timezone.utc).isoformat()
            start_monotonic = time.monotonic()
            clients = []
            for flow in flows:
                output = files.enter_context((trial_dir / f'iperf_flow_{flow["id"]:02d}.json').open('w'))
                proc = net.get(flow['source']).popen(
                    ['iperf3', '-c', flow['address'], '-p', str(flow['port']),
                     '-t', str(duration), '-J'], stdout=output,
                    stderr=subprocess.STDOUT)
                clients.append(proc)
            for flow, proc in zip(flows, clients):
                try:
                    exit_code = proc.wait(timeout=duration + 30)
                except subprocess.TimeoutExpired:
                    raise RuntimeError(f'TCP flow {flow["id"]} timed out')
                if exit_code != 0:
                    raise RuntimeError(f'TCP flow {flow["id"]} failed (exit {exit_code})')
            end_monotonic = time.monotonic()
            end_utc = datetime.now(timezone.utc).isoformat()
            for proc in servers:
                if proc.wait(timeout=10) != 0:
                    raise RuntimeError('iperf3 server exited with an error')

        after = {node.name: tc_snapshot(node, iface) for node, iface in ends}
        (trial_dir / 'after.json').write_text(json.dumps(after, indent=2))
        throughput = []
        flow_results = []
        for flow in flows:
            result = get_iperf_result(trial_dir / f'iperf_flow_{flow["id"]:02d}.json')
            flow_results.append({**flow, **result})
            throughput.append(result['throughput_mbps'])

        queue_stats = {}
        for node_name in before:
            b = child_qdisc(before[node_name]); a = child_qdisc(after[node_name])
            bd = numeric_stat(b, 'drops'); ad = numeric_stat(a, 'drops')
            queue_stats[node_name] = {
                'kind': a.get('kind'), 'drops_before': bd, 'drops_after': ad,
                'drop_delta': ad - bd if isinstance(ad, int) and isinstance(bd, int) else None,
                'backlog_after_bytes': numeric_stat(a, 'backlog'),
            }
        row = {
            'algorithm': algorithm, 'flows': flow_count, 'rate_mbit': rate_mbit,
            'duration_requested_s': duration,
            'start_utc': start_utc, 'end_utc': end_utc,
            'measurement_wall_s': end_monotonic - start_monotonic,
            'jain_fairness': jain(throughput),
            'throughput_total_mbps': sum(throughput),
            'throughput_per_flow_mbps': throughput,
            'flow_results': flow_results, 'queue_stats': queue_stats,
        }
        (trial_dir / 'summary.json').write_text(json.dumps(row, indent=2))
        return row
    finally:
        net.stop()


def main():
    parser = argparse.ArgumentParser(description='BSP TCP fairness experiment')
    parser.add_argument('--runs', type=int, default=1)
    parser.add_argument('--flows', type=int, nargs='+', choices=[2,4,8], default=[2,4,8])
    parser.add_argument('--rate', type=int, default=10, help='Bottleneck rate in Mbit/s')
    parser.add_argument('--duration', type=int, default=20, help='TCP flow duration (s)')
    parser.add_argument('--out', default='/home/yavuz/bsp_fairness_v1')
    args = parser.parse_args()
    if args.runs < 1 or args.rate < 1 or args.duration < 5:
        parser.error('--runs and --rate must be positive; --duration >= 5')
    setLogLevel('warning')
    base = Path(args.out) / datetime.now().strftime('%Y%m%d_%H%M%S')
    base.mkdir(parents=True, exist_ok=False)
    (base / 'experiment_settings.json').write_text(json.dumps(vars(args), indent=2))
    rows = []
    for count in args.flows:
        for algorithm in KINDS:
            for index in range(1, args.runs + 1):
                folder = base / f'flows_{count}' / algorithm / f'run_{index:02d}'
                folder.mkdir(parents=True)
                print(f'Running flows={count}, queue={algorithm}, run={index}/{args.runs}', flush=True)
                try:
                    result = trial(algorithm, count, folder, args.rate, args.duration)
                    result['run'] = index
                    rows.append(result)
                    print(f'  Jain={result["jain_fairness"]:.5f}; '
                          f'throughput={result["throughput_total_mbps"]:.3f} Mbit/s; '
                          f's1 drops={result["queue_stats"]["s1"]["drop_delta"]}', flush=True)
                except Exception as exc:
                    (folder / 'ERROR.txt').write_text(repr(exc))
                    print(f'ERROR: {exc}\nSaved to {folder / "ERROR.txt"}', flush=True)
                    (base / 'partial_results.json').write_text(json.dumps(rows, indent=2))
                    raise
    (base / 'all_results.json').write_text(json.dumps(rows, indent=2))
    with (base / 'summary.csv').open('w', newline='') as out:
        writer = csv.writer(out)
        writer.writerow(['flows','algorithm','runs','jain_mean','jain_sample_sd',
                         'throughput_mean_mbps','throughput_sample_sd_mbps'])
        for count in args.flows:
            for algorithm in KINDS:
                subset = [r for r in rows if r['flows'] == count and r['algorithm'] == algorithm]
                fairness = [r['jain_fairness'] for r in subset]
                capacity = [r['throughput_total_mbps'] for r in subset]
                writer.writerow([count,algorithm,len(subset),statistics.mean(fairness),
                                 statistics.stdev(fairness) if len(fairness)>1 else '',
                                 statistics.mean(capacity),
                                 statistics.stdev(capacity) if len(capacity)>1 else ''])
    print(f'Completed {len(rows)} trials. Data: {base}', flush=True)
    print(f'Summary: {base / "summary.csv"}', flush=True)


if __name__ == '__main__':
    main()
