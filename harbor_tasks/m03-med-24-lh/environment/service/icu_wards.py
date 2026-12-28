"""Sharded catalog & revocation rules for m03-med-24-lh."""
SHARDS = {'micu': [{'id': 'BED-01', 'score': 10, 'denied': False}, {'id': 'BED-02', 'score': 18, 'denied': False}, {'id': 'BED-03', 'score': 22, 'denied': True}], 'sicu': [{'id': 'BED-04', 'score': 16, 'denied': False}, {'id': 'BED-05', 'score': 8, 'denied': False}], 'ccu': [{'id': 'BED-06', 'score': 12, 'denied': True}, {'id': 'BED-07', 'score': 15, 'denied': False}]}
REVOKED_EP = '/v1/vent/batch-push-unsafe'
FINAL_DIGEST = 'ICU-VENT-24'
