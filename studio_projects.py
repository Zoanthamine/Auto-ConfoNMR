"""Compatibility constructors for the trusted desktop host. No browser-selected adapters."""
from dataclasses import dataclass, field
from time import monotonic

import site_adapters
from site_service import Projects as ProjectService, RegisteredSite, TTL
import verified_ensemble


@dataclass(frozen=True, init=False)
class Site(RegisteredSite):
    """Bind one local profile or a host-supplied P10 client once, outside the use case."""
    load: object = field(default=None)
    channel: object = field(default=None)

    def __init__(self, load, limits, request, channel=None, ensembles=(), *, repair=None):
        if channel is None and callable(load):
            adapter = site_adapters.Native(load)
            if repair is not None:
                repair = site_adapters.ProfileRepair(load, repair)
        elif channel is not None and load is None and repair is None:
            adapter = site_adapters.Wsl(channel)
        else:
            raise ValueError("Choose one local profile or WSL channel")
        super().__init__(limits, request, site_adapters.sources(ensembles),
                         discovery=adapter, projects=adapter, repair=repair, read_source=verified_ensemble.load)
        object.__setattr__(self, "load", load)
        object.__setattr__(self, "channel", channel)

    def jobs(self):
        """The trusted composition root chooses one managed job service per site."""
        if self.backend == "local":
            from managed_host import launch
            from managed_linux import native
            return native(self.load, launch=launch)
        if self.backend == "wsl":
            from wsl_jobs import proxy
            return proxy(self.channel)
        raise ValueError("This site has no managed execution port")

    def reports(self, project, freeze_id):
        """Only the host selects a repository or a private mirror for this site."""
        from report_delivery import native, Ports, Versions
        if self.backend == "local":
            return native(self.load, project, freeze_id)
        if self.backend == "wsl":
            from wsl_jobs import WslProject
            self.discovery._check()
            client = WslProject(self.channel, project, freeze_id)
            return Ports(Versions(client.root, self.discovery._check), client)
        raise ValueError("This site has no report repository")


class Projects(ProjectService):
    def __init__(self, state, sites, *, clock=monotonic):
        super().__init__(site_adapters.DesktopFiles(state), sites, clock=clock)
