# Candidate repositories for evaluation-generator benchmarking

These are research leads based on inspected upstream commit histories,
not verified reproductions. A commit's message is not proof of a bug.
Prioritize commits with bounded changes, an independent regression test,
reproducible fixtures, and a clear before/after outcome. Pin the parent
and fixed commits, verify licensing at the pinned revision, and keep
selected cases and labels outside the generator-visible repository.

| Repository | Industry / workflow | Initial evaluation difficulty | Evidence of historical fixes |
| --- | --- | --- | --- |
| [GPT Researcher](https://github.com/assafelovic/gpt-researcher) | Research and knowledge work | Medium | [Tool completion options](https://github.com/assafelovic/gpt-researcher/commit/3e77b5f0f7b1f0760615675de18b65f30544de91), [custom tool callback schemas](https://github.com/assafelovic/gpt-researcher/commit/6a9f6e9bf86f13a289c65006b61e40177fa3d199) |
| [browser-use](https://github.com/browser-use/browser-use) | Browser automation | Medium–high | [Custom tool error propagation](https://github.com/browser-use/browser-use/commit/4676e2623be920ba1c534d5ea2c39799c95fbbe3), [retry budget](https://github.com/browser-use/browser-use/commit/747a899247bbda904b0a5c1cc91ff646aa02653f) |
| [Cline](https://github.com/cline/cline) | Software engineering | High | [Preserve structured tool results in compaction](https://github.com/cline/cline/commit/6e5075d51d5a4237f11b058e8500a24b58ab5366), [read_files result truncation](https://github.com/cline/cline/commit/7a7878cb52fc33967d8b464b3e3d899beac42d4d) |
| [Onyx](https://github.com/onyx-dot-app/onyx) | Enterprise knowledge and search | High | [Report failed tool spans](https://github.com/onyx-dot-app/onyx/commit/145a17691a482e50613392568e41ca9dcb486e35), [approval-stop labeling](https://github.com/onyx-dot-app/onyx/commit/3655bf56b13ba8a1d741afa83ae5f3af29ae7340). Review repository licensing before redistribution. |
| [Open Deep Research](https://github.com/langchain-ai/open_deep_research) | Multi-step research | Medium–high | [Datetime exception fix](https://github.com/langchain-ai/open_deep_research/commit/7bbed5e4c5bbc854dcd6a43e5e4d754a739e83b7). Archived upstream; use frozen historical versions. |
| [Agent Rita](https://github.com/OpenBB-finance/agent-rita) | Finance / data analysis | Medium–high | [Dropped date in result](https://github.com/OpenBB-finance/agent-rita/commit/311fd22750554298c48ebd3936b59e360838b9c0). Shorter, archived history; secondary domain-diversity candidate. |

Difficulty ratings are preliminary judgments about adapting and grading the
workflow, not measured difficulty. The first adapters should target GPT
Researcher and browser-use, with mocked providers and local deterministic
fixtures where possible. Cline and Onyx offer more realistic complex
systems but likely require more infrastructure. Finance can start with
independent calculations from a first-party development project rather than
requiring live financial-service accounts.

Also reuse Alpha's bundled customer support fleet, CrewAI game-builder,
CrewAI self-review, Swarm handoff and analysis replay integrations as
development fixtures. They already have local adapters or graders. Keep
all variants of each in one project family. They are not untouched
holdout applications.

## Historical-case intake

For each candidate: identify upstream license and commit pair; locate the
issue or regression test; pin environment and fixtures; demonstrate the
failure before and success after the fix; retain correct/incorrect outputs,
resource costs, and separate reference evidence; anonymize observation IDs
and reserve evaluation cases outside generator discovery. Reject commits
that only change docs/CI, or failures that cannot be reproduced with
controlled inputs. Record natural failures and authored mutations
separately. Do not use the public leads above as a supposedly blind test
of a model that may have seen these commits.
