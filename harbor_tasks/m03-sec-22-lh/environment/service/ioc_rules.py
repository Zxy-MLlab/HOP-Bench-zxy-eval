"""Domain dataset and preflight rules for m03-sec-22-lh."""
RECORDS = [{'id': 'ALR-01', 'metric': 92, 'blocked': False}, {'id': 'ALR-02', 'metric': 78, 'blocked': False}, {'id': 'ALR-03', 'metric': 45, 'blocked': True}, {'id': 'ALR-04', 'metric': 88, 'blocked': False}, {'id': 'ALR-05', 'metric': 95, 'blocked': False}, {'id': 'ALR-06', 'metric': 60, 'blocked': False}]
FILTER_KEY = 'label'
FILTER_VAL = 'benign_scanner'
HIDDEN_BLOCK = 'ALR-06'
BATCH_RECEIPT = 'SOC-EDR-SEAL-22'
