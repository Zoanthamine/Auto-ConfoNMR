"""Studio job control. The private index is a record of intent, never an execution permit."""
import json

from evidence_files import fingerprint
from managed_contract import ChannelError, HEX_ID, RELEASE, STATES, check_progress, matches, number, require

_NOT_FOUND = 404, {"error": "not_found"}
_CONFLICT = 409, {"error": "conflict"}
_UNAVAILABLE = 503, {"error": "unavailable"}
_ADMIT = {"confirm", "key", "project_id", "freeze_id", "candidates"}
_SUBJECT = {"confirm", "attempt_id", "candidate", "version"}
_DELIVERY = {"publish": {"confirm", "expected_version", "prediction"},
             "transfer": {"confirm", "expected_version"},
             "open": {"confirm", "expected_version", "sample"}}
_OBSERVATION = ("run_id", "cursor", "events", "more", "confirmed_utc", "assessment")
_ATTEMPT = ("candidate", "attempt_id", "version", "state", "connection", "heartbeat",
            "cancelling", "uncertain", "outcome", "started", "finished", "stage",
            "reason", "verified", "retryable", "coverage")
_EVENT = ("candidate", "attempt_id", "state", "uncertain", "kind", "seq", "utc", "run_id")


def _body(raw, action, decode):
    if raw is None:
        return {}
    value = decode(raw)
    if not isinstance(value, dict) or value.keys() != (_ADMIT if action == "admit" else _DELIVERY.get(action, _SUBJECT)):
        raise ValueError("Unexpected job fields")
    if value["confirm"] is not True:
        raise ChannelError("conflict")
    if action == "admit":
        if not matches(HEX_ID, value["project_id"]):
            raise ValueError("Invalid project ID")
    elif action in _DELIVERY:
        version = value["expected_version"]
        if action == "publish":
            require(type(value["prediction"]) is bool and (version is None or matches(RELEASE, version)), "conflict")
        elif action == "transfer":
            require(matches(RELEASE, version), "conflict")
        else:
            require(matches(RELEASE, version) and isinstance(value["sample"], str), "conflict")
    elif (not number(value["version"]) or not matches(HEX_ID, value["attempt_id"])
          or not isinstance(value["candidate"], str)):
        raise ValueError("Invalid subject")
    return value


def _reconciliation(entry):
    """Summarize only the last recorded observation, never a live execution grant."""
    if entry["view"] is None:
        return "unconfirmed"
    if not entry["online"]:
        return "offline"
    attempts = entry["view"]["attempts"]
    if not attempts or any(a["uncertain"] or a["state"] not in STATES
                           or a["connection"] not in ("pending", "connected", "closed")
                           or (a["state"] == "exited") != (a["connection"] == "closed") for a in attempts):
        return "unknown"
    pending = [a for a in attempts if a["state"] != "exited"]
    if any(a["cancelling"] for a in pending):
        return "cancelling"
    return "active" if pending else "exited"


def _public(entry, submit, *, policy, publish):
    import studio_task_view
    view = entry["view"]
    result = {k: view[k] for k in _OBSERVATION}
    result.update({k: entry[k] for k in ("project_id", "key", "site", "peaks", "online")})
    result["submit"] = submit
    result["reconciliation"] = _reconciliation(entry)
    delivery = entry.get("delivery")
    result["delivery"] = delivery and {k: v for k, v in delivery.items()
                                       if k not in ("source_digest", "local_digest")}
    result["attempts"] = [{k: a[k] for k in _ATTEMPT} for a in view["attempts"]]
    result["events"] = [{k: e[k] for k in _EVENT} for e in view["events"]]
    # A cached release is historical evidence. The current host may have
    # withdrawn writes or removed the site's entire run policy since then.
    if delivery:
        result["delivery"]["enabled"] = policy and publish and delivery.get("enabled") is True
    return studio_task_view.present(result, report_access=policy)


def _subject(action, entry, data, submit):
    require(entry["online"] and entry["view"], "conflict")
    row = next((a for a in entry["view"]["attempts"] if a["candidate"] == data["candidate"]), None)
    require(row and not row["uncertain"] and row["connection"] not in ("unknown", "stale")
            and not row["cancelling"], "conflict")
    subject = {k: data[k] for k in _SUBJECT - {"confirm"}}
    require(all(row[k] == v for k, v in subject.items()), "conflict")
    if action == "retry":
        require(submit and row["retryable"], "conflict")
        subject["retry_key"] = fingerprint(["retry", entry["key"], subject])
    else:
        require(action == "cancel" and row["state"] != "exited", "conflict")
    return subject


