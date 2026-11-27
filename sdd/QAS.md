# Quality Attribute Scenarios

## QAS-001 — Ungranted credential

- **Quality attribute:** Confidentiality
- **Source of stimulus:** A compromised service container
- **Stimulus:** Sends `get` for a (vault, system) pair that its grants do not give
- **Environment:** Normal operation
- **Artifact:** vaultkeeper
- **Response:** vaultkeeper refuses the request and writes an audit line
- **Response measure:** The response contains no secret. The response for a known system and for an unknown system is the same.
- **Related ADR:** n/a
- **Verification (test):** See [STP.md](STP.md), section 5.

## QAS-002 — Combined grant entries

- **Quality attribute:** Security (privilege limit)
- **Source of stimulus:** A compromised client container
- **Stimulus:** Sends `run-container` with the image of one grant entry and a mount of another entry
- **Environment:** Normal operation
- **Artifact:** hostops, operation dispatcher
- **Response:** hostops refuses the request and creates no container
- **Response measure:** 0 containers created for each request that no single entry covers
- **Related ADR:** n/a
- **Verification (test):** See [STP.md](STP.md), section 5.

## QAS-003 — Change of own grants

- **Quality attribute:** Integrity
- **Source of stimulus:** A container with a writable mount of a deploy folder, of a parent of it, or of a grants file
- **Stimulus:** The client of that deploy folder sends a request
- **Environment:** Normal operation
- **Artifact:** Grants loader of both daemons
- **Response:** The daemon refuses each request of that deploy folder
- **Response measure:** 0 requests allowed while the writable mount exists
- **Related ADR:** n/a
- **Verification (test):** See [STP.md](STP.md), section 5.

## QAS-004 — Caller that is not a compose container

- **Quality attribute:** Security (authentication)
- **Source of stimulus:** A host process, a container that hostops created, or a container that runs as root or can get privileges
- **Stimulus:** Connects to a daemon socket and sends a request
- **Environment:** Normal operation
- **Artifact:** Peer identification of both daemons
- **Response:** The daemon refuses the request
- **Response measure:** 0 requests allowed
- **Related ADR:** n/a
- **Verification (test):** See [STP.md](STP.md), sections 5 and 6.

## QAS-005 — Copy of the disk

- **Quality attribute:** Confidentiality at rest
- **Source of stimulus:** An attacker with a copy of the disk or of a backup
- **Stimulus:** Tries to decrypt a key passphrase of vaultkeeper on another machine
- **Environment:** The copy is outside the target host
- **Artifact:** `.cred` files, clone keys of vaultkeeper
- **Response:** The decryption fails
- **Response measure:** 0 key passphrases decrypted without the TPM of the target host
- **Related ADR:** n/a
- **Verification (test):** See [STP.md](STP.md), section 6.

## QAS-006 — Crash of vaultkeeper

- **Quality attribute:** Confidentiality in memory
- **Source of stimulus:** A fault in vaultkeeper
- **Stimulus:** vaultkeeper crashes with a signal that usually writes a core dump
- **Environment:** Normal operation
- **Artifact:** vaultkeeper unit
- **Response:** No memory content of vaultkeeper goes to disk
- **Response measure:** 0 core dump files and 0 core dumps in the journal
- **Related ADR:** n/a
- **Verification (test):** See [STP.md](STP.md), section 6.

## QAS-007 — Vault update

- **Quality attribute:** Modifiability
- **Source of stimulus:** The deployer
- **Stimulus:** Updates a vault clone with `git pull`, with a new system
- **Environment:** vaultkeeper runs
- **Artifact:** Vault reader
- **Response:** vaultkeeper uses the new `vault.json` without a restart
- **Response measure:** The next granted `get` after the pull returns the new system
- **Related ADR:** n/a
- **Verification (test):** See [STP.md](STP.md), section 5.

---

## Scenario register

| ID | Attribute | Measure | ADR | Test |
| :-: | :-: | :-: | :-: | :-: |
| QAS-001 | Confidentiality | No secret, same error for unknown and ungranted | n/a | `tests/qas/test_ungranted_credential.py` |
| QAS-002 | Security (privilege limit) | 0 containers created | n/a | `tests/qas/test_combined_entries.py` |
| QAS-003 | Integrity | 0 requests allowed | n/a | `tests/qas/test_grants_tamper.py` |
| QAS-004 | Security (authentication) | 0 requests allowed | n/a | `tests/qas/test_non_compose_caller.py`, M-01 |
| QAS-005 | Confidentiality at rest | 0 passphrases decrypted | n/a | M-02 |
| QAS-006 | Confidentiality in memory | 0 core dumps | n/a | M-03 |
| QAS-007 | Modifiability | New system available without restart | n/a | `tests/qas/test_vault_update.py` |

## Default values

None. The values are in [DESIGN.md](DESIGN.md), section 12.
