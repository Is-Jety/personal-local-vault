# Threat model

The owner controls the operating-system account, inbox, private data root and backups. Treat supplied files as hostile and the entire archive, normalized store, report inventory and transcript views as private. Operating-system permissions and disk encryption govern access to those files.

| Threat | Phase 0–1 control |
|---|---|
| Private exports committed with code | Require a separate data root. Ignore common local export and generated paths. Commit synthetic samples only. |
| ZIP traversal, aliases and links | Validate ZIP member labels before reading content. Reject ambiguous paths, reparse points, links and special files. Keep ZIP members inside the original package. |
| ZIP bombs and malformed input | Bound package and member sizes, expansion ratio, path depth, member count and individual JSON records. Account for rejected and unsupported inputs. |
| Prompt injection, script execution and remote links | Treat text and structured fields as data. Use local parser and filesystem operations. The archive profile has no inference, connector or outbound code. |
| Corruption and duplicate state | Keep content-addressed originals and revision hashes. Publish final manifests atomically and reconcile the catalog from committed observations. |
| Overbroad source access | Disable source reads by default. Require explicit owner scope and exact source/revision IDs. Use bounded excerpts and inert plaintext for owner transcript views outside the vault. |
| Private details reaching the vault or a cloud model | Fixed redaction rules on every added note. Private Intake also requires a loopback model and owner review. The MCP server hides private notes unless started for a local client. |
| Archive references reaching a model | Search and MCP output remove file links, batch references and source-card paths. Readable originals have random names. |

An agent with direct filesystem access inherits the owner account's access. Use an independently scoped directory for agents that must have fewer privileges. Source output can contain secrets and is intended for deliberate owner use. Redaction can miss details, so private drafts need review. Encrypted backup tooling belongs to a later phase.
