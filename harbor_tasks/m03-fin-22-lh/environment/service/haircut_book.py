"""Domain dataset and preflight rules for m03-fin-22-lh."""
RECORDS = [{'id': 'POS-01', 'metric': 140000, 'blocked': False}, {'id': 'POS-02', 'metric': 95000, 'blocked': True}, {'id': 'POS-03', 'metric': 210000, 'blocked': False}, {'id': 'POS-04', 'metric': 65000, 'blocked': False}, {'id': 'POS-05', 'metric': 180000, 'blocked': False}, {'id': 'POS-06', 'metric': 115000, 'blocked': False}]
FILTER_KEY = 'tier'
FILTER_VAL = 'disputed'
HIDDEN_BLOCK = 'POS-05'
BATCH_RECEIPT = 'MRG-PF-SEAL-22'
