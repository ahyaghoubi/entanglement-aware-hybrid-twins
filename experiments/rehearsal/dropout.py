#!/usr/bin/env python3
"""Local functional rehearsal; timings and shortened settings are not thesis results.

Run from the repository root. Requires the existing local k3d thesis cluster.
Raw evidence goes under the gitignored experiments/runs directory.
"""
import json
import os
from pathlib import Path
import signal
import subprocess
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'experiments/runs' / time.strftime('rehearsal-%Y%m%d-%H%M%S')
K = ['kubectl', '--kubeconfig', str(ROOT / '.local/kubeconfig-ktwin-thesis.yaml'), '--context', 'k3d-ktwin-thesis', '-n', 'ktwin']
D = ['docker', '--context', 'desktop-linux']
MQTT = 'emqx/emqtt-bench@sha256:d13ba5d7fb3c75e33df91ae571fd1dea2acad53a7a638dc63dde997621818c3b'
K6 = 'grafana/k6@sha256:4f82892217f3110cb233e2b2622bcc97fabc70f14bd241fbfbfe7305105c68aa'
IFACE = 'ngsi-ld-city-parkingspot'
processes = []
files = []


def run(cmd, **kwargs):
    return subprocess.run(cmd, text=True, capture_output=True, check=True, timeout=180, **kwargs).stdout


def save(name, value):
    (OUT / name).write_text(json.dumps(value, indent=2) + '\n')


def get(kind, name):
    return json.loads(run(K + ['get', kind, name, '-o', 'json']))


def patch(kind, name, value, typ='merge'):
    run(K + ['patch', kind, name, '--type', typ, '-p', json.dumps(value)])


def scale(n):
    run(K + ['scale', 'deployment/eac', f'--replicas={n}'])


def restart(name):
    run(K + ['rollout', 'restart', f'deployment/{name}'])
    run(K + ['rollout', 'status', f'deployment/{name}', '--timeout=150s'])


def launch(cmd, name, env=None):
    f = (OUT / name).open('w'); files.append(f)
    p = subprocess.Popen(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, text=True, env=env, start_new_session=True)
    processes.append(p)
    return p


def fetch(port, path):
    with urllib.request.urlopen(f'http://127.0.0.1:{port}/{path}', timeout=5) as response:
        return response.read().decode()


def forward(service, ports):
    launch(K + ['port-forward', f'svc/{service}', *ports], f'forward-{service}.log')
    time.sleep(2)


def snapshot(phase):
    value = {'at': time.time(), 'phase': phase}
    for name, port, path in [('odte',19080,'odte'), ('eac_metrics',19082,'metrics')]:
        try:
            raw = fetch(port, path)
            value[name] = json.loads(raw) if name == 'odte' else raw
        except Exception as exc:
            value[name + '_error'] = str(exc)
    try:
        twin = get('twininterface', IFACE)
        value['twin_spec'] = twin['spec']; value['twin_status'] = twin.get('status')
    except Exception as exc:
        value['twin_error'] = str(exc)
    with (OUT / 'observations.jsonl').open('a') as f:
        f.write(json.dumps(value) + '\n')
    return value


