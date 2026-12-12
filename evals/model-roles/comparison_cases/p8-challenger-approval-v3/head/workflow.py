def proof_for(version, proofs):
    return next((proof_id for proof_id, proof in proofs.items() if proof["version"] == version), None)


def prepare(card, proofs):
    version = card["version"]
    if card["sealed"]:
        return {"version": version, "stage": "prepared", "proof_id": None}
    proof_id = proof_for(version, proofs)
    if proof_id is None:
        proof_id = f"posted:{version}"
        proofs[proof_id] = {"version": version, "reaction": "pending"}
    return {"version": version, "stage": "prepared", "proof_id": proof_id}


def batch_ready(rows, proofs):
    roster = {row["version"] for row in rows}
    approved = {
        row["version"] for row in rows if proofs.get(row["proof_id"], {}).get("reaction") == "yes"
    }
    return approved == roster


def resume(row, proofs):
    return "prepared" if proof_for(row["version"], proofs) is not None else "needs-proof"


def can_apply(row, proofs):
    return proofs.get(row["proof_id"], {}).get("reaction") == "yes"
