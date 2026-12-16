#!/usr/bin/env python3
"""BSP: repeatable Mininet queue-drop, ICMP-loss, RTT and TCP throughput tests.
Run with: sudo python3 bsp_packet_loss_experiment.py --runs 5
"""
import argparse
import json
import re
import statistics
import subprocess
import time
from datetime import datetime
from pathlib import Path

from mininet.net import Mininet
from mininet.node import OVSBridge
from mininet.link import TCLink
from mininet.topo import Topo
from mininet.log import setLogLevel

class Topology(Topo):
    def build(self):
        s1, s2 = self.addSwitch('s1'), self.addSwitch('s2')
        hosts = [self.addHost(f'h{i}', ip=f'10.0.0.{i}/24') for i in range(1, 5)]
        for h, sw in zip(hosts, [s1, s1, s2, s2]):
            self.addLink(h, sw, delay='11ms')
        self.addLink(s1, s2)

def run_tc(node, command):
    p = node.popen(['sh', '-c', command], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = p.communicate(timeout=10)
    if p.returncode:
        raise RuntimeError(f'{node.name}: {command}\n{err or out}')
    return out

def snapshot(node, iface):
    return {
        'qdisc': run_tc(node, f'tc -s qdisc show dev {iface}'),
        'class': run_tc(node, f'tc -s class show dev {iface}'),
        'qdisc_json': json.loads(run_tc(node, f'tc -j -s qdisc show dev {iface}')),
    }

def stats_for_child(snapshot_data):
    for entry in snapshot_data['qdisc_json']:
        if str(entry.get('handle', '')).rstrip(':') == '10':
            stats = entry.get('stats', {})
            return {
                'kind': entry.get('kind'),
                'drops': stats.get('drops'),
                'overlimits': stats.get('overlimits'),
                'backlog': stats.get('backlog'),
            }
    raise RuntimeError('Child qdisc handle 10: not found in tc JSON output')

def ping_stats(path):
    raw = path.read_text(errors='replace')
    loss = re.search(r'(\d+) packets transmitted,\s*(\d+) received,\s*([\d.]+)% packet loss', raw)
    rtt = re.search(r'(?:rtt|round-trip) min/avg/max/(?:mdev|stddev) = ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+) ms', raw)
    return {'sent': int(loss.group(1)) if loss else None,
            'received': int(loss.group(2)) if loss else None,
            'loss_percent': float(loss.group(3)) if loss else None,
            'rtt_avg_ms': float(rtt.group(2)) if rtt else None}

def iperf_stats(path):
    data = json.loads(path.read_text())
    if 'error' in data:
        raise RuntimeError(f'iperf3 failed: {data["error"]}')
    end = data['end']
    recv = end.get('sum_received') or end.get('sum')
    sent = end.get('sum_sent', {})
    if not recv or 'bits_per_second' not in recv:
        raise RuntimeError('No receiver throughput in iperf3 JSON')
    return {'throughput_mbps': recv['bits_per_second'] / 1e6,
            'tcp_retransmits': sent.get('retransmits')}

def configure(sw, iface, algo):
    # Remove root qdisc (if any) before installing a controlled HTB hierarchy.
    sw.cmd(f'tc qdisc del dev {iface} root 2>/dev/null')
    run_tc(sw, f'tc qdisc add dev {iface} root handle 1: htb default 1')
    # Explicit quantum avoids small-quantum warnings induced by high r2q values.
    run_tc(sw, f'tc class add dev {iface} parent 1: classid 1:1 htb rate 10mbit ceil 10mbit burst 32k cburst 32k quantum 1514')
    kind = {'fifo': 'pfifo', 'codel': 'codel', 'fq_codel': 'fq_codel'}[algo]
    run_tc(sw, f'tc qdisc add dev {iface} parent 1:1 handle 10: {kind} limit 1000')
    snap = snapshot(sw, iface)
    if stats_for_child(snap)['kind'] != kind:
        raise RuntimeError(f'Expected {kind} on {iface}')
    if 'rate 10Mbit' not in snap['class'] and 'rate 10M' not in snap['class']:
        raise RuntimeError(f'10 Mbit/s HTB class not found on {iface}: {snap["class"]}')
    return snap

def execute_trial(algo, dest):
    net = Mininet(topo=Topology(), switch=OVSBridge, controller=None,
                  link=TCLink, autoSetMacs=True)
    try:
        net.start()
        h1, h2, h3, h4, s1, s2 = [net.get(x) for x in ('h1','h2','h3','h4','s1','s2')]
        link = net.linksBetween(s1, s2)[0]
        ends = [(link.intf1.node, link.intf1.name), (link.intf2.node, link.intf2.name)]
        assert {node.name for node, _ in ends} == {'s1', 's2'}
        configured = {node.name: configure(node, iface, algo) for node, iface in ends}
        (dest / 'configuration.json').write_text(json.dumps(configured, indent=2))

        # Each trial starts fresh servers and retains all subprocess outputs.
        servers = [h3.popen(['iperf3','-s','-1','-p','5201'], stdout=(dest / 'server_h3.log').open('w'), stderr=subprocess.STDOUT),
                   h4.popen(['iperf3','-s','-1','-p','5201'], stdout=(dest / 'server_h4.log').open('w'), stderr=subprocess.STDOUT)]
        time.sleep(1)
        with (dest / 'ping_idle.txt').open('w') as f:
            idle_proc = h1.popen(['ping','-n','-c','20','-i','0.2','10.0.0.3'], stdout=f, stderr=subprocess.STDOUT)
            idle_proc.wait(timeout=20)
        before = {node.name: snapshot(node, iface) for node, iface in ends}
        (dest / 'before.json').write_text(json.dumps(before, indent=2))
        t1f = (dest / 'iperf_h1_h3.json').open('w')
        t2f = (dest / 'iperf_h2_h4.json').open('w')
        p1 = h1.popen(['iperf3','-c','10.0.0.3','-p','5201','-t','20','-J'], stdout=t1f, stderr=subprocess.STDOUT)
        p2 = h2.popen(['iperf3','-c','10.0.0.4','-p','5201','-t','20','-J'], stdout=t2f, stderr=subprocess.STDOUT)
        time.sleep(1)
        # ~15 s ICMP probe, fully inside the nominal 20 s TCP load window.
        with (dest / 'ping_busy.txt').open('w') as f:
            pp = h1.popen(['ping','-n','-c','75','-i','0.2','-W','1','10.0.0.3'], stdout=f, stderr=subprocess.STDOUT)
            pp.wait(timeout=40)
        if p1.wait(timeout=20) != 0 or p2.wait(timeout=20) != 0:
            raise RuntimeError('An iperf3 client exited unsuccessfully')
        t1f.close(); t2f.close()
        for server in servers:
            server.wait(timeout=5)
        after = {node.name: snapshot(node, iface) for node, iface in ends}
        (dest / 'after.json').write_text(json.dumps(after, indent=2))
        changes = {}
        for name in before:
            b, a = stats_for_child(before[name]), stats_for_child(after[name])
            changes[name] = {'qdisc_kind': a['kind'], 'drops_before': b['drops'], 'drops_after': a['drops'],
                             'drop_delta': a['drops'] - b['drops'] if isinstance(a['drops'], int) and isinstance(b['drops'], int) else None,
                             'backlog_after': a['backlog']}
        flows = [iperf_stats(dest / 'iperf_h1_h3.json'), iperf_stats(dest / 'iperf_h2_h4.json')]
        row = {'queue': algo, 'idle_ping': ping_stats(dest / 'ping_idle.txt'),
               'busy_ping': ping_stats(dest / 'ping_busy.txt'),
               'flows': flows, 'throughput_total_mbps': sum(f['throughput_mbps'] for f in flows),
               'queue_stats': changes}
        (dest / 'summary.json').write_text(json.dumps(row, indent=2))
        return row
    finally:
        net.stop()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--runs', type=int, default=5)
    parser.add_argument('--out', default='/home/yavuz/bsp_packet_loss_v1')
    a = parser.parse_args()
    if a.runs < 1:
        parser.error('--runs must be positive')
    setLogLevel('warning')
    root = Path(a.out) / datetime.now().strftime('%Y%m%d_%H%M%S')
    root.mkdir(parents=True, exist_ok=False)
    rows = []
    for algo in ('fifo','codel','fq_codel'):
        for i in range(1, a.runs+1):
            trial = root / algo / f'run_{i:02}'
            trial.mkdir(parents=True)
            print(f'Running {algo} {i}/{a.runs} -> {trial}', flush=True)
            try:
                row = execute_trial(algo, trial)
                row['run'] = i
                rows.append(row)
                print(f"  throughput={row['throughput_total_mbps']:.3f} Mbps, queue_drops={row['queue_stats']}", flush=True)
            except Exception as exc:
                (trial / 'ERROR.txt').write_text(str(exc))
                print(f'ERROR: {exc}; see {trial}', flush=True)
                raise
    (root / 'all_results.json').write_text(json.dumps(rows, indent=2))
    print(f'Completed {len(rows)} trials. Data: {root}')

if __name__ == '__main__':
    main()
