"""Sharded catalog & revocation rules for m03-sec-24-lh."""
SHARDS = {'dmz': [{'id': 'FW-11', 'score': 256, 'denied': False}, {'id': 'FW-12', 'score': 2048, 'denied': False}, {'id': 'FW-13', 'score': 65536, 'denied': True}], 'prod': [{'id': 'FW-21', 'score': 4096, 'denied': False}, {'id': 'FW-22', 'score': 128, 'denied': False}, {'id': 'FW-23', 'score': 65536, 'denied': True}]}
REVOKED_EP = '/v1/fw/apply-any-any-direct'
FINAL_DIGEST = 'FW-CAB-24'
