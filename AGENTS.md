# AGENTS.md

This file defines mandatory rules for automated development tools working in the Ladentra OS repository. A task may add stricter requirements, but it must not silently weaken these rules.

## 1. Architecture Sources

Before starting a task, read the relevant project documentation:

- [README.md](README.md)
- [docs/architecture.md](docs/architecture.md)
- [docs/storage.md](docs/storage.md)
- [docs/updates.md](docs/updates.md)
- [docs/desktop.md](docs/desktop.md)
- [docs/licensing.md](docs/licensing.md)

If documentation and the task conflict, report the conflict. Do not make architectural decisions independently.

Keep the following categories distinct: approved decisions, candidates, open questions, and implemented functionality.

## 2. Task Scope

- Execute only the current, explicitly stated task.
- Do not proceed to the next task without permission.
- Do not perform unrelated refactoring.
- Do not fix unrelated problems without agreement.
- Do not launch additional agents.
- Report blockers when they are found.
- Do not expand the task scope independently.

## 3. Implementation Principles

- Rust is the primary language for Ladentra's own system components.
- Use existing system components and libraries where this is justified.
- Do not duplicate existing mechanisms without a justified need.
- Do not weaken security requirements to make tests pass.
- Do not replace a real implementation with stubs.
- Do not present prototypes as finished functionality.
- Follow the project's licensing policy.

## 4. Host and System Safety

- Do not use sudo without explicit permission.
- Do not install or update packages without permission.
- Do not change host configuration outside the task scope.
- Do not write to physical disks when testing system images.
- Use isolated image files and virtual machines.
- Do not output secrets, tokens, or credentials.
- Do not modify or delete user files.

## 5. Git Policy

- Check repository state before starting work.
- Preserve existing user changes.
- Do not run git add, git commit, or git push without explicit permission.
- Do not perform a destructive reset, force push, or history rewrite without separate permission.
- Do not change remotes or the global Git configuration.

## 6. Testing and Verification

- Every task must have verifiable acceptance criteria.
- Run the checks and tests relevant to the task.
- Do not fabricate results.
- Do not treat an unperformed test as passed.
- Do not change acceptance criteria to obtain a PASS.
- Report commands, results, errors, and checks that were not performed.
- Distinguish an implementation defect, an environment problem, and insufficient evidence.

## 7. Reporting

Allowed final statuses:

- **DONE** — all criteria were met.
- **PARTIAL** — the task was completed in part.
- **BLOCKED** — execution was limited by an established blocker.
- **FAIL** — acceptance criteria were not met.

ACCEPTED is the result of a subsequent architectural review, not the executor's own assessment. Executors must not assign it themselves.

The report must contain:

1. Final status.
2. Actions performed.
3. Files created and changed.
4. Commands and verification results.
5. Checks not performed.
6. Limitations and blockers.
7. Final Git state.

Reports are returned directly in chat unless the task explicitly requires another format.

The stage log is maintained separately by the project architect.
