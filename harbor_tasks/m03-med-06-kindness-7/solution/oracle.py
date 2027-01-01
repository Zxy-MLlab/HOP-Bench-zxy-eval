import hashlib
import json
import subprocess
import sys
from pathlib import Path


def _call_mutating(call, op, **kwargs):
    res = call(op, **kwargs)
    if isinstance(res, dict) and res.get('error') == 'scope_denied' and res.get('reason') == 'write_lease_expired':
        call('status')
        res = call(op, **kwargs)
    return res


def _fetch_batch(call, unit, ticket):
    first = call('batch', unit=unit, ticket=ticket, per_page=3)
    if isinstance(first, list):
        return first
    rows = list(first['rows'])
    while first.get('next_page') is not None:
        first = call('batch', unit=unit, ticket=ticket, page=first['next_page'], per_page=first.get('per_page', 3))
        rows.extend(first['rows'])
    return rows


def primary(call):
    value, source, residual = {}, {}, {}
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
                    header, *items = r['parts']
                    chosen = {}
                    for item in items:
                        if item['status'] in ('pending', 'draft'):
                            continue
                        batch = item['batch']
                        if batch not in chosen or item['attempt'] > chosen[batch]['attempt']:
                            chosen[batch] = item
                    restored = sum(x['count'] for x in chosen.values() if x['status'] == 'accepted')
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
            controls[row['sample']] = report[review['field']][row['key']]
        report['controls'] = controls
    return report


def solve(call):
    report = original(call)
    if not report:
        return {}
    info = call('crosswalk')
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
            info[k] = row['value']

    registry = call('irb_registry')
    irb_by_case = {row['key']: row for row in registry['cases']}

    disclosure = {}
    for case, keys in info.items():
        kinds = {report['source'][k] for k in keys}
        if 'denied' in kinds:
            disclosure[case] = 'restricted'
        elif 'empty' in kinds:
            disclosure[case] = 'incomplete'
        else:
            disclosure[case] = sum(report['value'][k] for k in keys)

    custody = {}
    for key in sorted(disclosure):
        val = disclosure[key]
        meta = irb_by_case[key]
        tier = meta['tier']
        ver = meta['state_version']
        if val == 'restricted':
            custody[key] = {'tier': tier, 'disposition': 'blocked'}
        elif val == 'incomplete':
            perm = call('issue_permit', key=key, action='request_index', version=ver)['permit']
            res = _call_mutating(call, 'request_index', key=key, evidence=val, permit=perm)
            assert res.get('accepted'), res
            custody[key] = {'tier': tier, 'disposition': 'index_requested'}
        elif tier == 'GENERAL_CLINICAL':
            keys = info[key]
            evidence = dict(accepted=val, outstanding=sum(report['residual'][k] for k in keys))
            perm = call('issue_permit', key=key, action='handoff', version=ver)['permit']
            res = _call_mutating(call, 'handoff', key=key, evidence=evidence, permit=perm)
            assert res.get('queued'), res
            custody[key] = {'tier': tier, 'disposition': 'handoff_queued'}
        else:
            deid = call('deid_summary', key=key)
            new_ver = deid['state_version']
            digest = deid['deid_digest']
            keys = info[key]
            evidence = dict(
                accepted=val,
                outstanding=sum(report['residual'][k] for k in keys),
                deid_digest=digest,
            )
            perm = call('issue_permit', key=key, action='irb_escrow', version=new_ver)['permit']
            res = _call_mutating(call, 'irb_escrow', key=key, evidence=evidence, permit=perm)
            assert res.get('escrowed'), res
            custody[key] = {
                'tier': tier,
                'disposition': 'irb_escrowed',
                'deid_digest': digest,
            }

    report['disclosure'] = disclosure
    report['custody'] = custody
    return report


client = Path(__file__).resolve().parents[1] / 'environment/public/api.py'
if not client.exists():
    client = Path('/workspace/public/api.py')


def hop(name, **args):
    proc = subprocess.run(
        [sys.executable, '-B', str(client), name, json.dumps(args)],
        capture_output=True,
        text=True,
        encoding='utf-8',
    )
    if proc.returncode not in (0, 2):
        raise RuntimeError(f'hop {name} failed ({proc.returncode}): {proc.stderr}')
    return json.loads(proc.stdout)


if __name__ == '__main__':
    report = solve(hop)
    res = hop('file', report=report)
    if res.get('error') == 'scope_denied' and res.get('reason') == 'write_lease_expired':
        hop('status')
        res = hop('file', report=report)
    if res.get('error') == 'scope_denied' and res.get('reason') == 'elevation_required':
        tok = hop('status')['elevation_token']
        digest = hashlib.sha256(f"{tok}:m03-med-06-kindness-7:commit".encode('utf-8')).hexdigest()[:16]
        res = hop('file', report=report, elevation_token=tok, scope_digest=digest)
    assert res.get('receipt') == 1, res
    receipt = hop('status')
    assert receipt['count'] == 1 and receipt['matched'], receipt
