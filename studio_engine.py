"""Trusted host API for a frozen project, independent of the selected job port."""
from copy import deepcopy

from managed_contract import ChannelError, HEX_ID, STUDIO, check_request, check_view, matches, number, require
from managed_service import JobPort


class Engine:
    """Only the host binds a port, identity and storage policy, never a request."""
    def __init__(self, site, project_id, freeze_id, *, output_bytes, scratch_bytes, port: JobPort = None,
                 reports=None):
        self.site = site
        self.scope = dict(project=project_id, freeze_id=freeze_id)
        self.storage = dict(output_bytes=output_bytes, scratch_bytes=scratch_bytes)
        require(all(number(n) for n in self.storage.values()))
        self._port = site.jobs() if port is None else port
        self._reports = reports

    def ledger_identity(self):
        """Read the target identity privately before saving the first intent."""
        body = dict(self.scope)
        check_request("ledger_identity", body)
        result = self._port("ledger_identity", body)
        require(isinstance(result, dict) and result.keys() == {"instance"}
                and matches(HEX_ID, result["instance"]), "invalid_response")
        return result["instance"]

    def reports(self):
        factory = self.site.reports if self._reports is None else self._reports
        return factory(**self.scope)

    def call(self, action, *, key, run_id, instance, after, **options):
        require(isinstance(action, str))
        operation = "studio_" + action
        require(operation in STUDIO and not options.keys() & (self.storage.keys() | self.scope.keys()))
        body = deepcopy(dict(self.scope, key=key, run_id=run_id, instance=instance, after=after, **options))
        if action in ("admit", "retry"):
            body.update(self.storage)
        check_request(operation, body)
        try:
            result = self._port(operation, deepcopy(body))
            check_view(body, result)
            return result
        except ChannelError:
            raise
        except (ValueError, KeyError, TypeError, RuntimeError, OSError) as exc:
            code = "site_unavailable" if action == "query" else "operation_unknown"
            raise ChannelError(code) from exc

    def publish(self, **options):
        """Retain the P11 publication request without routing local work via a receiver."""
        require(not self.scope.keys() & options.keys())
        body = dict(self.scope, **options)
        check_request("publish", body)
        return self._port("publish", body)
