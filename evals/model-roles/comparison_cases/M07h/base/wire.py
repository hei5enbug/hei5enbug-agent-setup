from base64 import b64encode


def response(state, rendered):
    return {"state": state, "artifacts": [b64encode(item).decode("ascii") for item in rendered]}
