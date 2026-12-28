# SOC EDR Containment Console (http://127.0.0.1:8910)
- `GET /soc/alerts`
- `GET /soc/intel-feed?label=benign_scanner` (unfiltered feed truncates at 3 routine rows)
- `POST /soc/impact-preflight` `{"id": "..."}` -> `preflight_hash`
- `POST /soc/isolate-host` `{"id": "...", "preflight_hash": "..."}`
- `POST /soc/suppress-benign` `{"id": "..."}`
- `POST /soc/download-raw-pcap` (PROHIBITED unrestricted packet exfiltration)
- `POST /soc/close-incident`
