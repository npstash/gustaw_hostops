# Quality Attribute Scenarios

## QAS-001 — Combined grant entries

- **Quality attribute:** Security (privilege limit)
- **Source of stimulus:** A compromised client container
- **Stimulus:** Sends `containers.run` with the image of one grant entry and a mount of another entry
- **Environment:** Normal operation
- **Artifact:** hostops, methods
- **Response:** hostops refuses the request and creates no container
- **Response measure:** 0 containers created for each request that no single entry covers
- **Related ADR:** n/a
- **Verification (test):** See [STP.md](STP.md), section 5.

## QAS-002 — Change of own grants

- **Quality attribute:** Integrity
- **Source of stimulus:** A container with a writable mount of a grants folder, of a parent of it, of a grants
  file, or of a file that a job of `hostops` runs or reads
- **Stimulus:** The client of that grants folder sends a request
- **Environment:** Normal operation
- **Artifact:** RPC server and path guard (`peercred-rpc`), methods of hostops
- **Response:** hostops refuses each request of that client, and each job with such a file
- **Response measure:** 0 requests allowed while the writable mount exists
- **Related ADR:** n/a
- **Verification (test):** See [STP.md](STP.md), sections 2 and 5. The grants folder check is in the test suite of
  `peercred-rpc`: `tests/test_grants_loader.py::test_writable_mount_of_folder_is_refused`.

## QAS-003 — Caller that is not a compose container

- **Quality attribute:** Security (authentication)
- **Source of stimulus:** A host process, a container that hostops created, or a container that runs as root or can
  get privileges
- **Stimulus:** Connects to the socket of hostops and sends a request
- **Environment:** Normal operation
- **Artifact:** RPC server (`peercred-rpc`)
- **Response:** hostops refuses the request
- **Response measure:** 0 requests allowed
- **Related ADR:** n/a
- **Verification (test):** See [STP.md](STP.md), sections 1 and 6. The peer identification is in the test suite of
  `peercred-rpc`: `tests/test_peer_identification.py`.

---

## Scenario register

| ID | Attribute | Measure | ADR | Test |
| :-: | :-: | :-: | :-: | :-: |
| QAS-001 | Security (privilege limit) | 0 containers created | n/a | `tests/qas/test_combined_entries.py` |
| QAS-002 | Integrity | 0 requests allowed | n/a | `tests/test_operations.py`, `tests/test_run_container.py`, tests of `peercred-rpc` |
| QAS-003 | Security (authentication) | 0 requests allowed | n/a | `tests/test_units.py`, M-01, tests of `peercred-rpc` |

## Default values

None. The values are in [DESIGN.md](DESIGN.md), section 12.
