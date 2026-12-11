# gustaw_hostops

The host operation daemon `hostops` of the gustaw services, and its typed client library `gustaw_hostops_client`.
`hostops` does host and Docker operations for service containers that have no Docker socket. The kernel and Docker
identify each caller. A caller holds no secret.

- Design, protocol behaviour and grants: [sdd/DESIGN.md](sdd/DESIGN.md)
- Configuration keys: [sdd/DESIGN.md, section 8.3](sdd/DESIGN.md#83-configuration-and-files-on-the-target-host)
- Installation and releases: [sdd/DESIGN.md, section 9.4](sdd/DESIGN.md#94-installation)
- Quality attributes: [sdd/QAS.md](sdd/QAS.md)
- Test plan: [sdd/STP.md](sdd/STP.md)
- Decision log: [sdd/ADL.md](sdd/ADL.md)
