"""Scoped bearer token dataset for m03-sec-23-lh."""
ITEMS = [{'id': 'KEY-01', 'val': 256}, {'id': 'KEY-02', 'val': 256}, {'id': 'KEY-03', 'val': 384}, {'id': 'KEY-04', 'val': 256}, {'id': 'KEY-05', 'val': 512}]
ALLOWED_SCOPE = 'kms:rotate:hsm'
LOCAL_DENIED = ['KEY-02', 'KEY-04']
CLOSE_TOKEN = 'HSM-CEREMONY-23'
