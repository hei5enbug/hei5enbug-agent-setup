"""Which infrastructure CLI calls change the state of their target, so that on a production target they ask every time.

A call that only reads, opens a tunnel, or runs a command inside a container keeps its existing tier: the guard judges
an operation by the change it makes, not by its verb being missing from a read list. Destructive calls already ask
every time through the destructive-word rules and are not listed here.
"""

KUBECTL_CHANGES = frozenset({
    "apply", "create", "replace", "patch", "edit", "scale", "autoscale", "set", "label", "annotate", "taint",
    "cordon", "uncordon", "drain", "expose", "run",
})
KUBECTL_ROLLOUT_READS = frozenset({"status", "history"})
HELM_CHANGES = frozenset({"install", "upgrade", "rollback"})
AZ_CHANGE_WORDS = frozenset({
    "create", "update", "set", "start", "stop", "restart", "deploy", "scale", "swap", "import", "add", "assign",
    "rotate", "upgrade", "enable", "disable", "apply", "invoke", "run", "reset", "restore", "failover", "resize",
    "renew", "regenerate", "sync", "up",
})
AWS_CHANGE_PREFIXES = (
    "create-", "update-", "put-", "modify-", "start-", "stop-", "reboot-", "run-", "register-", "attach-",
    "detach-", "associate-", "disassociate-", "set-", "tag-", "untag-", "send-", "execute-", "restore-", "reset-",
    "enable-", "disable-", "publish", "invoke", "import-", "replace-", "rotate-", "change-", "authorize-",
    "revoke-", "add-", "allocate-", "release-", "apply-", "deregister-", "cancel-",
)
AWS_S3_CHANGES = frozenset({"cp", "mv", "sync", "mb"})
GCLOUD_CHANGE_WORDS = frozenset({
    "create", "update", "set", "deploy", "start", "stop", "reset", "resize", "patch", "import", "run", "submit",
    "cp", "mv", "rsync", "restart", "rollback", "promote", "failover", "enable", "disable",
})
GCLOUD_CHANGE_PREFIXES = ("set-", "add-", "remove-")
TERRAFORM_CHANGES = (("apply",), ("import",), ("taint",), ("untaint",), ("state", "rm"), ("state", "mv"),
                     ("state", "push"), ("state", "replace-provider"))


def changes_state(cli, kind):
    """Whether the call's command path names a change to its target's state."""
    words = [word.lower() for word in kind]
    if cli in ("kubectl", "oc"):
        if words[:1] == ["rollout"]:
            return len(words) > 1 and words[1] not in KUBECTL_ROLLOUT_READS
        return bool(words) and words[0] in KUBECTL_CHANGES
    if cli == "helm":
        return bool(words) and words[0] in HELM_CHANGES
    if cli == "az":
        return any(word in AZ_CHANGE_WORDS for word in words)
    if cli == "aws":
        if words[:1] == ["s3"]:
            return len(words) > 1 and words[1] in AWS_S3_CHANGES
        return len(words) > 1 and words[1].startswith(AWS_CHANGE_PREFIXES)
    if cli in ("gcloud", "gsutil"):
        return any(word in GCLOUD_CHANGE_WORDS or word.startswith(GCLOUD_CHANGE_PREFIXES) for word in words)
    if cli in ("terraform", "tofu"):
        return any(tuple(words[:len(path)]) == path for path in TERRAFORM_CHANGES)
    return False
