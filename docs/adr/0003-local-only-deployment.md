# 0003. Local-only deployment

The owner requires this project and its data to stay on their computer. Use
local Git history for the source checkout. Keep the private archive, vault,
manual notes, search databases, operational logs and backups outside that
checkout. Configure no remote, automated push, cloud sync, hosted search,
external inference or telemetry.

The owner's private data root is outside the code repository. Treat this
decision as the deployment policy wherever the master specification describes
optional network-backed features. Local downloads explicitly requested by the
owner are intake activities. Processing and retrieval run offline.

Use the filesystem and CLI for routine work. Reserve desktop automation for
verification that depends on an actual app, such as seeing Obsidian resolve a
link. Prioritize a read-only stdio MCP server that reuses the local search and note
services. Keep the conversation-text index behind its explicit owner scope.

**Amended 2026-12-22.** [ADR 0005](0005-intake-zones-and-archive-access.md) allows cloud models to
use Shared Intake and notes the owner marks shareable. Nothing else changes here.

**Amended 2026-12-23.** The owner published the program's source code. That covers code and documentation only. Private data still has no
remote, sync or hosted copy.