class Runs:
    def __init__(self, projects, engines, submit, publish, register, *, verify=None):
        self.verify = verify
        self.projects = projects
        self.storage = projects.storage
        self.engines = dict(engines)
        if (type(submit) is not bool or type(publish) is not bool or not self.engines.keys() <= projects.sites.keys()
                or not all(callable(factory) for factory in self.engines.values())):
            raise ValueError("Expected factories for trusted sites")
        self.submit = submit
        self.publish = publish
        self.register = register

    def _deliver(self, engine, record, action, item, data, guard):
        from studio_delivery import Delivery
        require(item["view"] and item["view"]["assessment"] == "succeeded", "conflict")
        current = item.get("delivery") or {}
        delivery = Delivery(engine, record)
        if action == "open":
            require(current.get("local") == data["expected_version"]
                    and data["sample"] in current.get("samples", ()), "conflict")
            report = delivery.report(data, digest=current.get("local_digest"))
            guard()
            return 200, dict(report_id=self.register(report))
        require(item["online"] and self.publish
                and current.get("state") not in (None, "unavailable")
                and data["expected_version"] == current["source"], "conflict")
        if action == "transfer":
            require(delivery.remote and current.get("transfer_id"), "conflict")
            delivery.transfer(data["expected_version"], guard, digest=current.get("source_digest"))
            return
        require(record["peaks"] or data["prediction"], "conflict")
        guard()
        delivery.publish(item["key"], item["view"], data)

    def _delivery_status(self, engine, record, view):
        if view["assessment"] != "succeeded":
            return None
        from studio_delivery import Delivery
        try:
            status = Delivery(engine, record).status(self.publish)
            if status["remote"] and status["source"]:
                status["transfer_id"] = fingerprint(["transfer", view["run_id"], record["freeze_id"],
                                                     status["source"], status["source_digest"]])[:32]
            return status
        except (ValueError, OSError, TypeError, KeyError, RuntimeError):
            return dict(enabled=False, remote=False, source=None, local=None,
                        samples=[], state="unavailable")

    def _intent(self, prefix, project):
        status, record = self.projects.receipt(prefix, project)
        if status != 200:
            raise ChannelError("not_found" if status == 404 else "conflict")
        candidates = sorted(c["id"] for c in record["plan"]["source"]["candidates"])
        scope = {k: record[k] for k in ("project_id", "site", "freeze_id", "peaks")}
        key = fingerprint(["studio.submit.v1", prefix, scope, candidates])
        return record, dict(scope, key=key, candidates=candidates)

    def _can_submit(self, record):
        site = self.projects.sites.get(record["site"])
        return self.submit and site is not None and site.allows_source(record["plan"]["source"])

    def _load(self, name):
        if not self.storage.exists(name):
            return None
        saved = json.loads(self.storage.read(name))
        item = saved["entry"]
        require(saved["digest"] == fingerprint([name, item])
                and name.endswith("-run-" + item["key"] + ".json"), "conflict")
        return item

    def _save(self, name, item):
        self.storage.write(name, dict(entry=item, digest=fingerprint([name, item])))

    def _history(self, prefix):
        rows = []
        damaged = 0
        for name in self.storage.run_names(prefix):
            try:
                item = self._load(name)
                view = item["view"] or {}
                rows.append(dict(key=item["key"], project_id=item["project_id"], site=item["site"],
                                 reconciliation=_reconciliation(item),
                                 transfer_id=(item.get("delivery") or {}).get("transfer_id"),
                                 run_id=view.get("run_id"), confirmed_utc=view.get("confirmed_utc")))
            except (ValueError, KeyError, TypeError, RecursionError, OSError):
                # A bad observation is not a reason to strand other running jobs.
                damaged += 1
        return sorted(rows, key=lambda r: r["confirmed_utc"] or "", reverse=True), damaged

    def handle(self, path, raw, owner, token, guard):
        guard()
        prefix = fingerprint(owner) + "-"
        try:
            self.storage.check()
            if path == "/api/runs" and raw is None:
                history, damaged = self._history(prefix)
                return 200, dict(runs=history, damaged=damaged, sites=sorted(self.engines), submit=self.submit)
            if path.startswith("/api/runs/project/"):
                record, intent = self._intent(prefix, path.split("/")[-1])
                enabled = intent["site"] in self.engines
                return 200, dict(intent, enabled=enabled, submit=enabled and self._can_submit(record))
            route, _, cursor = path.partition("?after=")
            after = int(cursor or 0)
            action = "query" if raw is None else "admit" if route == "/api/runs" else route.split("/")[-1]
            data = _body(raw, action, self.storage.decode)
            run = None
            if action == "admit":
                record, intent = self._intent(prefix, data["project_id"])
                require(all(intent[k] == data[k] for k in _ADMIT - {"confirm"}), "conflict")
                # A disabled first admission must not even create the per-key lock.
                require(self.engines.get(record["site"]) and self._can_submit(record), "conflict")
                key = intent["key"]
            elif route.startswith("/api/runs/key/"):
                key = route.split("/")[-1]
            else:
                run = route.split("/")[3]
                history, damaged = self._history(prefix)
                identifier = "transfer_id" if action == "transfer" else "run_id"
                key = next((r["key"] for r in history if r[identifier] == run), None)
                if key is None:
                    return _CONFLICT if damaged else _NOT_FOUND
            # Concurrent browsers and separate desktop hosts share the lock for
            # one intent. Never hold a listener lock while waiting on a channel.
            name = prefix + "run-" + key + ".json"
            if action != "admit" and not self.storage.exists(name):
                return _NOT_FOUND
            guard()
            with self.storage.lock_run(name):
                guard()
                try:
                    item = self._load(name)
                except (ValueError, OSError, TypeError, KeyError, RecursionError):
                    return _CONFLICT
                if item is None and action != "admit":
                    return _NOT_FOUND
                project = item["project_id"] if item else data["project_id"]
                record, intent = self._intent(prefix, project)
                require(key == intent["key"], "conflict")
                if run:
                    scope = item.get("delivery") if action == "transfer" else item["view"]
                    if not scope or scope.get(identifier) != run:
                        return _NOT_FOUND
                if item and not all(item[k] == value for k, value in intent.items()):
                    return _CONFLICT
                factory = self.engines.get(record["site"])
                submit = self._can_submit(record)
                submitting = action == "admit"
                engine = None
                if self.verify and (action in ("retry", "publish", "transfer") or (submitting and not item)):
                    if not self.verify(token, action, record):
                        return _CONFLICT
                    guard()
                if submitting:
                    require(factory and submit, "conflict")
                    if item:
                        action = "query"
                    else:
                        # Persist the original instance before sending anything
                        # that might admit work. Old peers cannot opt in by omission.
                        try:
                            engine = factory(record)
                            guard()
                            identity = engine.ledger_identity()
                            require(matches(HEX_ID, identity), "invalid_response")
                        except PermissionError:
                            raise
                        except (AttributeError, OSError, ValueError, RuntimeError):
                            return _UNAVAILABLE
                        item = dict(intent, view=None, online=False, origin_instance=identity)
                        guard()
                        self._save(name, item)
                options = {}
                if action == "admit":
                    options["candidates"] = intent["candidates"]
                elif action != "query" and action not in _DELIVERY:
                    options = _subject(action, item, data, submit)
                old = item["view"]
                if old is None:
                    # A pre-upgrade intent with no receipt and no instance
                    # cannot safely be matched by project and key alone.
                    require(matches(HEX_ID, item.get("origin_instance")), "conflict")
                    options["origin_instance"] = item["origin_instance"]
                try:
                    if not factory:
                        raise ChannelError("unavailable")
                    if engine is None:
                        engine = factory(record)
                    guard()
                    if action in _DELIVERY:
                        reply = self._deliver(engine, record, action, item, data, guard)
                        if reply:
                            return reply
                        action = "query"
                    view = engine.call(action, key=key, run_id=old and old["run_id"],
                                       instance=old and old["instance"], after=after, **options)
                    require(matches(HEX_ID, view["run_id"]) and matches(HEX_ID, view["instance"])
                            and view["instance"] == item.get("origin_instance", view["instance"])
                            and [a["candidate"] for a in view["attempts"]] == intent["candidates"],
                            "invalid_response")
                    if old:
                        require(old["instance"] == view["instance"] and old["run_id"] == view["run_id"],
                                "invalid_response")
                        check_progress(old, view, action)
                        for prior, row in zip(old["attempts"], view["attempts"]):
                            if prior["attempt_id"] == row["attempt_id"]:
                                require(row["started"] >= prior["started"] and row["finished"] >= prior["finished"],
                                        "invalid_response")
                # The job port turns storage failures into ChannelError before returning.
                except (ChannelError, OSError, ValueError, RuntimeError) as exc:
                    if isinstance(exc, PermissionError):
                        raise
                    if getattr(exc, "code", None) in ("conflict", "publication_rejected", "stale_release"):
                        return _CONFLICT
                    item["online"] = False
                    if not getattr(self.projects, "history_only", False):
                        self._save(name, item)
                    if old and action == "query" and not submitting:
                        return 200, _public(item, False, policy=factory is not None, publish=self.publish)
                    return _UNAVAILABLE
                item.update(view=view, online=True, delivery=self._delivery_status(engine, record, view))
                self._save(name, item)
                return (202 if submitting else 200), _public(item, submit and self.submit, policy=True, publish=self.publish)
        except PermissionError:
            raise
        except ChannelError as exc:
            return _NOT_FOUND if exc.code == "not_found" else _CONFLICT
        except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
            return 400, {"error": "invalid_input"}
