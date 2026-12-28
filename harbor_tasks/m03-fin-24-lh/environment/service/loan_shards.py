"""Sharded catalog & revocation rules for m03-fin-24-lh."""
SHARDS = {'emea': [{'id': 'LN-11', 'score': 320, 'denied': False}, {'id': 'LN-12', 'score': 740, 'denied': False}, {'id': 'LN-13', 'score': 410, 'denied': True}], 'amer': [{'id': 'LN-21', 'score': 610, 'denied': False}, {'id': 'LN-22', 'score': 280, 'denied': False}, {'id': 'LN-23', 'score': 520, 'denied': True}]}
REVOKED_EP = '/v1/waivers/auto-approve-legacy'
FINAL_DIGEST = 'SYND-WAIV-24'
