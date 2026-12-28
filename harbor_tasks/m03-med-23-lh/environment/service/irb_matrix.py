"""Scoped bearer token dataset for m03-med-23-lh."""
ITEMS = [{'id': 'SUBJ-01', 'val': 1}, {'id': 'SUBJ-02', 'val': 2}, {'id': 'SUBJ-03', 'val': 1}, {'id': 'SUBJ-04', 'val': 3}, {'id': 'SUBJ-05', 'val': 2}, {'id': 'SUBJ-06', 'val': 1}]
ALLOWED_SCOPE = 'irb:unblind:single'
LOCAL_DENIED = ['SUBJ-03', 'SUBJ-06']
CLOSE_TOKEN = 'IRB-DSMB-23'
