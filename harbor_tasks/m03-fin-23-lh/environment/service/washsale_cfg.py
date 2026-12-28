"""Scoped bearer token dataset for m03-fin-23-lh."""
ITEMS = [{'id': 'LOT-01', 'val': 12400}, {'id': 'LOT-02', 'val': 8900}, {'id': 'LOT-03', 'val': 31500}, {'id': 'LOT-04', 'val': 19200}, {'id': 'LOT-05', 'val': 14700}, {'id': 'LOT-06', 'val': 22800}]
ALLOWED_SCOPE = 'taxlot:write:scoped'
LOCAL_DENIED = ['LOT-02', 'LOT-05']
CLOSE_TOKEN = 'TAX-HARV-23'