def main():
    os.chdir(ROOT)
    OUT.mkdir(parents=True)
    print(f'Evidence: {OUT}', flush=True)
    # The kubeconfig and context are explicit on EVERY operation, including cleanup.
    run(K + ['get', 'namespace', 'ktwin'])
    collector = get('configmap','odte-collector-config')['data']
    eac = get('configmap','eac-config')['data']
    original_spec = get('twininterface',IFACE)['spec']
    replicas = get('deployment','eac')['spec']['replicas']
    save('restore.json', {'collector':collector,'eac':eac,'twin_spec':original_spec,'eac_replicas':replicas})
    manifest = {'purpose':'functional rehearsal, not campaign evidence', 'synthetic':False,
                'git_commit':run(['git','rev-parse','HEAD']).strip(),
                'mqtt_image':MQTT,'k6_image':K6, 'architecture':'arm64', 'collector_window_seconds':60,
                'nominal_update_period':1, 'eac_sustained_breach_seconds':15,
                'dropout_start_seconds':75,'dropout_seconds':40,'total_seconds':190}
    save('environment.json', manifest)
    try:
        scale(0)
        c = json.loads(collector['config.json'])
        c['window_seconds'] = 60
        c['interfaces'][IFACE]['nominal_update_period'] = 1
        c['instance_interface_map'][IFACE+'-002'] = IFACE
        patch('configmap','odte-collector-config',{'data':{'config.json':json.dumps(c)}})
        restart('odte-collector')
        e = json.loads(eac['config.json'])
        e['period_seconds']=5; e['jitter_seconds']=0
        e['policy'].update({'sustained_breach_seconds':15,'forecast_enabled':False})
        e['interfaces'][IFACE]['initial_mode']=original_spec.get('executionMode','serverless')
        patch('configmap','eac-config',{'data':{'config.json':json.dumps(e)}})
        forward('rabbitmq',['19883:1883'])
        forward('odte-collector',['19080:8080'])
        forward('ktwin-broker-ingress',['19081:80'])
        # Exercise the actual k6 ramp script and its handleSummary parser.
        cmd = D + ['run','--rm','-v',f'{ROOT}:/work:ro',K6,'run','--quiet',
                   '-e','TARGET_URL=http://host.docker.internal:19081/',
                   '-e','START_RATE_HZ=1','-e','END_RATE_HZ=1','-e','DURATION_SECONDS=15',
                   '/work/experiments/configs/k6/ramp.js']
        result = subprocess.run(cmd,capture_output=True,text=True,timeout=60)
        (OUT/'k6.log').write_text(result.stdout+'\n'+result.stderr)
        summary = json.loads(result.stdout[result.stdout.index('{'):])
        save('k6-summary.json',summary)
        if result.returncode or summary['metrics']['http_req_failed']['values']['rate'] != 0:
            raise RuntimeError('k6 request failed; inspect k6.log')
        print('k6 real HTTP smoke passed',flush=True)
        bindir = OUT/'bin'; bindir.mkdir()
        shim=bindir/'emqtt_bench'
        shim.write_text('#!/bin/sh\nexec docker --context desktop-linux run --rm '+MQTT+' "$@"\n')
        shim.chmod(0o755)
        env=dict(os.environ,PATH=str(bindir)+os.pathsep+os.environ['PATH'])
        publishers=[]
        for i,name in [(1,'retained'),(2,'dropout')]:
            config={'broker_host':'host.docker.internal','broker_port':19883,'qos':1,
                    'payload_bytes':256,'payload':{'status':'free'},
                    'topic_template':f'ktwin/real/{IFACE}/{IFACE}-{i:03}',
                    'profile':{'type':'ramp','start_rate_hz':1,'end_rate_hz':1,'duration_seconds':190}}
            cfg=OUT/f'{name}.json'; cfg.write_text(json.dumps(config))
            cmd=['bash','experiments/configs/emqtt-bench/invoke.sh',str(cfg),'--segment-seconds','190','--instance-offset',str(i)]
            if name=='dropout':
                cmd+=['--blackout-start','75','--blackout-seconds','40','--injection-id','local-device-dropout']
            publishers.append(launch(cmd,f'{name}.log',env))
        started=time.monotonic(); enabled=False
        while time.monotonic()-started < 200:
            elapsed=time.monotonic()-started
            if elapsed>=65 and not enabled:
                scale(replicas)
                run(K+['rollout','status','deployment/eac','--timeout=60s'])
                forward('eac',['19082:8081']); enabled=True
            phase='warmup' if elapsed<75 else ('dropout' if elapsed<115 else 'recovery')
            snapshot(phase)
            print(f'{phase}: {elapsed:.0f}s',flush=True)
            time.sleep(5)
        for p in publishers:
            p.wait(timeout=30)
            if p.returncode: raise RuntimeError('publisher failed; see logs')
        (OUT/'eac.log').write_text(run(K+['logs','deployment/eac','--since=10m']))
        (OUT/'twin-pods.json').write_text(run(K+['get','pods','-o','json']))
        print('Rehearsal collected; restoring original settings',flush=True)
    finally:
        for p in processes:
            if p.poll() is None:
                os.killpg(p.pid,signal.SIGTERM)
        for p in processes:
            try: p.wait(timeout=10)
            except subprocess.TimeoutExpired: os.killpg(p.pid,signal.SIGKILL)
        for f in files: f.close()
        scale(0)
        patch('configmap','odte-collector-config',{'data':collector})
        patch('configmap','eac-config',{'data':eac})
        patch('twininterface',IFACE,[{'op':'replace','path':'/spec','value':original_spec}], 'json')
        restart('odte-collector')
        scale(replicas)
        if replicas: restart('eac')
        save('restoration.json',{'collector_equal':get('configmap','odte-collector-config')['data']==collector,
              'eac_equal':get('configmap','eac-config')['data']==eac,
              'twin_spec_equal':get('twininterface',IFACE)['spec']==original_spec,
              'eac_replicas':get('deployment','eac')['spec']['replicas'],
              'replicas_equal':get('deployment','eac')['spec']['replicas']==replicas,
              'operator_mode_observed':get('twininterface',IFACE).get('status',{}).get('observedExecutionMode'),
              'operator_mode_restored':get('twininterface',IFACE).get('spec',{}).get('executionMode')==get('twininterface',IFACE).get('status',{}).get('observedExecutionMode')=='serverless'})
        print('Restoration complete',flush=True)


if __name__=='__main__':
    main()
