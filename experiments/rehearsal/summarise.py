"""Summarise real rehearsal evidence without producing campaign verdicts."""
import json
from datetime import datetime
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'experiments')]
from harness.collect import parse_k6_summary
from harness.live import parse_emqtt_bench_output


def summarise(path):
    rows=[json.loads(s) for s in (path/'observations.jsonl').read_text().splitlines()]
    instances=['ngsi-ld-city-parkingspot-001','ngsi-ld-city-parkingspot-002']
    samples={name:[] for name in instances}
    for row in rows:
        for name in instances:
            value=row.get('odte',{}).get('instances',{}).get(name,{}).get('pt_to_dt',{})
            if value:
                samples[name].append({'at':row['at'],'phase':row['phase'],**value})
    logs={name:(path/f'{name}.log').read_text() for name in ['retained','dropout']}
    counts={name:parse_emqtt_bench_output('\n'.join(line for line in log.splitlines() if line.startswith(('pub_succ(total)', 'pub_fail(total)')))).__dict__ for name,log in logs.items()}
    checks={
        'both_publishers_acknowledged_messages':all(c['published'] is not None and c['published']>0 and c['failed']==0 for c in counts.values()),
        'both_instances_observed':all(any(s['observation_count']>0 for s in values) for values in samples.values()),
        'injection_onset_and_recovery_recorded':all(f'local-device-dropout {phase}' in logs['dropout'] for phase in ['onset','recovery']),
    }
    # Use the publisher's observed marker instants, not assumed wall-clock phases.
    markers={}
    for line in logs['dropout'].splitlines():
        if line.startswith('INJECTION '):
            _,_,phase,at=line.split(); markers[phase]=float(at)
    if 'onset' in markers and 'recovery' in markers:
        onset,recovery=markers['onset'],markers['recovery']
        pre=[s['odte'] for s in samples[instances[1]] if onset-20<=s['at']<onset and s['odte'] is not None]
        down=[s['odte'] for s in samples[instances[1]] if onset<s['at']<recovery and s['odte'] is not None]
        post=[s['odte'] for s in samples[instances[1]] if s['at']>recovery+55 and s['odte'] is not None]
        checks['dropout_odte_fell']=bool(pre and down and min(down)<max(pre)-0.2)
        checks['dropout_odte_recovered']=bool(down and post and max(post)>min(down)+0.2)
        retained=[s['odte'] for s in samples[instances[0]] if onset<s['at']<recovery]
        checks['retained_instance_stayed_healthy']=bool(retained) and all(v is not None and v>=0.9 for v in retained)
    k6=parse_k6_summary(json.loads((path/'k6-summary.json').read_text()))
    modes=sorted({row.get('twin_spec',{}).get('executionMode','serverless') for row in rows})
    mode_change=next((row for row in rows if row.get('twin_spec',{}).get('executionMode')=='microservice'),None)
    mode_confirmed=next((row for row in rows if row.get('twin_spec',{}).get('executionMode')=='microservice' and row.get('twin_status',{}).get('observedExecutionMode')=='microservice'),None)
    action=None
    if (path/'eac.log').exists():
        for line in (path/'eac.log').read_text().splitlines():
            try: item=json.loads(line)
            except json.JSONDecodeError: continue
            if item.get('kind')=='SwitchMode' and item.get('interface')=='ngsi-ld-city-parkingspot' and item.get('to_mode')=='microservice':
                action=item; break
    action_at=None
    if action:
        action_at=datetime.fromisoformat(action['ts'].replace('Z','+00:00')).timestamp()
    response={'controller_action':action,'controller_action_after_injection_seconds':round(action_at-markers['onset'],2) if action_at and 'onset' in markers else None,
              'microservice_observed_after_injection_seconds':round(mode_confirmed['at']-markers['onset'],2) if mode_confirmed and 'onset' in markers else None,
              'microservice_observed_after_recovery_seconds':round(mode_confirmed['at']-markers['recovery'],2) if mode_confirmed and 'recovery' in markers else None}
    if mode_change is not None:
        checks['controller_switch_observed']=action is not None
        checks['operator_mode_confirmed']=mode_confirmed is not None
    else:
        checks['controller_switch_observed']=False
        checks['operator_mode_confirmed']=False
    summary={'purpose':'functional rehearsal only; no performance or hypothesis claims',
             'checks':checks,'publisher_counters':counts,'injection_markers':markers,
             'observed_modes':modes,'k6_summary':k6.__dict__,
             'restoration':json.loads((path/'restoration.json').read_text()),
             'controller_response':response,
             'samples':samples}
    latest_metrics=next((row.get('eac_metrics','') for row in reversed(rows) if row.get('eac_metrics')), '')
    summary['controller_action_metrics'] = sorted(line for line in latest_metrics.splitlines() if line.startswith(('eac_actions_total', 'eac_action_apply_failed_total')) and 'interface="ngsi-ld-city-parkingspot"' in line)
    summary['eac_metrics_capture_complete'] = not any('eac_metrics_error' in row for row in rows if row['phase'] != 'warmup')
    checks['eac_metrics_captured'] = any('kind="SwitchMode"' in line for line in summary['controller_action_metrics']) and any('kind="SetReplicas"' in line for line in summary['controller_action_metrics'])
    checks['configuration_restored'] = all(summary['restoration'].get(k) is True for k in ['collector_equal','eac_equal','twin_spec_equal','replicas_equal','operator_mode_restored'])
    (path/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps({k:v for k,v in summary.items() if k!='samples'},indent=2))
    return all(checks.values())


if __name__=='__main__':
    raise SystemExit(0 if summarise(Path(sys.argv[1])) else 1)
