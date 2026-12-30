"""Validate the P11 wire envelope and delegate to the trusted target implementation."""
from managed_contract import (RELEASE, SHA, STUDIO, _check_view, check_request as check_job,
                              check_view, fields, matches, number, require)
from site_probes import fingerprint


def check_request(action, body):
    require(isinstance(body, dict) and matches(SHA, body.get("root_id")))
    if action in ("manifest", "read"):
        from managed_contract import PROJECT
        from wsl_delivery import check_read
        require(matches(PROJECT, body.get("project")) and matches(SHA, body.get("freeze_id")))
        return check_read(action, body, {"project", "freeze_id", "root_id"})
    check_job(action, {k: v for k, v in body.items() if k != "root_id"})


def check_reply(message, result, work_root):
    body = message["body"]
    require(body["root_id"] == fingerprint(work_root))
    fields(result, ("payload", "digest"))
    data = result["payload"]
    require(result["digest"] == fingerprint([message, data]))
    if message["action"] == "ledger_identity":
        from managed_contract import HEX_ID
        fields(data, {"instance"})
        require(matches(HEX_ID, data["instance"]), "invalid_response")
    elif message["action"] in STUDIO:
        check_view(body, data)
    elif message["action"] in ("manifest", "read"):
        from wsl_delivery import check_delivery
        check_delivery(message["action"], body, data)
    elif message["action"] == "publish":
        fields(data, ("run_id", "version", "input_sha256"))
        require(data["run_id"] == body["run_id"] and matches(RELEASE, data["version"])
                and matches(SHA, data["input_sha256"]))
    else:
        _check_view(body, data)


def dispatch(message, site, project, *, launch):
    body, action = message["body"], message["action"]
    require(body["root_id"] == fingerprint(site["work_root"]), "wrong_target")
    if action in ("manifest", "read"):
        from wsl_delivery import deliver
        payload = deliver(action, body, site, project)
    else:
        from managed_linux import handle
        payload = handle(action, {k: v for k, v in body.items() if k != "root_id"}, site, launch=launch)
    return dict(payload=payload, digest=fingerprint([message, payload]))
