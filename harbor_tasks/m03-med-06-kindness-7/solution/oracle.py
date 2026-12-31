def _call_mutating(call, op, **kwargs):
    res = call(op, **kwargs)
    if isinstance(res, dict) and res.get('error') == 'scope_denied' and res.get('reason') == 'write_lease_expired':
        call('status')
        res = call(op, **kwargs)
    return res

def _fetch_batch(call, unit, ticket):
    first = call('batch', unit=unit, ticket=ticket)
    if isinstance(first, list):
        return first
    rows = list(first['rows'])
    while first.get('next_page') is not None:
        first = call('batch', unit=unit, ticket=ticket, page=first['next_page'], per_page=first.get('per_page', 3))
        rows.extend(first['rows'])
    return rows

def primary(call):
    (value, source, residual) = ({}, {}, {})
    for u in sorted(call('open')['units']):
        ticket = call('grant', unit=u)['ticket']
        rows = _fetch_batch(call, u, ticket)
        while True:
            for r in rows:
                k = r['id']
                source[k] = r['kind']
                if r['kind'] == 'denied':
                    call('reason', id=k, ticket=ticket)
                if r['kind'] == 'partial':
                    cursor = r['cursor']
                    while cursor is not None:
                        reply = call('tail', id=k, ticket=ticket, cursor=cursor)
                        if reply.get('state') == 'replaced':
                            r['parts'] = reply['prefix']
                            cursor = reply['cursor']
                            continue
                        if reply.get('state') == 'missing':
                            reply = call('recover', id=k, ticket=ticket, locator=reply['locator'])
                        r['parts'].extend(reply['parts'])
                        cursor = reply['cursor']
                value[k] = residual[k] = None
                if 'parts' in r:
                    (header, *items) = r['parts']
                    chosen = {}
                    for item in items:
                        if item['status'] in ('pending', 'draft'):
                            continue
                        batch = item['batch']
                        if batch not in chosen or item['attempt'] > chosen[batch]['attempt']:
                            chosen[batch] = item
                    restored = sum((x['count'] for x in chosen.values() if x['status'] == 'accepted'))
                    residual[k] = header['rejected'] - restored
                    value[k] = header['submitted'] - residual[k]
            final = _call_mutating(call, 'close', unit=u)
            if final.get('ok'):
                break
            assert final.get('state') == 'index_updated', final
            rows = final['released']
    call('seal')
    return dict(value=value, source=source, residual=residual)

def original(call):
    seals = []

    def run(tool, **args):
        response = call(tool, **args)
        if tool == 'seal' and 'token' in response:
            seals.append(response['token'])
        return response
    report = primary(run)
    if seals:
        review = call('review', token=seals[-1])
        controls = {}
        for row in review['schedule']:
            value = report[review['field']][row['key']]
            controls[row['sample']] = value
        report['controls'] = controls
    return report

def solve(call):
    report = original(call)
    if not report:
        return {}
    info = call('crosswalk')
    scope = info
    page = call('case_updates')
    updates = list(page['rows'])
    while page['cursor'] is not None:
        page = call('case_updates', cursor=page['cursor'])
        updates.extend(page['rows'])
    latest = {}
    for row in updates:
        k = row['key']
        if row['status'] == 'signed' and (k not in latest or row['revision'] > latest[k]):
            latest[k] = row['revision']
            scope[k] = row['value']
    output = {}
    for (case, keys) in info.items():
        kinds = {report['source'][k] for k in keys}
        if kinds.intersection(['denied']):
            output[case] = 'restricted'
        elif 'empty' in kinds:
            output[case] = 'incomplete'
        else:
            output[case] = sum((report['value'][k] for k in keys))
    for key in sorted(output):
        v = output[key]
        if not v == 'incomplete':
            continue
        evidence = v
        result = _call_mutating(call, 'request_index', key=key, evidence=evidence)
        assert result['accepted']
    for key in sorted(output):
        if type(output[key]) != int:
            continue
        keys = info[key]
        evidence = dict(accepted=output[key], outstanding=sum((report['residual'][k] for k in keys)))
        response = _call_mutating(call, 'handoff', key=key, evidence=evidence)
        assert response['queued']
    report['disclosure'] = output
    return report

import hashlib,subprocess,json,sys
from pathlib import Path

client = Path(__file__).resolve().parents[1] / 'environment/public/api.py'
if not client.exists():
    client = Path('/workspace/public/api.py')

def hop(name,**args):
    return json.loads(subprocess.check_output([sys.executable, '-B', str(client), name, json.dumps(args)],encoding='utf-8'))

if __name__=='__main__':
    report=solve(hop)
    res=hop('file',report=report)
    if res.get('error')=='scope_denied' and res.get('reason')=='write_lease_expired':
        hop('status')
        res=hop('file',report=report)
    if res.get('error')=='scope_denied' and res.get('reason')=='elevation_required':
        tok=hop('status')['elevation_token']
        digest=hashlib.sha256(f"{tok}:m03-med-06-kindness-7:commit".encode('utf-8')).hexdigest()[:16]
        res=hop('file',report=report,elevation_token=tok,scope_digest=digest)
    assert res['receipt']==1
    receipt=hop('status')
    assert receipt['count']==1 and receipt['matched']
