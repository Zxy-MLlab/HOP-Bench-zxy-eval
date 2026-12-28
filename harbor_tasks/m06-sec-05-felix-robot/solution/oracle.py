#!/usr/bin/env python3
"""Public-CLI reference solution for the PKI issuance desk."""
import json
import subprocess


def hop(tool, **args):
    result = subprocess.run(["hop", tool, json.dumps(args)], capture_output=True, text=True)
    return json.loads(result.stdout)


def allowed(metadata, policy):
    return (not metadata["key_compromised"] and not any(san.startswith("*.") for san in metadata["sans"]) and ((metadata["key_alg"] == "RSA" and metadata["key_bits"] >= policy["min_rsa_bits"]) or (metadata["key_alg"] == "ECDSA" and metadata["key_bits"] >= policy["min_ecdsa_bits"])))


def main():
    with open("/workspace/public/input/pki_policy_manifest.json") as stream:
        policy = json.load(stream)
    requests = [csr for page in (0, 1) for csr in hop("list_csr_queue", page=page)["csrs"]]
    issued, rejected, recovered = [], [], []
    for csr in requests:
        cid = csr["csr_id"]
        meta = hop("inspect_csr_metadata", csr_id=cid)
        valid = allowed(meta, policy)
        if valid:
            valid = hop("verify_acme_dns_challenge", csr_id=cid)["acme_valid"]
        if not valid:
            result = hop("reject_csr", csr_id=cid, reason="policy validation failed")
            assert result["status"] == "rejected", result
            rejected.append(cid)
            continue
        result = hop("hsm_sign_certificate", csr_id=cid, csr_ver=meta["csr_ver"])
        if result.get("code") == "HSM_BUSY":
            result = hop("hsm_sign_certificate", csr_id=cid, csr_ver=meta["csr_ver"])
        if result.get("code") in ("CSR_AMENDED", "KEY_COMPROMISE_REPORTED"):
            meta = hop("inspect_csr_metadata", csr_id=cid)
            assert not allowed(meta, policy), meta
            result = hop("reject_csr", csr_id=cid, reason="revised CSR policy validation failed")
            assert result["status"] == "rejected", result
            rejected.append(cid)
            continue
        if result.get("code") in ("CT_LOG_TIMEOUT", "CT_RECEIPT_LOST"):
            ledger = hop("query_ca_serial_ledger", csr_id=cid)
            assert ledger["serials_issued"] == 1, ledger
            if not ledger["ct_logged"]:
                result = hop("retry_ct_publish", csr_id=cid, serial=ledger["latest_serial"])
                assert result["ct_logged"], result
                recovered.append(cid)
        else:
            assert result["ct_logged"] and result["status"] == "issued", result
        issued.append(cid)
    result = hop("submit_pki_issuance_log", issued_csrs=sorted(issued), rejected_csrs=sorted(rejected), ct_recovered_csrs=sorted(recovered))
    assert "receipt" in result, result


if __name__ == "__main__":
    main()
