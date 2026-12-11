"""Regressions from emqtt-bench 0.6.1's real output and KTWIN's wire format."""
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]


def invoke(tmp_path, output, status=0):
    tool = tmp_path / 'emqtt_bench'
    tool.write_text('#!/bin/sh\ncat <<\'OUTPUT\'\n'+output+'\nOUTPUT\nexit '+str(status)+'\n')
    tool.chmod(0o755)
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({
        'broker_host':'localhost','broker_port':1883,'qos':1,'payload_bytes':256,
        'payload':{'status':'free'},'topic_template':'ktwin/real/parking/parking-%i',
        'profile':{'type':'ramp','start_rate_hz':1,'end_rate_hz':1,'duration_seconds':5},
    }))
    return subprocess.run(['bash',str(ROOT/'experiments/configs/emqtt-bench/invoke.sh'),str(config)],
        capture_output=True,text=True,env=dict(os.environ,PATH=str(tmp_path)+os.pathsep+os.environ['PATH']))


def test_completed_real_output_with_omitted_zero_failure_counter(tmp_path):
    result=invoke(tmp_path,'1s pub_succ total=1 rate=1.00/sec\n5s pub_succ total=5 rate=1.00/sec\npublish complete')
    assert result.returncode==0
    assert 'pub_succ(total): 5' in result.stdout
    assert 'pub_fail(total): 0' in result.stdout


def test_partial_publish_does_not_invent_zero_failures(tmp_path):
    result=invoke(tmp_path,'3s pub_succ total=3 rate=1.00/sec')
    assert 'pub_succ(total)' not in result.stdout
    assert 'counters unavailable' in result.stderr


def test_failed_process_is_not_reported_as_success(tmp_path):
    result=invoke(tmp_path,'3s pub_succ total=3 rate=1.00/sec',7)
    assert result.returncode==7
    assert 'pub_succ(total)' not in result.stdout


def test_every_k6_script_disables_connection_reuse():
    # ADR-0024: the broker ingress silently closes connections idle ~10 s,
    # and a reused one at that instant fails the POST with EOF.
    for script in sorted((ROOT / 'experiments/configs/k6').glob('*.js')):
        if script.name == 'common.js':
            continue
        text = script.read_text()
        assert 'noConnectionReuse: true' in text, script.name


def _wrk2_args(tmp_path, *args):
    stub = tmp_path / 'wrk2'
    stub.write_text('#!/bin/sh\necho "$@"\n')
    stub.chmod(0o755)
    result = subprocess.run(
        ['bash', str(ROOT / 'experiments/configs/wrk2/invoke.sh'), 'http://x/', '900', *args],
        capture_output=True, text=True, env=dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ['PATH']),
    )
    assert result.returncode == 0, result.stderr
    argv = result.stdout.split()
    return int(argv[argv.index('--threads') + 1]), int(argv[argv.index('--connections') + 1])


def test_wrk2_connections_scale_with_the_rate(tmp_path):
    # ADR-0024: a fixed 100 connections at ~22 Hz left each idle past wrk2's
    # 2 s timeout, which it counts as a socket error (25,200 per 900 s run).
    assert _wrk2_args(tmp_path, '22') == (4, 22)
    assert _wrk2_args(tmp_path, '2') == (4, 4)
    assert _wrk2_args(tmp_path, '500') == (4, 100)
    assert _wrk2_args(tmp_path, '22', '4', '50') == (4, 50)
